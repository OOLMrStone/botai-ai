"""OCR strips, joins and structure have isolated contexts and one bounded call budget."""
from copy import deepcopy
from io import BytesIO
import json
from uuid import uuid4

from PIL import Image
import pytest

from app.core.errors import LLMResponseFormatError, LLMTimeoutError
from app.grading import v3_service
from app.grading.images import SafeImage
from app.grading.observability import RunStore, Trace
from app.grading.pipeline import Pipeline
from app.grading.reader import enlarged, strips
from tests.test_contract_pipeline import task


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
    calls=[];joined='ACCEPTED JOIN\nповтор\nповтор'
    class Provider(v3_service.MockProvider):
        async def chat(self,messages,tools=None,**kwargs):
            data=request(messages);mode=data.get('mode',data.get('stage'))
            calls.append(mode)
            assert len(messages)==2 and messages[0]['role']=='system'
            assert 'PRIVATE REASONING' not in json.dumps(messages)
            if mode in ('strip_reading','join_reading'):
                assert tools is None and kwargs['max_output_tokens']==8000
                system=messages[0]['content']
                assert '# tasks/common/prompts/ocr.md\n' in system
                assert '# tasks/{task_number}/prompts/ocr_specialties.md\n' in system
                assert '# tasks/common/prompts/reading.md\n' in system
                assert '# tasks/common/prompts/main.md\n' not in system
                assert '# tasks/{task_number}/contracts/ocr_contract.py\n' not in system
                assert 'SECRET ANSWER' not in json.dumps(messages) and 'SECRET STATEMENT' not in json.dumps(messages)
                if mode=='strip_reading':
                    assert data['strip_count']==3
                    assert parts(messages)==[strips(images[data['photo']-1])[data['strip']-1].part()]
                    assert 'STRIP ACCEPTED' not in json.dumps(messages)
                    value=f"STRIP ACCEPTED {data['photo']}:{data['strip']}"
                else:
                    assert data['strips']==[{'photo':p,'strip':s,'reading':f'STRIP ACCEPTED {p}:{s}'}
                        for p in range(1,count+1) for s in range(1,4)]
                    assert parts(messages)==[enlarged(image).part() for image in images]
                    value=joined
                return {'role':'assistant','content':json.dumps({'reading':value},ensure_ascii=False),
                        'reasoning_content':'PRIVATE REASONING'}
            if mode=='ocr':
                assert data['reading']==joined
                assert 'STRIP ACCEPTED' not in json.dumps(messages)
                assert parts(messages)==[enlarged(image).part() for image in images]
            else:
                assert not parts(messages)
                assert joined not in json.dumps(messages,ensure_ascii=False)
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
            if data.get('mode')=='join_reading' or data.get('stage')=='ocr':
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


async def test_reading_network_failure_is_not_replayed_or_replaced_by_partial_strips():
    calls=[]
    class Provider(v3_service.MockProvider):
        async def chat(self,messages,tools=None,**kwargs):
            data=request(messages);mode=data.get('mode',data.get('stage'));calls.append(mode)
            if mode=='join_reading':raise LLMTimeoutError('unknown outcome',retryable=True)
            return await super().chat(messages,tools,**kwargs)
    p=Pipeline(task(),['image-1'])
    with pytest.raises(LLMTimeoutError):await v3_service.run_pipeline(p,[photo()],Provider())
    assert calls==['strip_reading']*3+['join_reading'] and not p.accepted_results


@pytest.mark.parametrize('value',[None,'',False,{'text':'wrong'}])
async def test_invalid_reading_has_four_attempts_and_cannot_reach_structure(value):
    calls=[]
    class Provider:
        async def chat(self,messages,tools=None,**kwargs):
            calls.append(request(messages)['mode'])
            return {'role':'assistant','content':json.dumps({'reading':value})}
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
                if failed%2:
                    raise LLMResponseFormatError('truncated',details={'provider_failure':'provider_output_truncated'})
                assert kwargs['think'] is False
                return {'role':'assistant','content':'{"reading":null}'}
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


async def test_crop_uses_original_pixels_after_enlarged_ocr_reading(monkeypatch):
    image=photo();image_ids=[str(uuid4())];store=RunStore();run_id=str(uuid4());store.start(run_id,provider_mode='mock')
    trace=Trace(store,run_id);trace.solution_image_ids=image_ids
    crop=v3_service.crop_diagram;seen=[]
    def original_crop(source,*args,**kwargs):
        seen.append(source)
        assert source.data==image.data
        return crop(source,*args,**kwargs)
    monkeypatch.setattr(v3_service,'crop_diagram',original_crop)
    class Provider(v3_service.MockProvider):
        cropped=False
        async def chat(self,messages,tools=None,**kwargs):
            if request(messages).get('stage')=='ocr' and not self.cropped:
                self.cropped=True
                return v3_service.tool_call('crop_figure',{'image_id':image_ids[0],
                    'bbox':{'x':0,'y':0,'width':.5,'height':.5}})
            return await super().chat(messages,tools,**kwargs)
    p=Pipeline(task(),image_ids,figures_enabled=True)
    assert json.loads(await v3_service.run_pipeline(p,[image],Provider(),trace=trace))['is_graded']
    assert seen==[image]
    assert p._artifacts[0]['width']==32 and p._artifacts[0]['height']==48
