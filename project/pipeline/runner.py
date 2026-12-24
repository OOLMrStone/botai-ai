"""Three isolated v3 contexts; only server-validated data crosses stage boundaries."""
import asyncio
from copy import deepcopy
from contextlib import nullcontext
import json
import re

from pipeline.common.helpers.system.errors import LLMError, LLMResponseFormatError
from pipeline.files import READ_ORDER, READER_PATH, AccessDenied
from pipeline.state import Pipeline, MARKER, REJECTIONS
from pipeline.common.helpers.validation.json import parse_response
from pipeline.common.helpers.validation.tex_validation import tex_errors
from pipeline.common.helpers.validation.notation import math_notation_errors
from pipeline.retries import invalid_response, classify, retryable
from pipeline.common.helpers.system.retry import MAX_ATTEMPTS, backoff
from pipeline.common.helpers.system.mock_provider import MockProvider
from pipeline.common.helpers.images.transforms import STRIPS, enlarged, strips


STAGE_OUTPUTS = ('ocr_result.json', 'analysis_result.json', 'result.json')


def tool_call(name,args,index=0):
    return {'role':'assistant','tool_calls':[{'id':f'call-{index}','type':'function',
            'function':{'name':name,'arguments':json.dumps(args,ensure_ascii=False)}}]}


def tool(name,properties):
    return {'type':'function','function':{'name':name,'description':name,
            'parameters':{'type':'object','properties':properties,'required':list(properties),
                          'additionalProperties':False}}}


def tools_for(p):
    """Capabilities are phase-specific; repository reads and writes stay server-side."""
    result=[]
    if p.stage<2:
        result.append(tool('reject_submission',{'reason':{'type':'string','enum':[x for x in REJECTIONS if x!='unreadable']}}))
    return result


def call_from(message,allowed):
    calls=message.get('tool_calls') if type(message) is dict else None
    if type(calls) is not list or len(calls)!=1:raise ValueError('Exactly one tool call required')
    call=calls[0]
    if type(call) is not dict or type(call.get('function')) is not dict:raise ValueError('Invalid tool call')
    function=call['function'];name=function.get('name');cid=call.get('id')
    if type(name) is not str or name not in allowed:raise ValueError('Tool is not open')
    if type(cid) is not str or not cid or len(cid)>200:raise ValueError('Invalid call ID')
    raw=function.get('arguments')
    if type(raw) is not str or len(raw.encode('utf-8'))>512000:raise ValueError('Arguments too large')
    args=parse_response(raw.strip(' \t\r\n'))
    if type(args) is not dict:raise ValueError('Tool arguments must be an object')
    return cid,name,args


def safe_assistant(message):
    # Reasoning, tool protocol and drafts are transient and local to this stage.
    return {key:message[key] for key in ('role','content','tool_calls','reasoning_content') if key in message}


def repair_tool_messages(message,available):
    """Only identifiable calls to offered actions can receive one protocol repair."""
    if type(message) is not dict:return None
    calls=message.get('tool_calls')
    if type(calls) is not list or not 1<=len(calls)<=8:return None
    allowed={t['function']['name'] for t in available};ids=[]
    for call in calls:
        if type(call) is not dict or type(call.get('function')) is not dict:return None
        function=call['function'];cid=call.get('id');raw=function.get('arguments')
        if (type(cid) is not str or not cid or len(cid)>200 or cid in ids
                or type(function.get('name')) is not str or function['name'] not in allowed
                or type(raw) is not str):return None
        try:
            if len(raw.encode('utf-8'))>512000:return None
        except UnicodeError:return None
        ids.append(cid)
    error='exactly_one_tool_call_required' if len(ids)>1 else 'invalid_tool_arguments'
    return [safe_assistant(message),*({'role':'tool','tool_call_id':cid,
        'content':json.dumps({'accepted':False,'errors':[error]})} for cid in ids)]


def stage_messages(packet,images):
    """Trusted instruction files get system priority; all task artifacts remain data."""
    system='\n\n'.join(f"# {item['path']}\n{item['content']}" for item in packet['instructions'])
    data=json.dumps({'stage':packet['stage'],**packet['data']},ensure_ascii=False)
    content=([{'type':'text','text':data},*[image.part() for image in images]]
             if packet['stage']=='ocr' else data)
    return [{'role':'system','content':system},{'role':'user','content':content}]


def reader_instructions(pipeline):
    paths=('pipeline/common/prompts/ocr.md','pipeline/{task_number}/prompts/ocr_specialties.md',READER_PATH)
    return '\n\n'.join(f'# {path}\n{pipeline._repository.read(path)}' for path in paths)


async def independent_reading(provider,pipeline,images,line,*,budget=None,trace=None,step='ocr.resolve'):
    messages=[{'role':'system','content':reader_instructions(pipeline)},
        {'role':'user','content':[{'type':'text','text':json.dumps(
            {'mode':'independent_reading','line':line},ensure_ascii=False)},*[x.part() for x in images]]}]
    truncated=False
    for attempt in range(MAX_ATTEMPTS):
        if budget is not None:budget.consume()
        context={'phase':'ocr','step':step,'attempt':attempt+1,'max_attempts':MAX_ATTEMPTS}
        if trace:trace.step_context=context
        try:
            message=await provider.chat(messages,tools=None,max_output_tokens=4096,think=False)
        except LLMError as exc:
            exc.details.update(context)
            if isinstance(exc,LLMResponseFormatError):
                if getattr(exc,'_trace_unavailable',False):raise
                if exc.details.get('provider_failure')!='provider_output_truncated' or truncated:raise
                truncated=True
                if attempt==MAX_ATTEMPTS-1:raise
                continue
            if not retryable(exc) or attempt==MAX_ATTEMPTS-1:raise
            await backoff(attempt+1)
            continue
        try:
            if type(message) is not dict or message.get('tool_calls'):raise ValueError('Expected JSON')
            raw=message.get('content')
            if type(raw) is not str or len(raw.encode('utf-8'))>16384:raise ValueError('Invalid reading response')
            value=parse_response(raw.strip(' \t\r\n'))
            if type(value) is not dict or set(value)!={'reading'}:raise ValueError('Unexpected reading fields')
            reading=value['reading']
            if reading is not None and (type(reading) is not str or not reading.strip()
                    or len(reading)>1000 or '[неразборчиво' in reading):raise ValueError('Invalid reading')
            if reading is not None:
                reading.encode('utf-8')
                if '\n' in reading or '\r' in reading:raise ValueError('Expected one fragment')
                full=line.replace('⟪ФРАГМЕНТ⟫',reading)
                if math_notation_errors(full) or await tex_errors(full):raise ValueError('Invalid fragment TeX')
            return reading
        except (ValueError,TypeError,KeyError,RecursionError,UnicodeError):
            if attempt==MAX_ATTEMPTS-1:
                raise LLMResponseFormatError('Не удалось получить независимое прочтение фрагмента',
                                             details=context) from None
            # Invalid responses are never votes and cannot grant file access.
            if type(message) is dict and not message.get('tool_calls'):
                messages.append(safe_assistant(message))
            messages.append({'role':'user','content':json.dumps({
                'accepted':False,'errors':['invalid_reading_response']})})
    raise LLMResponseFormatError('Независимое чтение не завершилось')


async def resolve_reading(provider,pipeline,images,source,*,budget=None,trace=None):
    """Collect three independent votes per merge marker; never accept partial evidence."""
    if pipeline.stage!=0 or pipeline.complete or not pipeline.allowed_write_paths or pipeline.reading_lines is not None:
        raise AccessDenied('Reading resolution is closed')
    errors=pipeline.reading_errors(source)
    if errors:raise AccessDenied('Invalid merge reading')
    votes={}
    for line_index,line in enumerate(source['lines']):
        parts=line.split(MARKER)
        for index in range(len(parts)-1):
            target=MARKER.join(parts[:index+1])+'⟪ФРАГМЕНТ⟫'+MARKER.join(parts[index+1:])
            async def read(reader):
                with trace.isolated_step() if trace else nullcontext():
                    return await independent_reading(provider,pipeline,images,target,
                        budget=budget,trace=trace,
                        step=f'ocr.resolve.line.{line_index+1}.fragment.{index+1}.reader.{reader}')
            readers=[asyncio.create_task(read(reader)) for reader in range(1,4)]
            try:
                votes[line_index,index]=await asyncio.gather(*readers)
            except BaseException:
                for reader in readers:reader.cancel()
                await asyncio.gather(*readers,return_exceptions=True)
                raise
    return votes


def stage_failure(error,phase,attempt,trace,*,step=None):
    exhausted=attempt>=MAX_ATTEMPTS
    facts={**classify(error,phase),'step':step or phase,'attempt':attempt,
           'max_attempts':MAX_ATTEMPTS,'exhausted':exhausted}
    error.details.update(facts)
    if trace:
        trace.emit('validation_failed',phase,{**facts,'valid':False,'code':error.code})
        if not exhausted:trace.emit('retry',phase,{**facts,'attempt':attempt+1,'code':facts['reason_code']})
    if exhausted:raise error


class ModelTurnBudget:
    """One call ceiling across strips, join, structure, analysis and grading."""
    def __init__(self,maximum):self.maximum=maximum;self.used=0
    def consume(self):
        if self.used>=self.maximum:
            raise LLMResponseFormatError('Проверка не завершилась за допустимое число вызовов')
        self.used+=1


def join_feedback(errors):
    """Report errors in the same row format the reader was asked to produce."""
    def path(match):
        column = 0 if match[1] == 'lines' else 1
        return '$.rows' + (f'{match[2]}[{column}]' if match[2] else '')

    return ['$.rows: return [text,[page,left,top,right,bottom]] per row, bounds 0..1000',
            *(re.sub(r'^\$\.(lines|regions)(\[\d+\])?', path, e) for e in errors)]


def unpack_join(value):
    """Keep ordered pairs together until the boundary of the existing reading contract."""
    if type(value) is not dict or 'rows' not in value:
        return value  # Previously captured responses use parallel arrays.
    rows = value['rows']
    if (set(value) != {'rows'} or type(rows) is not list or not 1 <= len(rows) <= 2000
            or any(type(row) is not list or len(row) != 2 for row in rows)):
        raise ValueError('Expected pairs of text and coordinates')
    return {'lines': [row[0] for row in rows], 'regions': [row[1] for row in rows]}


def reading_value(message):
    if type(message) is not dict or message.get('tool_calls'):raise ValueError('Expected ordinary JSON')
    raw=message.get('content')
    if type(raw) is not str or len(raw.encode('utf-8'))>256000:raise ValueError('Bounded JSON required')
    return parse_response(raw.strip(' \t\r\n'))


async def reading_step(provider,pipeline,system,data,images,*,step,budget,trace,accept=None):
    """A reading operation owns one context and four format/transport attempts."""
    messages=[{'role':'system','content':system},{'role':'user','content':[
        {'type':'text','text':json.dumps(data,ensure_ascii=False)},*[image.part() for image in images]]}]
    for attempt in range(1,MAX_ATTEMPTS+1):
        budget.consume()
        if trace:trace.step_context={'phase':'ocr','step':step,'attempt':attempt,'max_attempts':MAX_ATTEMPTS}
        try:
            message=await provider.chat(messages,tools=None,max_output_tokens=65_536,think=data['mode']=='join_reading')
        except LLMError as exc:
            if not retryable(exc) or attempt == MAX_ATTEMPTS:raise
            stage_failure(exc,'ocr',attempt,trace,step=step)
            if not isinstance(exc,LLMResponseFormatError):
                await backoff(attempt)
                continue
            messages.append({'role':'user','content':json.dumps({'accepted':False,
                'errors':[classify(exc,'ocr')['reason_code']]})})
            continue
        try:
            value=reading_value(message)
            if data['mode'] == 'join_reading':
                value = unpack_join(value)
            errors=pipeline.reading_errors(value,allow_empty=data['mode']=='strip_reading')
        except (ValueError,TypeError,KeyError,RecursionError,UnicodeError):
            errors=['$: invalid_stage_response: expected bounded JSON with reading lines']
        if not errors:errors=await tex_errors(value)
        if not errors and accept is not None:
            result=await accept(value)
            errors=result.get('errors',[])
        if not errors:return value
        error=invalid_response('Не удалось получить полную расшифровку решения',errors)
        stage_failure(error,'ocr',attempt,trace,step=step)
        if attempt == MAX_ATTEMPTS:
            raise error
        if data['mode'] == 'join_reading':
            # Restart from the accepted strips, without anchoring on a rejected transcription.
            messages = messages[:2]
            errors = join_feedback(errors)
        elif type(message) is dict and not message.get('tool_calls'):
            messages.append(safe_assistant(message))
        messages.append({'role':'user','content':json.dumps({'accepted':False,'errors':errors[:30]})})


async def read_ocr_photos(p,images,provider,*,budget,trace,on_strip=None,accepted_strips=()):
    """Read strips, merge, resolve uncertainty and freeze TeX before layout."""
    if not images:raise AccessDenied('Solution photographs are required before reading')
    system=reader_instructions(p)
    readings=list(accepted_strips)
    accepted_positions={(item['photo'],item['strip']) for item in readings}
    for photo,image in enumerate(images,1):
        for number,strip in enumerate(strips(image),1):
            if (photo,number) in accepted_positions:
                continue
            reading=await reading_step(provider,p,system,
                {'mode':'strip_reading','photo':photo,'strip':number,'strip_count':STRIPS},[strip],
                step=f'ocr.photo.{photo}.strip.{number}',budget=budget,trace=trace)
            accepted = {'photo':photo,'strip':number,**reading}
            readings.append(accepted)
            if on_strip is not None:
                on_strip({**accepted, 'lines': accepted['lines'].copy()})
    whole=[enlarged(image) for image in images]

    async def accept(source):
        votes=await resolve_reading(provider,p,whole,source,budget=budget,trace=trace)
        return await p.accept_reading(source,votes)

    await reading_step(provider,p,system,{'mode':'join_reading','strips':readings},whole,
        step='ocr.join',budget=budget,trace=trace,accept=accept)


async def run_pipeline(p,images,provider,*,max_turns=32,trace=None,navigation=False):
    budget=ModelTurnBudget(max_turns)
    while not p.complete:
        packet=p.prepare_stage();phase=packet['stage'];stage=p.stage
        available=tools_for(p)
        failures=0;protocol_repairs=0
        active=provider
        if trace:
            from pipeline.common.helpers.system.observed_provider import ObservedProvider
            trace.active_phase=phase
            active=ObservedProvider(provider,trace,phase)
        if stage==0 and p.reading_lines is None:
            await read_ocr_photos(p,images,active,budget=budget,trace=trace)
            packet=p.prepare_stage()
        messages=stage_messages(packet,[])
        step='ocr.structure' if stage==0 else phase
        while p.stage==stage and not p.complete:
            budget.consume()
            if trace:trace.step_context={'phase':phase,'step':step,'attempt':failures+1,'max_attempts':MAX_ATTEMPTS}
            try:
                message=await active.chat(messages,tools=available or None,think=phase in ('analysis','grading'))
            except LLMError as exc:
                if not retryable(exc):raise
                failures+=1;stage_failure(exc,phase,failures,trace,step=step)
                if not isinstance(exc,LLMResponseFormatError):
                    await backoff(failures)
                    continue
                messages.append({'role':'user','content':json.dumps({'accepted':False,
                    'errors':[classify(exc,phase)['reason_code']]})})
                continue
            if type(message) is dict and message.get('tool_calls'):
                try:
                    cid,name,args=call_from(message,{x['function']['name'] for x in available})
                except (ValueError,KeyError,TypeError,RecursionError,UnicodeError):
                    repair=repair_tool_messages(message,available)
                    if repair is None or protocol_repairs:
                        raise LLMResponseFormatError('Модель нарушила порядок инструментальных вызовов') from None
                    failures+=1
                    error=invalid_response('Модель нарушила формат инструментального вызова',
                                           ['invalid_tool_arguments'])
                    stage_failure(error,phase,failures,trace,step=step)
                    protocol_repairs+=1;messages.extend(repair)
                    continue
                try:
                    if set(args)!={'reason'} or type(args['reason']) is not str:raise AccessDenied('Invalid rejection arguments')
                    result=await p.execute(name,args)
                except AccessDenied as exc:
                    result={'accepted':False,'errors':[str(exc)]}
                    failures+=1
                    error=invalid_response('Некорректные аргументы инструмента',result['errors'])
                    stage_failure(error,phase,failures,trace,step=step)
                messages.extend([safe_assistant(message),{'role':'tool','tool_call_id':cid,'content':json.dumps(result,ensure_ascii=False)}])
                continue
            raw=message.get('content') if type(message) is dict else None
            result=await p.accept_response(raw)
            if result.get('accepted'):
                if trace:
                    kind=('ocr','analysis_v3','final_v3')[stage]
                    trace.add_json(kind,p.accepted_results[STAGE_OUTPUTS[stage]])
            elif not result.get('rejected'):
                failures+=1
                error=invalid_response('Результат этапа не прошёл проверку',result.get('errors',[]))
                stage_failure(error,phase,failures,trace,step=step)
                if type(message) is dict:messages.append(safe_assistant(message))
                messages.append({'role':'user','content':json.dumps(result,ensure_ascii=False)})
        if trace:trace.step_context={}
    raw = p.finalize()
    if navigation and trace and not getattr(p, 'rejection', None):
        from pipeline.locations import attach_navigation
        await attach_navigation(provider, trace, images, p.accepted_results[STAGE_OUTPUTS[0]]['steps'],
                                p.reading_lines, budget)
    return raw


async def run_prepared(settings,task,image_ids,images,trace):
    from pipeline.common.helpers.system.provider import Provider
    p=Pipeline(task,image_ids,figures_enabled=settings.local_demo_ai.figures_enabled)
    mock=settings.llm.provider=='mock' and settings.vision_llm.provider=='mock'
    if not mock and not (settings.local_demo_ai.allow_live or settings.internal_grading.enabled):
        from pipeline.common.helpers.system.errors import InternalGradingError
        raise InternalGradingError('live_provider_disabled','Реальные вызовы модели выключены',503)
    provider=MockProvider() if mock else Provider(settings.llm)
    try:
        trace.task_snapshot=deepcopy(task)
        raw=await run_pipeline(p,images,provider,max_turns=settings.photo.max_model_turns,trace=trace,navigation=not mock)
        trace.contract_pipeline=p
        if getattr(p,'rejection',None):
            from pipeline.common.helpers.system.rejection_reports import InternalReportSink
            sink=InternalReportSink(trace.run_id,solution_image_ids=list(image_ids))
            await sink.record(p.rejection)
            trace.rejection_code=p.rejection
        return raw
    finally:await provider.close()


async def prepare_task(settings,metadata,task_image,trace):
    """Separate condition extraction; its data is still hidden from OCR by Pipeline."""
    from pipeline.common.helpers.system.observed_provider import ObservedProvider
    from pipeline.common.helpers.validation.json import candidate
    from pipeline.files import instruction
    from pipeline.common.helpers.system.provider import Provider
    from pipeline.common.helpers.system.errors import TaskPreparationError
    from pipeline.task_config import MAX_SCORES
    from pipeline.retries import run_step
    from pipeline.common.contracts import preparation_contract
    provider=MockProvider() if settings.llm.provider=='mock' else Provider(settings.llm)
    try:
        observed=ObservedProvider(provider,trace,'preparation')
        messages=[{'role':'system','content':instruction('preparation.md')},
                  {'role':'user','content':[task_image.part()]}]

        async def attempt(_):
            data,raw=await candidate(observed,messages)
            errors=await preparation_contract.validate(data)
            if not errors:return data
            details='\n'.join(errors[:30])[:3000]
            messages.extend([{'role':'assistant','content':raw},
                {'role':'user','content':json.dumps({'accepted':False,
                    'errors':details.split('\n')},ensure_ascii=False)}])
            raise invalid_response('Модель не подготовила корректные данные этапа. Повтори проверку',errors)

        with trace.stage('preparation'):
            data=await run_step(trace,'preparation','preparation',attempt)
        if data['status']!='ready':raise TaskPreparationError('Не удалось прочитать условие и ответ')
        return {'id':metadata['task_id'],'task_number':metadata['task_number'],
                'max_score':MAX_SCORES[metadata['task_number']],**{k:data[k] for k in
                ('statement','reference_answer','reference_solution')}}
    finally:await provider.close()
