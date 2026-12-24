"""OCR strips, joins and structure have isolated contexts and one bounded call budget."""
from copy import deepcopy
from io import BytesIO
import json
from uuid import uuid4

from PIL import Image
import pytest

from pipeline.common.helpers.system.errors import LLMResponseFormatError, LLMTimeoutError
from pipeline import runner as v3_service
from pipeline.common.helpers.images.safe import SafeImage
from pipeline.common.helpers.system.observability import RunStore, Trace
from pipeline.state import Pipeline
from pipeline.common.helpers.images.transforms import enlarged, strips
from pipeline.tests.fixtures import task


def layout(ids=('l1', 'l2'), answer=()):
    return {'steps': [{'id': 's1', 'type': 'other', 'title': 'Запись',
                       'line_ids': list(ids)}], 'answer_line_ids': list(answer)}


async def test_structure_cannot_run_before_reading_is_committed():
    p = Pipeline(task(), ['image-1'])
    p.prepare_stage()
    result = await p.accept_response(json.dumps(layout()))
    assert not result['accepted']
    assert 'reading_not_accepted' in str(result['errors'])
    assert not p.accepted_results


async def test_fresh_run_without_photographs_cannot_bypass_reading():
    from pipeline.files import AccessDenied
    p=Pipeline(task(),['image-1']);provider=v3_service.MockProvider()
    with pytest.raises(AccessDenied,match='photographs'):
        await v3_service.run_pipeline(p,[],provider)
    assert provider.calls==0 and p.reading_lines is None and not p.accepted_results


async def test_majority_is_inserted_by_code_and_layout_cannot_rewrite_it():
    from pipeline.files import AccessDenied
    p = Pipeline(task(), ['image-1'])
    p.prepare_stage()
    source = {'lines': ['$x=[неразборчиво]$', '$7^2=49$']}
    assert (await p.accept_reading(source, {(0, 0): ['7', '7', '8']}))['accepted']
    assert p.reading_lines == [{'id': 'l1', 'text': '$x=7$'}, {'id': 'l2', 'text': '$7^2=49$'}]
    source['lines'][0] = '$x=999$'
    returned = p.reading_lines
    returned[0]['text'] = '$x=999$'
    assert p.reading_lines[0]['text'] == '$x=7$'
    with pytest.raises(AccessDenied):
        await p.accept_reading({'lines': ['$x=999$']}, {})
    invalid = layout()
    invalid['steps'][0]['lines'] = ['$x=999$', '$7^2=49$']
    assert not (await p.accept_response(json.dumps(invalid)))['accepted']
    assert (await p.accept_response(json.dumps(layout(answer=('l2',)))))['accepted']
    saved = p.accepted_results['ocr_result.json']
    assert saved['steps'][0]['lines'] == ['$x=7$', '$7^2=49$']
    assert saved['answer'] == '$7^2=49$'


@pytest.mark.parametrize('ids', [('l1',), ('l1', 'l1'), ('l2', 'l1'), ('l1', 'missing')])
async def test_structure_requires_each_source_id_exactly_once_in_order(ids):
    p = Pipeline(task(), ['image-1'])
    p.prepare_stage()
    assert (await p.accept_reading({'lines': ['$x=7$', '$7^2=49$']}, {}))['accepted']
    assert not (await p.accept_response(json.dumps(layout(ids))))['accepted']
    assert not p.accepted_results and p.stage == 0


async def test_unresolved_join_marker_requires_three_real_votes_before_freezing():
    p = Pipeline(task(), ['image-1'])
    p.prepare_stage()
    source = {'lines': ['$x=$ [неразборчиво]']}
    for votes in ({}, {(0, 0): ['7', '7']}, {(0, 0): [7, 7, None]}):
        assert not (await p.accept_reading(source, votes))['accepted']
        assert p.reading_lines is None
    assert (await p.accept_reading(source, {(0, 0): ['7', '8', None]}))['accepted']
    assert p.reading_lines[0]['text'] == source['lines'][0]
    assert (await p.accept_response(json.dumps(layout(('l1',)))))['accepted']


def photo(width=64,height=96):
    output=BytesIO()
    Image.new('RGB',(width,height),'white').save(output,'JPEG')
    return SafeImage(output.getvalue())


def request(messages):
    content=messages[1]['content']
    return json.loads(content[0]['text'] if type(content) is list else content)


def parts(messages):
    content=messages[1]['content']
    return [part for part in content if part.get('type')=='image_url'] if type(content) is list else []


@pytest.mark.parametrize('count',[1,4])
async def test_photo_path_reads_three_isolated_strips_joins_once_then_three_stages(count):
    images=[photo() for _ in range(count)];image_ids=[str(uuid4()) for _ in images]
    calls=[];joined=['ACCEPTED JOIN','повтор','повтор']
    class Provider(v3_service.MockProvider):
        async def chat(self,messages,tools=None,**kwargs):
            data=request(messages);mode=data.get('mode',data.get('stage'))
            calls.append(mode)
            assert kwargs['think'] is (mode in ('join_reading','analysis','grading'))
            assert len(messages)==2 and messages[0]['role']=='system'
            assert 'PRIVATE REASONING' not in json.dumps(messages)
            if mode in ('strip_reading','join_reading'):
                assert tools is None and kwargs['max_output_tokens']==65_536
                system=messages[0]['content']
                assert '# pipeline/common/prompts/ocr.md\n' in system
                assert '# pipeline/{task_number}/prompts/ocr_specialties.md\n' in system
                assert '# pipeline/common/prompts/reading.md\n' in system
                assert '# pipeline/common/prompts/main.md\n' not in system
                assert '# pipeline/{task_number}/contracts/ocr_contract.py\n' not in system
                assert 'SECRET ANSWER' not in json.dumps(messages) and 'SECRET STATEMENT' not in json.dumps(messages)
                if mode=='strip_reading':
                    assert data['strip_count']==3
                    assert parts(messages)==[strips(images[data['photo']-1])[data['strip']-1].part()]
                    assert 'STRIP ACCEPTED' not in json.dumps(messages)
                    value=[f"STRIP ACCEPTED {data['photo']}:{data['strip']}"]
                else:
                    assert data['strips']==[{'photo':p,'strip':s,'lines':[f'STRIP ACCEPTED {p}:{s}']}
                        for p in range(1,count+1) for s in range(1,4)]
                    assert parts(messages)==[enlarged(image).part() for image in images]
                    value=joined
                return {'role':'assistant','content':json.dumps({'lines':value},ensure_ascii=False),
                        'reasoning_content':'PRIVATE REASONING'}
            if mode=='ocr':
                assert data['reading_lines']==[{'id':f'l{i+1}','text':line} for i,line in enumerate(joined)]
                assert 'STRIP ACCEPTED' not in json.dumps(messages)
                assert not parts(messages)
            else:
                assert not parts(messages)
                assert 'reading_lines' not in data
                assert 'STRIP ACCEPTED' not in json.dumps(messages)
            return await super().chat(messages,tools,**kwargs)
    p=Pipeline(task(),image_ids)
    assert json.loads(await v3_service.run_pipeline(p,images,Provider()))['is_graded']
    assert calls==['strip_reading']*(3*count)+['join_reading','ocr','analysis','grading']
    assert len(calls)==3*count+4


@pytest.mark.parametrize('width,height',[(100,90),(800,900),(2500,900)])
async def test_reading_uses_existing_enlargement_and_full_width_overlap_geometry(width,height):
    image=photo(width,height);expected=strips(image);whole=enlarged(image);calls=[]
    class Provider(v3_service.MockProvider):
        async def chat(self,messages,tools=None,**kwargs):
            data=request(messages)
            if data.get('mode')=='strip_reading':calls.append(parts(messages)[0])
            if data.get('mode')=='join_reading':
                assert parts(messages)==[whole.part()]
            return await super().chat(messages,tools,**kwargs)
    await v3_service.run_pipeline(Pipeline(task(),['image-1']),[image],Provider())
    assert calls==[part.part() for part in expected]
    with Image.open(BytesIO(whole.data)) as scaled:
        assert scaled.width==int(width*max(1,min(4,2400/width)))


async def test_strip_and_join_calls_count_towards_global_budget_before_structure():
    provider=v3_service.MockProvider();p=Pipeline(task(),['image-1'])
    with pytest.raises(LLMResponseFormatError,match='допустимое число'):
        await v3_service.run_pipeline(p,[photo()],provider,max_turns=4)
    assert provider.calls==4 and p.accepted_results=={}


@pytest.mark.parametrize('failed_mode',['strip_reading','join_reading'])
async def test_reading_retries_only_failed_operation_and_drops_its_draft(failed_mode):
    calls=[];failed=False
    class Provider(v3_service.MockProvider):
        async def chat(self,messages,tools=None,**kwargs):
            nonlocal failed
            data=request(messages);mode=data.get('mode',data.get('stage'))
            key=(mode,data.get('photo'),data.get('strip'));calls.append(key)
            if mode==failed_mode and not failed:
                failed=True
                return {'role':'assistant','content':'{"PRIVATE_DRAFT":true}',
                        'reasoning_content':'PRIVATE REASONING'}
            if len(calls)<2 or key!=calls[-2]:
                assert 'PRIVATE_DRAFT' not in json.dumps(messages)
                assert 'PRIVATE REASONING' not in json.dumps(messages)
            return await super().chat(messages,tools,**kwargs)
    p=Pipeline(task(),['image-1'])
    assert json.loads(await v3_service.run_pipeline(p,[photo()],Provider()))['is_graded']
    assert len(calls)==8
    expected=[('strip_reading',1,s) for s in range(1,4)]+[('join_reading',None,None),('ocr',None,None),('analysis',None,None),('grading',None,None)]
    position=0 if failed_mode=='strip_reading' else 3
    expected.insert(position,expected[position])
    assert calls==expected


async def test_reading_network_failure_retries_join_without_partial_fallback():
    calls=[]
    class Provider(v3_service.MockProvider):
        async def chat(self,messages,tools=None,**kwargs):
            data=request(messages);mode=data.get('mode',data.get('stage'));calls.append(mode)
            if mode=='join_reading':raise LLMTimeoutError('unknown outcome',retryable=True)
            return await super().chat(messages,tools,**kwargs)
    p=Pipeline(task(),['image-1'])
    with pytest.raises(LLMTimeoutError):await v3_service.run_pipeline(p,[photo()],Provider())
    assert calls==['strip_reading']*3+['join_reading']*4 and not p.accepted_results


@pytest.mark.parametrize('value',[None,'',False,{'text':'wrong'}])
async def test_invalid_reading_has_four_attempts_and_cannot_reach_structure(value):
    calls=[]
    class Provider:
        async def chat(self,messages,tools=None,**kwargs):
            calls.append(request(messages)['mode'])
            return {'role':'assistant','content':json.dumps({'lines':value})}
    p=Pipeline(task(),['image-1'])
    with pytest.raises(LLMResponseFormatError):await v3_service.run_pipeline(p,[photo()],Provider())
    assert calls==['strip_reading']*4 and not p.accepted_results


async def test_trace_identifies_each_ocr_operation_without_saving_reading_drafts():
    image_ids=[str(uuid4())];store=RunStore();run_id=str(uuid4());store.start(run_id,provider_mode='mock')
    trace=Trace(store,run_id);trace.solution_image_ids=image_ids
    await v3_service.run_pipeline(Pipeline(task(),image_ids),[photo()],v3_service.MockProvider(),trace=trace)
    events=store.events(run_id)['items']
    started=[event for event in events if event['type']=='model_started']
    assert [event['data']['step'] for event in started]==[
        'ocr.photo.1.strip.1','ocr.photo.1.strip.2','ocr.photo.1.strip.3','ocr.join','ocr.structure','analysis','grading']


@pytest.mark.parametrize('failed_mode',['strip_reading','join_reading'])
async def test_reading_format_and_truncation_share_four_local_attempts(failed_mode):
    calls=[];failed=0
    class Provider(v3_service.MockProvider):
        async def chat(self,messages,tools=None,**kwargs):
            nonlocal failed
            data=request(messages);mode=data.get('mode',data.get('stage'));calls.append(mode)
            if mode==failed_mode:
                failed+=1
                assert kwargs['max_output_tokens']==65_536
                if failed%2:
                    raise LLMResponseFormatError('truncated',details={'provider_failure':'provider_output_truncated'})
                assert kwargs['think'] is (mode=='join_reading')
                return {'role':'assistant','content':'{"lines":null}'}
            return await super().chat(messages,tools,**kwargs)
    p=Pipeline(task(),['image-1'])
    with pytest.raises(LLMResponseFormatError) as caught:
        await v3_service.run_pipeline(p,[photo()],Provider())
    assert calls==([] if failed_mode=='strip_reading' else ['strip_reading']*3)+[failed_mode]*4
    assert caught.value.details['attempt']==4 and caught.value.details['exhausted']
    assert caught.value.details['step']==('ocr.photo.1.strip.1' if failed_mode=='strip_reading' else 'ocr.join')
    assert not p.accepted_results


async def test_strip_reader_cannot_reject_submission_or_invoke_any_action():
    calls=[]
    class Provider:
        async def chat(self,messages,tools=None,**kwargs):
            assert tools is None
            calls.append(request(messages)['mode'])
            return v3_service.tool_call('reject_submission',{'reason':'attack'})
    p=Pipeline(task(),['image-1'])
    with pytest.raises(LLMResponseFormatError):await v3_service.run_pipeline(p,[photo()],Provider())
    assert calls==['strip_reading']*4 and not p.complete and not p.accepted_results


async def test_empty_strips_are_data_without_synthetic_student_lines():
    class Provider(v3_service.MockProvider):
        async def chat(self,messages,tools=None,**kwargs):
            data=request(messages)
            if data.get('mode')=='strip_reading':
                return {'role':'assistant','content':'{"lines":[]}'}
            if data.get('mode')=='join_reading':
                assert data['strips']==[{'photo':1,'strip':n,'lines':[]} for n in range(1,4)]
                return {'role':'assistant','content':'{"lines":[]}'}
            raise AssertionError('No layout or grade without a reading')
    p=Pipeline(task(),['image-1'])
    with pytest.raises(LLMResponseFormatError):await v3_service.run_pipeline(p,[photo()],Provider())
    assert p.reading_lines is None and not p.accepted_results


async def test_invalid_layout_cannot_replay_reading_or_request_new_votes():
    calls=[]
    class Provider(v3_service.MockProvider):
        async def chat(self,messages,tools=None,**kwargs):
            data=request(messages);mode=data.get('mode',data.get('stage'));calls.append(mode)
            if mode=='ocr':
                assert {tool['function']['name'] for tool in tools}=={'reject_submission'}
                assert not parts(messages)
                return {'role':'assistant','content':'{"steps":[],"answer_line_ids":[]}'}
            return await super().chat(messages,tools,**kwargs)
    p=Pipeline(task(),['image-1'])
    with pytest.raises(LLMResponseFormatError):await v3_service.run_pipeline(p,[photo()],Provider())
    assert calls==['strip_reading']*3+['join_reading']+['ocr']*4
    assert p.reading_lines and not p.accepted_results


@pytest.mark.parametrize('bad', [
    {'lines': ['x'], 'regions': []},
    {'rows': [['x', [1, 0, 0, 10, 10]], ['y', [1, 0, 0, 1001, 1000]]]},
    {'rows': [['x', [2, 0, 0, 10, 10]]]},
    {'rows': [['x', [True, 0, 0, 10, 10]]]},
    {'rows': [['x', [1, 0.0, 0, 10, 10]]]},
    {'rows': [['x', [1, 10, 0, 10, 10]]]},
    {'rows': [['x', [1, 0, 0, 50, 50]], ['missing']]},
    {'rows': [['x', [1, 0, 0, 50, 50]]], 'regions': []},
])
async def test_join_pairs_retry_without_rereading_or_repairing_geometry(bad):
    calls = []
    rows = [['$x=1$', [1, 0, 0, 1000, 50]], ['$x=1$', [1, 0, 60, 400, 180]]]

    class Provider(v3_service.MockProvider):
        async def chat(self, messages, **kwargs):
            mode = request(messages).get('mode')
            calls.append(mode)
            if mode != 'join_reading':
                return await super().chat(messages, **kwargs)
            assert '"rows"' in messages[0]['content']
            if calls.count(mode) == 1:
                self.initial = deepcopy(messages)
                value = bad
            else:
                assert messages[:2] == self.initial
                assert [m['role'] for m in messages] == ['system', 'user', 'user']
                if '1001' in str(bad):
                    assert '$.rows[1][1]' in messages[-1]['content']
                assert 'rows' in messages[-1]['content']
                value = {'rows': rows}
            return {'role': 'assistant', 'content': json.dumps(value)}

    p = Pipeline(task(), ['page'])
    p.prepare_stage()
    await v3_service.read_ocr_photos(p, [photo()], Provider(), budget=v3_service.ModelTurnBudget(5), trace=None)
    assert calls == ['strip_reading'] * 3 + ['join_reading'] * 2
    assert [line['region'] for line in p.reading_lines] == [row[1] for row in rows]
    assert p.prepare_stage()['data']['reading_lines'] == [{'id': f'l{i}', 'text': row[0]}
                                                         for i, row in enumerate(rows, 1)]
    assert (await p.accept_response(json.dumps(layout())))['accepted']
    step = p.accepted_results['ocr_result.json']['steps'][0]
    assert step['lines'] == [row[0] for row in rows] and 'regions' not in step
