"""Separate authenticated v3 transport; cabinet transport with exact v3 results."""
import asyncio
import hashlib
import json
import re

from fastapi import APIRouter, Request
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, Response

from app.api.routes_grading_v2 import GradingV2Middleware, error_response, finish_failure
from app.core.errors import LLMResponseFormatError, ServiceError
from app.grading.pipeline import candidate_json
from app.grading import v3_service, expert_grading
from app.grading.observability import MAX_ARTIFACT_BYTES, MAX_DIAGRAMS, TTL_SECONDS
from app.grading.file_access import RepositoryFiles
from app.grading.images import MAX_IMAGE_BYTES, sanitize
from app.grading.internal_contract import InternalGradingError, MAX_METADATA_BYTES, parse_metadata as parse_v1
from app.grading.package import MAX_SCORES
from app.grading.validator import parse_response

INTERNAL_PATH='/internal/v3/grading'
CONTRACT_VERSION='photo-grade.v3'
router=APIRouter(prefix=INTERNAL_PATH,tags=['internal grading v3'])


class GradingV3Middleware(GradingV2Middleware):
    internal_path=INTERNAL_PATH
    contract_version=CONTRACT_VERSION
    state_key='grading_v3_run'
    extra_post_paths=('/from-images','/grade-analysis')
    run_pattern=re.compile(re.escape(INTERNAL_PATH)+r'/runs/([^/]+)/(events|artifacts)(?:/([^/]+))?')
    ack_pattern=re.compile(re.escape(INTERNAL_PATH)+r'/runs/([^/]+)')


def parse_metadata(raw):
    try:
        if type(raw) is not str or len(raw.encode('utf-8'))>MAX_METADATA_BYTES:raise ValueError
        value=parse_response(raw)
        if value.get('contract_version')!=CONTRACT_VERSION:
            raise InternalGradingError('unsupported_contract','Версия контракта проверки не поддерживается')
        value['contract_version']='photo-grade.v1'
        data=parse_v1(json.dumps(value,ensure_ascii=False))
    except (ValueError,TypeError,AttributeError,UnicodeError,RecursionError):
        raise InternalGradingError('invalid_task_snapshot','Некорректные данные задачи') from None
    if data.task['task_number'] not in MAX_SCORES or data.task['max_score']!=MAX_SCORES[data.task['task_number']]:
        raise InternalGradingError('invalid_task_snapshot','Номер задания или максимальный балл не соответствует контракту')
    return data


def package_descriptor(number):
    try:
        source=RepositoryFiles(number)
        digest=hashlib.sha256(json.dumps(source.hashes,sort_keys=True).encode()).hexdigest()
    except (OSError,ValueError,UnicodeError):digest=None
    return {'task_number':number,'max_score':MAX_SCORES[number],'package_id':digest,
            'package_available':digest is not None,'supported':digest is not None,
            'response_contract':CONTRACT_VERSION}


@router.get('/capabilities')
async def capabilities(request:Request):
    run=request.state.grading_v3_run
    return JSONResponse({'contract_version':CONTRACT_VERSION,'provider_mode':run.provider_mode,
        'input_modes':['prepared','from-images'],'max_solution_images':4,'max_image_bytes':MAX_IMAGE_BYTES,
        'max_uncertain_steps':2,'deadline_seconds':min(run.settings.photo.deadline_seconds,360),
        'concurrency':run.settings.photo.concurrency,
        'available_run_records':request.app.state.grading_v3_store.available_records(),
        'live_calls_allowed':run.settings.local_demo_ai.allow_live,'figures_enabled':run.settings.local_demo_ai.figures_enabled,
        'grade_analysis':{'path':INTERNAL_PATH+'/grade-analysis','contract_version':expert_grading.CONTRACT_VERSION},
        'artifact_ttl_seconds':TTL_SECONDS,'max_diagram_artifacts':MAX_DIAGRAMS,'max_artifact_bytes':MAX_ARTIFACT_BYTES,
        'tasks':[package_descriptor(number) for number in MAX_SCORES]})


@router.post('')
async def prepared(request:Request):
    return await grade_request(request)


@router.post('/from-images')
async def from_images(request:Request):
    return await grade_request(request,manual=True)


async def grade_request(request:Request,*,manual=False):
    run=request.state.grading_v3_run
    if request.app.state.photo_active>=run.settings.photo.concurrency:
        raise InternalGradingError('grading_busy','Сервис занят. Попробуй позже',429)
    request.app.state.photo_active+=1
    try:
        if request.headers.get('content-type','').split(';',1)[0].strip().lower()!='multipart/form-data':
            raise InternalGradingError('invalid_multipart','Нужны данные задачи и фотографии решения')
        with run.trace.stage('input'):
            try:
                async with request.form(max_files=5 if manual else 4,max_fields=1,max_part_size=MAX_METADATA_BYTES) as form:
                    if set(form.keys())!=({'metadata','solution_images'}|({'task_image'} if manual else set())) or len(form.getlist('metadata'))!=1:
                        raise InternalGradingError('invalid_multipart','Некорректные поля запроса')
                    if manual:
                        from app.api.routes_grading_v2 import parse_metadata as parse_manual
                        try:
                            raw_metadata=form.getlist('metadata')[0]
                            if type(raw_metadata) is not str or len(raw_metadata.encode('utf-8'))>MAX_METADATA_BYTES:
                                raise ValueError('Invalid metadata size or type')
                            meta=parse_response(raw_metadata)
                        except (ValueError,TypeError,UnicodeError,RecursionError):
                            raise InternalGradingError('invalid_task_snapshot','Некорректные данные задачи') from None
                        if meta.get('contract_version')!=CONTRACT_VERSION:raise InternalGradingError('unsupported_contract','Неверная версия контракта')
                        meta['contract_version']='photo-grade.v2'
                        data=parse_manual(json.dumps(meta),manual=True)
                        if data['task_number'] not in MAX_SCORES:raise InternalGradingError('unsupported_task','Номер не поддерживается')
                        from types import SimpleNamespace
                        data=SimpleNamespace(**data,task=None)
                    else:data=parse_metadata(form.getlist('metadata')[0])
                    uploads=form.getlist('solution_images')
                    task_uploads=form.getlist('task_image') if manual else []
                    if len(uploads)!=len(data.solution_image_ids) or (manual and len(task_uploads)!=1) or not all(isinstance(x,UploadFile) for x in task_uploads+uploads):
                        raise InternalGradingError('invalid_task_snapshot','Число фотографий не совпадает с идентификаторами')
                    images=[]
                    for upload in task_uploads+uploads:
                        raw=await upload.read(MAX_IMAGE_BYTES+1)
                        images.append(await asyncio.to_thread(sanitize,raw))
            except HTTPException:
                raise InternalGradingError('invalid_multipart','Некорректная загрузка фотографий') from None
            source=RepositoryFiles(data.task_number if manual else data.task['task_number'])
            run.package_id=hashlib.sha256(json.dumps(source.hashes,sort_keys=True).encode()).hexdigest()
            request.app.state.grading_v3_store.set_package(run.run_id,run.package_id)
            run.trace.solution_image_ids=list(data.solution_image_ids)
        if manual:
            data.task=await v3_service.prepare_task(run.settings,vars(data),images.pop(0),run.trace)
        raw=await v3_service.run_prepared(run.settings,data.task,data.solution_image_ids,images,run.trace)
        with run.trace.stage('validation'):
            pipeline=getattr(run.trace,'contract_pipeline',None)
            if pipeline is None or raw!=pipeline.finalize() or pipeline._repository.hashes!=source.hashes:
                raise LLMResponseFormatError('Возвращённый результат не совпадает с принятым контрактом')
            pipeline._repository.assert_unchanged()
            value=candidate_json(raw)
            if value['task']!=data.task or value['solution_image_ids']!=data.solution_image_ids:
                raise LLMResponseFormatError('Результат не соответствует отправленной задаче')
            artifact=run.trace.add_json('final_v3',value)
        run.trace.emit('completed','validation',{'is_graded':value['is_graded'],'artifact_id':artifact})
        return Response(raw,media_type='application/json')
    except ServiceError as exc:
        finish_failure(run,exc)
        return error_response(run,exc.code,exc.message,exc.status_code,error=exc)
    finally:request.app.state.photo_active-=1


@router.delete('/runs/{run_id}')
async def acknowledge_run(request:Request,run_id:str):
    request.app.state.grading_v3_store.acknowledge(run_id)
    return Response(status_code=204)


@router.get('/runs/{run_id}/events')
async def events(request:Request,run_id:str):
    query=request.query_params
    if set(query)-{'after','limit'} or any(len(query.getlist(k))>1 for k in query):
        raise InternalGradingError('invalid_cursor','Некорректный курсор событий')
    try:
        after,limit=query.get('after','0'),query.get('limit','100')
        if not all(x.isascii() and x.isdigit() and len(x)<=10 for x in (after,limit)):raise ValueError
        return JSONResponse(request.app.state.grading_v3_store.events(run_id,after=int(after),limit=int(limit)))
    except ValueError:raise InternalGradingError('invalid_cursor','Некорректный курсор событий') from None


@router.get('/runs/{run_id}/artifacts/{artifact_id}')
async def artifact(request:Request,run_id:str,artifact_id:str):
    stored=request.app.state.grading_v3_store.artifact(run_id,artifact_id)
    return Response(stored.data,media_type=stored.media_type,headers={
        'X-Content-Type-Options':'nosniff','Content-Disposition':'attachment; filename="artifact"'})


@router.post('/grade-analysis')
async def grade_expert_analysis(request:Request):
    """Existing expert-only regrade action; it never runs or rewrites accepted OCR."""
    run=request.state.grading_v3_run
    if request.app.state.photo_active>=run.settings.photo.concurrency:
        raise InternalGradingError('grading_busy','Сервис занят. Попробуй позже',429)
    request.app.state.photo_active+=1
    try:
        if request.headers.get('content-type','').split(';',1)[0].strip().lower()!='application/json':
            raise InternalGradingError('invalid_expert_analysis','Нужен JSON экспертного анализа')
        with run.trace.stage('input'):
            prepared=expert_grading.parse_request(await request.body(),local_v3=True)
            number=prepared.task.task_number
            if number not in MAX_SCORES or prepared.task.max_score!=MAX_SCORES[number]:
                raise InternalGradingError('invalid_task_snapshot','Некорректный номер или максимальный балл')
            source=RepositoryFiles(number)
            run.package_id=hashlib.sha256(json.dumps(source.hashes,sort_keys=True).encode()).hexdigest()
            request.app.state.grading_v3_store.set_package(run.run_id,run.package_id)
            # The expert regrade wire contract remains expert-grading.v1.
            package={'criteria.md':source.read('tasks/{task_number}/prompts/criteria.md'),
                     'popular_mistakes.md':source.read('tasks/{task_number}/prompts/analysis_specialties.md')}
        with run.trace.stage('grading'):
            raw=await expert_grading.grade_analysis(prepared,run.settings,package,trace=run.trace)
        with run.trace.stage('validation'):
            source.assert_unchanged()
            value=expert_grading.validate_grade(raw,prepared.task.max_score)
            artifact_id=run.trace.add_json('grading',value.grading.model_dump())
        run.trace.emit('completed','validation',{'is_graded':True,'artifact_id':artifact_id})
        return Response(raw,media_type='application/json')
    except ServiceError as exc:
        finish_failure(run,exc)
        return error_response(run,exc.code,exc.message,exc.status_code,error=exc)
    finally:request.app.state.photo_active-=1
