"""Tool-only v3 model loop. Files supply instructions; server capabilities enforce the flow."""
import asyncio
from copy import deepcopy
import json

from app.core.errors import LLMResponseFormatError
from app.grading.file_access import READ_ORDER, AccessDenied
from app.grading.pipeline import Pipeline, MARKER, REJECTIONS
from app.grading.validator import parse_response
from app.grading.v2_artifacts import crop_diagram


def tool_call(name,args,index=0):
    return {'role':'assistant','tool_calls':[{'id':f'call-{index}','type':'function',
            'function':{'name':name,'arguments':json.dumps(args,ensure_ascii=False)}}]}


def tool(name,properties):
    return {'type':'function','function':{'name':name,'description':name,
            'parameters':{'type':'object','properties':properties,'required':list(properties),
                          'additionalProperties':False}}}


def read_tool(paths):return tool('read_file',{'path':{'type':'string','enum':list(paths)}})


def tools_for(p):
    result=[read_tool(x for x in READ_ORDER if x in p.allowed_read_paths)]
    if p.allowed_write_paths:
        result.append(tool('write_file',{'path':{'type':'string','enum':sorted(p.allowed_write_paths)},'content':{'type':'string'}}))
    if p._cursor and p.stage<2:
        result.append(tool('reject_submission',{'reason':{'type':'string','enum':[x for x in REJECTIONS if x!='unreadable']}}))
    if p.stage==0 and p.allowed_write_paths:
        result += [tool('review_image',{'index':{'type':'integer'}}),tool('resolve_ambiguity',{'line':{'type':'string'}})]
        if p._figures_enabled:
            result.append(tool('crop_figure',{'image_id':{'type':'string'},'bbox':{'type':'object',
                'properties':{x:{'type':'number'} for x in ('x','y','width','height')},
                'required':['x','y','width','height'],'additionalProperties':False}}))
    return result


def call_from(message,allowed):
    calls=message.get('tool_calls') if type(message) is dict else None
    if type(calls) is not list or len(calls)!=1:raise ValueError('Exactly one tool call required')
    call=calls[0];function=call['function'];name=function['name']
    if name not in allowed or type(call.get('id')) is not str:raise ValueError('Tool is not open')
    raw=function['arguments']
    if type(raw) is not str or len(raw.encode('utf-8'))>512000:raise ValueError('Arguments too large')
    args=parse_response(raw)
    if type(args) is not dict:raise ValueError('Tool arguments must be an object')
    return call['id'],name,args


def safe_assistant(message):
    # Never feed provider reasoning fields back into the conversation or traces.
    return {key:message[key] for key in ('role','content','tool_calls') if key in message}


async def independent_reading(provider,pipeline,images,line):
    messages=[{'role':'user','content':[{'type':'text','text':json.dumps(
        {'mode':'independent_reading','line':line},ensure_ascii=False)},*[x.part() for x in images]]}]
    read=[]
    for _ in range(12):
        available=[read_tool(READ_ORDER[:min(len(read)+1,4)])]
        if len(read)==4:available.append(tool('submit_reading',{'reading':{'type':['string','null']}}))
        message=await provider.chat(messages,tools=available)
        try:
            cid,name,args=call_from(message,{t['function']['name'] for t in available})
            if name=='read_file':
                if set(args)!={'path'} or args['path'] not in READ_ORDER[:min(len(read)+1,4)]:raise ValueError('Path is not open')
                path=args['path'];content=pipeline._repository.read(path)
                if len(read)<4 and path==READ_ORDER[len(read)]:read.append(path)
                result={'path':path,'content':content}
            else:
                if set(args)!={'reading'}:raise ValueError('Unexpected reading fields')
                value=args['reading']
                if value is not None and (type(value) is not str or not value.strip() or len(value)>1000 or '[неразборчиво' in value):raise ValueError('Invalid reading')
                return value
        except (ValueError,TypeError,KeyError,RecursionError,UnicodeError):
            raise LLMResponseFormatError('Не удалось получить независимое прочтение фрагмента') from None
        messages.extend([safe_assistant(message),{'role':'tool','tool_call_id':cid,'content':json.dumps(result,ensure_ascii=False)}])
    raise LLMResponseFormatError('Независимое чтение не завершилось')


async def resolve_ambiguity(provider,pipeline,images,line):
    if type(line) is not str or MARKER not in line or len(line)>16000:
        raise AccessDenied('Expected a bounded line with unreadable markers')
    groups=[]
    for index in range(line.count(MARKER)):
        parts=line.split(MARKER)
        # One target; other unresolved positions remain data, never candidate suggestions.
        target=MARKER.join(parts[:index+1])+'⟪ФРАГМЕНТ⟫'+MARKER.join(parts[index+1:])
        readers=[asyncio.create_task(independent_reading(provider,pipeline,images,target)) for _ in range(3)]
        try:
            votes=await asyncio.gather(*readers)
        except BaseException:
            for reader in readers:reader.cancel()
            await asyncio.gather(*readers,return_exceptions=True)
            raise
        groups.append(votes)
    readings=[pipeline.majority(votes) for votes in groups]
    parts=line.split(MARKER);resolved=parts[0]
    for reading,tail in zip(readings,parts[1:]):resolved+=(MARKER if reading is None else reading)+tail
    pipeline.record_resolved_line(line,resolved,groups)
    return {'reading':readings[0] if len(readings)==1 else None,'line':resolved,'readings':readings}


async def run_pipeline(p,images,provider,*,max_turns=32,trace=None):
    messages=[{'role':'user','content':[{'type':'text','text':json.dumps(
        {'mode':'grading','solution_image_ids':p._image_ids,'figures_enabled':p._figures_enabled},ensure_ascii=False)},
        *[image.part() for image in images]]}]
    failures={};reviews=0;crops=0
    for _ in range(max_turns):
        available=tools_for(p)
        phase=('ocr','analysis','grading')[p.stage]
        active=provider
        if trace:
            from app.grading.v2_service import ObservedProvider
            trace.active_phase=phase
            active=ObservedProvider(provider,trace,phase)
        message=await active.chat(messages,tools=available)
        try:
            cid,name,args=call_from(message,{x['function']['name'] for x in available})
        except (ValueError,KeyError,TypeError,RecursionError,UnicodeError):
            raise LLMResponseFormatError('Модель нарушила порядок инструментальных вызовов') from None
        try:
            if name=='review_image':
                if set(args)!={'index'} or type(args['index']) is not int or not 1<=args['index']<=len(images) or reviews>=8:
                    raise AccessDenied('Invalid image index or review limit')
                reviews+=1;result={'reviewed':args['index']}
            elif name=='resolve_ambiguity':
                if set(args)!={'line'} or type(args['line']) is not str:raise AccessDenied('Invalid ambiguity arguments')
                result=await resolve_ambiguity(active,p,images,args['line'])
            elif name=='crop_figure':
                if set(args)!={'image_id','bbox'} or args['image_id'] not in p._image_ids or crops>=8:
                    raise AccessDenied('Invalid crop arguments or limit')
                metadata,data=crop_diagram(images[p._image_ids.index(args['image_id'])],args['image_id'],args['bbox'])
                if trace is None:raise AccessDenied('Artifact storage unavailable')
                trace.add_image(metadata,data);p.add_artifact(metadata);crops+=1;result={'artifact':metadata}
            else:result=await p.execute(name,args)
        except AccessDenied as exc:
            result={'accepted':False,'errors':[str(exc)]}
        messages.extend([safe_assistant(message),{'role':'tool','tool_call_id':cid,'content':json.dumps(result,ensure_ascii=False)}])
        if name=='review_image' and 'reviewed' in result:
            messages.append({'role':'user','content':[images[args['index']-1].part()]})
        if name=='write_file' and not result.get('accepted') and not result.get('rejected'):
            failures[p.stage]=failures.get(p.stage,0)+1
            if failures[p.stage]>=4:raise LLMResponseFormatError('Результат этапа не прошёл четыре попытки проверки')
        if name=='write_file' and result.get('accepted') and trace:
            kind={'ocr_result.json':'ocr','analysis_result.json':'analysis_v3','result.json':'final_v3'}[args['path']]
            trace.add_json(kind,p.accepted_results[args['path']])
        if p.complete:return p.finalize()
    raise LLMResponseFormatError('Проверка не завершилась за допустимое число вызовов')


async def run_prepared(settings,task,image_ids,images,trace):
    from app.grading.provider import Provider
    p=Pipeline(task,image_ids,figures_enabled=settings.local_demo_ai.figures_enabled)
    mock=settings.llm.provider=='mock' and settings.vision_llm.provider=='mock'
    if not mock and not settings.local_demo_ai.allow_live:
        from app.grading.internal_contract import InternalGradingError
        raise InternalGradingError('live_provider_disabled','Реальные вызовы модели выключены',503)
    provider=MockProvider() if mock else Provider(settings.llm)
    try:
        trace.task_snapshot=deepcopy(task)
        raw=await run_pipeline(p,images,provider,max_turns=settings.photo.max_model_turns,trace=trace)
        trace.contract_pipeline=p
        if getattr(p,'rejection',None):
            from app.grading.internal_reports import InternalReportSink
            sink=InternalReportSink(trace.run_id,solution_image_ids=list(image_ids))
            await sink.record(p.rejection)
            trace.rejection_code=p.rejection
        return raw
    finally:await provider.close()


class MockProvider:
    """Deterministic tool client; it cannot bypass any file or JSON gate."""
    def __init__(self):self.calls=0;self.reads=[]
    async def close(self):pass
    async def chat(self,messages,tools=None,**kwargs):
        self.calls+=1
        readable=next((t['function']['parameters']['properties']['path']['enum'] for t in tools if t['function']['name']=='read_file'),[])
        path=next((x for x in readable if x not in self.reads),None)
        if path:
            self.reads.append(path);return tool_call('read_file',{'path':path},self.calls)
        write=next(t for t in tools if t['function']['name']=='write_file')
        path=write['function']['parameters']['properties']['path']['enum'][0]
        files={}
        for message in messages:
            if message['role']=='tool':
                value=json.loads(message['content'])
                if 'path' in value:files[value['path']]=value
        if path=='ocr_result.json':
            value={'steps':[{'id':'s1','type':'other','title':'Запись',
                'lines':['Демонстрация mock: изображения не распознавались.'],'figure':None}],'answer':None}
        elif path=='analysis_result.json':
            value=json.loads(files['ocr_result.json']['content'])
            for step in value['steps']:step['analysis']={'status':'ok','explanation':'Разбор шага','caused_by':[]}
        else:
            data=files[READ_ORDER[12]]['request_data']
            value={**data,'is_graded':True,'rejection_reason':'','solution':json.loads(files['analysis_result.json']['content']),
                'grading':{'score':0,'criterion':'Демонстрация','explanation':'Это тест интерфейса, а не оценка работы.'}}
        return tool_call('write_file',{'path':path,'content':json.dumps(value,ensure_ascii=False)},self.calls)


async def prepare_task(settings,metadata,task_image,trace):
    """Separate condition extraction; its data is still hidden from OCR by Pipeline."""
    from app.grading.v2_service import V2MockProvider, ObservedProvider, _json_stage, _preparation_errors
    from app.grading.provider import Provider, PREP_PROMPT
    from app.grading.service import TaskPreparationError
    from app.grading.package import MAX_SCORES
    provider=V2MockProvider() if settings.llm.provider=='mock' else Provider(settings.llm)
    try:
        data=await _json_stage(ObservedProvider(provider,trace,'preparation'),trace,'preparation',[
            {'role':'system','content':PREP_PROMPT},{'role':'user','content':[task_image.part()]}],_preparation_errors)
        if data['status']!='ready':raise TaskPreparationError('Не удалось прочитать условие и ответ')
        return {'id':metadata['task_id'],'task_number':metadata['task_number'],
                'max_score':MAX_SCORES[metadata['task_number']],**{k:data[k] for k in
                ('statement','reference_answer','reference_solution')}}
    finally:await provider.close()
