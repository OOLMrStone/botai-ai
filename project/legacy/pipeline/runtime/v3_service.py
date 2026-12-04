"""Three isolated v3 contexts; only server-validated data crosses stage boundaries."""
import asyncio
from copy import deepcopy
import json

from app.core.errors import LLMResponseFormatError, ValidationError
from app.grading.file_access import READ_ORDER, READER_PATH, AccessDenied
from app.grading.pipeline import Pipeline, MARKER, REJECTIONS
from app.grading.validator import parse_response
from app.grading.v2_artifacts import crop_diagram
from app.grading.retry import invalid_response, classify
from app.grading.reader import STRIPS, enlarged, strips


MAX_ATTEMPTS = 4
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
    if p.stage==0:
        result += [tool('resolve_ambiguity',{
            'step_id':{'type':'string','pattern':'^s[1-9][0-9]{0,2}$'},
            'line_index':{'type':'integer','minimum':0,'maximum':63},'line':{'type':'string'}})]
        if p._figures_enabled:
            result.append(tool('crop_figure',{'image_id':{'type':'string'},'bbox':{'type':'object',
                'properties':{x:{'type':'number'} for x in ('x','y','width','height')},
                'required':['x','y','width','height'],'additionalProperties':False}}))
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


async def independent_reading(provider,pipeline,images,line):
    rules=pipeline._repository.read(READER_PATH)
    messages=[{'role':'system','content':f'# {READER_PATH}\n{rules}'},
        {'role':'user','content':[{'type':'text','text':json.dumps(
            {'mode':'independent_reading','line':line},ensure_ascii=False)},*[x.part() for x in images]]}]
    truncated=False;think=True
    for attempt in range(MAX_ATTEMPTS):
        try:
            message=await provider.chat(messages,tools=None,max_output_tokens=4096,think=think)
        except LLMResponseFormatError as exc:
            if getattr(exc,'_trace_unavailable',False):raise
            if exc.details.get('provider_failure')!='provider_output_truncated' or truncated:raise
            truncated=True;think=False
            if attempt==MAX_ATTEMPTS-1:raise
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
            if reading is not None:reading.encode('utf-8')
            return reading
        except (ValueError,TypeError,KeyError,RecursionError,UnicodeError):
            if attempt==MAX_ATTEMPTS-1:
                raise LLMResponseFormatError('Не удалось получить независимое прочтение фрагмента') from None
            # Invalid responses are never votes and cannot grant file access.
            if type(message) is dict and not message.get('tool_calls'):
                messages.append(safe_assistant(message))
            messages.append({'role':'user','content':json.dumps({
                'accepted':False,'errors':['invalid_reading_response']})})
    raise LLMResponseFormatError('Независимое чтение не завершилось')


async def resolve_ambiguity(provider,pipeline,images,line,*,step_id,line_index):
    pipeline.reading_address(step_id,line_index)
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
    pipeline.record_resolved_line(line,resolved,groups,step_id=step_id,line_index=line_index)
    return {'step_id':step_id,'line_index':line_index,
            'reading':readings[0] if len(readings)==1 else None,'line':resolved,'readings':readings}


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


def reading_value(message):
    if type(message) is not dict or message.get('tool_calls'):raise ValueError('Expected ordinary JSON')
    raw=message.get('content')
    if type(raw) is not str or len(raw.encode('utf-8'))>256000:raise ValueError('Bounded JSON required')
    value=parse_response(raw.strip(' \t\r\n'))
    if type(value) is not dict or set(value)!={'reading'}:raise ValueError('Expected only reading')
    text=value['reading']
    if type(text) is not str or not text.strip() or len(text.encode('utf-8'))>256000:
        raise ValueError('Expected nonempty bounded reading')
    return text


async def reading_step(provider,system,data,images,*,step,budget,trace):
    """A literal-reading operation owns its context and four format attempts."""
    messages=[{'role':'system','content':system},{'role':'user','content':[
        {'type':'text','text':json.dumps(data,ensure_ascii=False)},*[image.part() for image in images]]}]
    think=True
    for attempt in range(1,MAX_ATTEMPTS+1):
        budget.consume()
        if trace:trace.step_context={'phase':'ocr','step':step,'attempt':attempt,'max_attempts':MAX_ATTEMPTS}
        try:
            message=await provider.chat(messages,tools=None,max_output_tokens=8000,think=think)
        except LLMResponseFormatError as exc:
            if getattr(exc,'_trace_unavailable',False):raise
            stage_failure(exc,'ocr',attempt,trace,step=step);think=False
            messages.append({'role':'user','content':json.dumps({'accepted':False,
                'errors':[classify(exc,'ocr')['reason_code']]})})
            continue
        try:return reading_value(message)
        except (ValueError,TypeError,KeyError,RecursionError,UnicodeError):
            error=invalid_response('Не удалось получить полную расшифровку решения',
                ['$.reading: invalid_stage_response: expected one nonempty bounded reading string'])
            stage_failure(error,'ocr',attempt,trace,step=step)
            if type(message) is dict and not message.get('tool_calls'):messages.append(safe_assistant(message))
            messages.append({'role':'user','content':json.dumps({'accepted':False,
                'errors':['$.reading: expected one nonempty bounded reading string']})})


async def read_ocr_photos(p,packet,images,provider,*,budget,trace):
    """Use the v2 strip geometry with isolated ordinary-text JSON readers."""
    paths={'tasks/common/prompts/ocr.md','tasks/{task_number}/prompts/ocr_specialties.md'}
    instructions=[item for item in packet['instructions'] if item['path'] in paths]
    instructions.append({'path':READER_PATH,'content':p._repository.read(READER_PATH)})
    system='\n\n'.join(f"# {item['path']}\n{item['content']}" for item in instructions)
    readings=[]
    for photo,image in enumerate(images,1):
        for number,strip in enumerate(strips(image),1):
            reading=await reading_step(provider,system,
                {'mode':'strip_reading','photo':photo,'strip':number,'strip_count':STRIPS},[strip],
                step=f'ocr.photo.{photo}.strip.{number}',budget=budget,trace=trace)
            readings.append({'photo':photo,'strip':number,'reading':reading})
    whole=[enlarged(image) for image in images]
    joined=await reading_step(provider,system,{'mode':'join_reading','strips':readings},whole,
        step='ocr.join',budget=budget,trace=trace)
    return whole,joined


async def run_pipeline(p,images,provider,*,max_turns=32,trace=None):
    budget=ModelTurnBudget(max_turns);crops=0
    while not p.complete:
        packet=p.prepare_stage();phase=packet['stage'];stage=p.stage
        available=tools_for(p)
        failures=0;protocol_repairs=0;think=True
        active=provider
        if trace:
            from app.grading.v2_service import ObservedProvider
            trace.active_phase=phase
            active=ObservedProvider(provider,trace,phase)
        stage_images=images
        if stage==0 and images:
            stage_images,reading=await read_ocr_photos(p,packet,images,active,budget=budget,trace=trace)
            packet={**packet,'data':{**packet['data'],'reading':reading}}
        messages=stage_messages(packet,stage_images)
        step='ocr.structure' if stage==0 else phase
        while p.stage==stage and not p.complete:
            budget.consume()
            if trace:trace.step_context={'phase':phase,'step':step,'attempt':failures+1,'max_attempts':MAX_ATTEMPTS}
            try:
                message=await active.chat(messages,tools=available or None,think=think)
            except LLMResponseFormatError as exc:
                if getattr(exc,'_trace_unavailable',False):raise
                failures+=1;stage_failure(exc,phase,failures,trace,step=step)
                think=False
                messages.append({'role':'user','content':json.dumps({'accepted':False,
                    'errors':[classify(exc,phase)['reason_code']]})})
                continue
            # Other provider errors may have an uncertain outcome; never replay them.
            if type(message) is dict and message.get('tool_calls'):
                try:
                    cid,name,args=call_from(message,{x['function']['name'] for x in available})
                except (ValueError,KeyError,TypeError,RecursionError,UnicodeError):
                    repair=repair_tool_messages(message,available)
                    if repair is None or protocol_repairs:
                        raise LLMResponseFormatError('Модель нарушила порядок инструментальных вызовов') from None
                    protocol_repairs+=1;messages.extend(repair);think=False
                    continue
                try:
                    if name=='resolve_ambiguity':
                        if set(args)!={'step_id','line_index','line'} or type(args['line']) is not str:raise AccessDenied('Invalid ambiguity arguments')
                        result=await resolve_ambiguity(active,p,stage_images,args['line'],step_id=args['step_id'],line_index=args['line_index'])
                    elif name=='crop_figure':
                        if set(args)!={'image_id','bbox'} or type(args['image_id']) is not str or args['image_id'] not in p._image_ids or crops>=8:
                            raise AccessDenied('Invalid crop arguments or limit')
                        try:
                            metadata,data=crop_diagram(images[p._image_ids.index(args['image_id'])],args['image_id'],args['bbox'])
                        except ValidationError as exc:raise AccessDenied(str(exc)) from None
                        if trace is None:raise AccessDenied('Artifact storage unavailable')
                        trace.add_image(metadata,data);p.add_artifact(metadata);crops+=1;result={'artifact':metadata}
                    else:
                        if set(args)!={'reason'} or type(args['reason']) is not str:raise AccessDenied('Invalid rejection arguments')
                        result=await p.execute(name,args)
                except AccessDenied as exc:
                    result={'accepted':False,'errors':[str(exc)]}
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
    return p.finalize()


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
    """Deterministic JSON producer for every reading and validated grading stage."""
    def __init__(self):self.calls=0
    async def close(self):pass
    async def chat(self,messages,tools=None,**kwargs):
        self.calls+=1
        content=messages[1]['content']
        data=json.loads(content[0]['text'] if type(content) is list else content)
        phase=data.get('stage')
        if data.get('mode') in ('strip_reading','join_reading'):
            value={'reading':'Демонстрация mock: изображения не распознавались.'}
        elif phase=='ocr':
            value={'steps':[{'id':'s1','type':'other','title':'Запись',
                'lines':['Демонстрация mock: изображения не распознавались.'],'figure':None}],'answer':None}
        elif phase=='analysis':
            files={item['path']:item['content'] for item in data['files']}
            value={'statuses':[{'id':step['id'],'status':'ok','explanation':'Разбор шага','caused_by':[]}
                for step in json.loads(files['ocr_result.json'])['steps']]}
        else:
            value={'grading':{'score':0,'criterion':'Демонстрация','explanation':'Это тест интерфейса, а не оценка работы.'}}
        return {'role':'assistant','content':json.dumps(value,ensure_ascii=False)}


async def prepare_task(settings,metadata,task_image,trace):
    """Separate condition extraction; its data is still hidden from OCR by Pipeline."""
    from app.grading.v2_service import V2MockProvider, ObservedProvider, _candidate
    from app.grading.provider import Provider, PREP_PROMPT
    from app.grading.service import TaskPreparationError
    from app.grading.package import MAX_SCORES
    from app.grading.retry import run_step
    from tasks.common.contracts import preparation_contract
    provider=V2MockProvider() if settings.llm.provider=='mock' else Provider(settings.llm)
    try:
        observed=ObservedProvider(provider,trace,'preparation')
        messages=[{'role':'system','content':PREP_PROMPT},
                  {'role':'user','content':[task_image.part()]}]

        async def attempt(_):
            data,raw=await _candidate(observed,messages)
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
