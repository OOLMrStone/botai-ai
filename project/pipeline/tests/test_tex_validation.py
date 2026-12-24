"""Real pinned KaTeX, synthetic inputs only: parsing, segmentation and process failure."""
import asyncio
from copy import deepcopy
import json
from unittest.mock import AsyncMock

import pytest

from pipeline.common.helpers.validation.tex_validation import tex_errors, TexValidatorUnavailable
from pipeline.retries import classify
from pipeline import runner
from pipeline.state import Pipeline
from pipeline.tests.fixtures import task, ocr, layout_for


def response(stage):
    if stage==0:return layout_for(ocr(['$x=7$']))
    if stage==1:return {'statuses':[{'id':'s1','status':'ok','explanation':'Верно: $x=7$','caused_by':[]}]}
    return {'grading':{'score':1,'criterion':'Критерий $x=7$','explanation':'Обоснование $x=7$'}}


async def ready_stage(stage, *, metadata=None):
    pipeline=Pipeline(metadata or task(),['image-1'])
    pipeline.prepare_stage()
    assert (await pipeline.accept_reading({'lines':['$x=7$']},{}))['accepted']
    for number in range(stage):
        pipeline.prepare_stage()
        assert (await pipeline.accept_response(json.dumps(response(number))))['accepted']
    pipeline.prepare_stage()
    return pipeline


def saved_state(pipeline):
    return deepcopy({key:value for key,value in vars(pipeline).items()
                     if key not in {'_repository'}})


@pytest.mark.parametrize('stage,field,path', [
    (0,'title','$.steps[0].title'),
    (1,'explanation','$.steps[0].analysis.explanation'),
    (2,'criterion','$.grading.criterion'), (2,'explanation','$.grading.explanation'),
])
async def test_current_stage_tex_is_checked_before_any_result_is_committed(stage, field, path):
    pipeline=await ready_stage(stage)
    candidate=response(stage)
    invalid=r'$\notACommand{x}$'
    if field=='title':candidate['steps'][0]['title']=invalid
    elif stage==1:candidate['statuses'][0][field]=invalid
    else:candidate['grading'][field]=invalid
    before=saved_state(pipeline)
    result=await pipeline.accept_response(json.dumps(candidate))
    assert result['accepted'] is False
    assert any(error.startswith(path+': invalid_tex:') for error in result['errors'])
    assert invalid not in str(result)
    assert saved_state(pipeline)==before
    assert (await pipeline.accept_response(json.dumps(response(stage))))['accepted']


@pytest.mark.parametrize('invalid', [r'$\notACommand{x}$', r'$x = \frac{1}{2}',
                                   r'\frac{1}{2', r'Ответ: \(x=7', r'$$x=7',
                                   r'x = \frac{1}{2', r'x^{2', r'Ответ: $x',
                                   r'\cancel{12', r'\underbrace{x', r'\cancell{12}'])
async def test_invalid_tex_cannot_be_frozen_or_selected_as_answer(invalid):
    pipeline=Pipeline(task(),['image-1'])
    pipeline.prepare_stage()
    before=saved_state(pipeline)
    result=await pipeline.accept_reading({'lines':[invalid]}, {})
    assert result['accepted'] is False
    assert any(error.startswith('$.lines[0]: invalid_tex:') for error in result['errors'])
    assert invalid not in str(result)
    assert saved_state(pipeline)==before
    assert (await pipeline.accept_reading({'lines':['$x=7$']}, {}))['accepted']
    candidate=response(0)
    candidate['answer_line_ids']=['l1']
    assert (await pipeline.accept_response(json.dumps(candidate)))['accepted']
    assert pipeline.accepted_results['ocr_result.json']['answer']=='$x=7$'


async def test_tex_validation_checks_only_current_stage_fields_and_never_request_metadata(monkeypatch):
    import pipeline.state as state
    from pipeline.common.helpers.validation.tex_validation import _texts
    metadata=task()
    metadata.update(statement=r'$\notACommand{statement}$',reference_answer=r'$\notACommand{answer}$',
                    reference_solution=r'$\notACommand{solution}$')
    pipeline=Pipeline(metadata,['image-1'])
    checked=[]
    async def inspect_real_validation(value,path='$'):
        checked.append(list(_texts(value,path)))
        return await tex_errors(value,path)
    monkeypatch.setattr(state,'tex_errors',inspect_real_validation,raising=False)
    pipeline.prepare_stage()
    assert (await pipeline.accept_reading({'lines':['$x=7$']}, {}))['accepted']
    for stage in range(3):
        pipeline.prepare_stage()
        assert (await pipeline.accept_response(json.dumps(response(stage))))['accepted']
    assert len(checked)==4
    assert {item['path'] for item in checked[0]}=={'$.lines[0]'}
    assert {item['path'] for item in checked[1]}=={'$.steps[0].title'}
    assert {item['path'] for item in checked[2]}=={'$.steps[0].analysis.status','$.steps[0].analysis.explanation'}
    assert {item['path'] for item in checked[3]}=={'$.grading.criterion','$.grading.explanation'}
    assert json.loads(pipeline.finalize())['task']==metadata


@pytest.mark.parametrize('stage',[0,1,2])
async def test_invalid_tex_retries_only_current_stage_with_stage_reasoning_and_bounded_budget(stage):
    from pipeline.common.helpers.system.errors import LLMResponseFormatError
    pipeline=await ready_stage(stage)
    before=saved_state(pipeline)
    class Provider:
        calls=0
        async def chat(self,messages,tools=None,**kwargs):
            self.calls+=1
            assert kwargs['think'] is (stage!=0)
            value=response(stage)
            if stage==0:value['steps'][0]['title']=r'$\notACommand{x}$'
            elif stage==1:value['statuses'][0]['explanation']=r'$\notACommand{x}$'
            else:value['grading']['explanation']=r'$\notACommand{x}$'
            return {'role':'assistant','content':json.dumps(value)}
    provider=Provider()
    with pytest.raises(LLMResponseFormatError) as caught:
        await runner.run_pipeline(pipeline,[],provider)
    assert provider.calls==4
    assert caught.value.details['attempt']==4 and caught.value.details['exhausted']
    assert saved_state(pipeline)==before


@pytest.mark.parametrize('stage',[0,1,2])
async def test_tex_infrastructure_failure_stops_without_model_retry_or_state_update(monkeypatch,stage):
    pipeline=await ready_stage(stage)
    before=saved_state(pipeline)
    class Provider:
        calls=0
        async def chat(self,*args,**kwargs):
            self.calls+=1
            return {'role':'assistant','content':json.dumps(response(stage))}
    provider=Provider()
    monkeypatch.setattr('pipeline.common.helpers.validation.tex_validation.shutil.which',lambda _:None)
    with pytest.raises(TexValidatorUnavailable):
        await runner.run_pipeline(pipeline,[],provider)
    assert provider.calls==1
    assert saved_state(pipeline)==before


async def test_tex_validation_cancellation_does_not_commit_or_retry(monkeypatch):
    pipeline=await ready_stage(0)
    before=saved_state(pipeline)
    entered=asyncio.Event()
    class Process:
        returncode=None
        wait=AsyncMock()
        async def communicate(self,payload):
            entered.set()
            await asyncio.Future()
        def kill(self):self.returncode=-9
    process=Process()
    monkeypatch.setattr('pipeline.common.helpers.validation.tex_validation.asyncio.create_subprocess_exec',
                        AsyncMock(return_value=process))
    class Provider:
        calls=0
        async def chat(self,*args,**kwargs):
            self.calls+=1
            return {'role':'assistant','content':json.dumps(response(0))}
    provider=Provider()
    operation=asyncio.create_task(runner.run_pipeline(pipeline,[],provider))
    await asyncio.wait_for(entered.wait(),2)
    operation.cancel()
    with pytest.raises(asyncio.CancelledError):await operation
    assert provider.calls==1 and saved_state(pipeline)==before
    assert process.returncode==-9
    process.wait.assert_awaited_once()


@pytest.mark.parametrize('text', [
    r'Обычный текст, цена 100 рублей и экранированный \$ символ',
    r'Ответ: $\frac{1}{2}$ и $$x^{2} + 1$$',
    r'$\frac{13\cancel{x}}{\cancel{x}}$',
    r'$2x^{\cancel{2}} = \cancel{x}1$',
    r'$\cancel{12}3 \ge n \ge \cancel{4}1$',
    r'Ответ: \(\sqrt{x}\), затем \[x \ne 0\]',
    r'\frac{1}{2}', 'x = 1', r'$\text{верно: } x\in\mathbb{R}$',
    r'\cancel{12}', r'\underbrace{x}', r'\operatorname{foo}(x)',
    'Незакрытый доллар $ остаётся текстом как во frontend',
    r'\$\unknowncommand\$',
])
async def test_same_frontend_segmentation_accepts_prose_and_valid_math(text):
    assert await tex_errors(text) == []


@pytest.mark.parametrize('text', [r'$\frac{1}{$', r'$$\notACommand{x}$$',
                                 r'\(x^^2\)', r'\[\left(x\]'])
async def test_real_parser_rejects_malformed_math(text):
    errors = await tex_errors({'summary': text})
    assert errors and all(error.startswith('$.summary: invalid_tex:') for error in errors)
    assert text not in str(errors)


async def test_recursive_fields_and_direct_diagram_label_are_checked():
    errors = await tex_errors({'analysis': {'summary': r'$\oops{}$'},
                              'grading': {'explanation': r'$x^^2$'},
                              'steps': [{'figure': {'kind': 'number_line', 'points': [
                                  {'value': r'\unknownCommand'}]}}]})
    assert {e.split(':')[0] for e in errors} == {
        '$.analysis.summary', '$.grading.explanation', '$.steps[0].figure.points[0].value'}


async def test_missing_node_is_infrastructure_and_not_model_output(monkeypatch):
    monkeypatch.setattr('pipeline.common.helpers.validation.tex_validation.shutil.which', lambda _: None)
    with pytest.raises(TexValidatorUnavailable) as caught:
        await tex_errors('$x$')
    facts = classify(caught.value, 'ocr')
    assert facts['diagnostic_code'] == 704 and facts['failure_category'] == 'configuration'
    assert not facts['retryable']


@pytest.mark.parametrize('failure', ['timeout', 'cancel'])
async def test_child_is_killed_and_reaped_on_timeout_or_cancellation(monkeypatch, failure):
    class Process:
        returncode = None
        communicate = AsyncMock(side_effect=TimeoutError() if failure == 'timeout' else asyncio.CancelledError())
        wait = AsyncMock()
        def kill(self): self.returncode = -9
    process = Process()
    monkeypatch.setattr('pipeline.common.helpers.validation.tex_validation.asyncio.create_subprocess_exec', AsyncMock(return_value=process))
    with pytest.raises(TexValidatorUnavailable if failure == 'timeout' else asyncio.CancelledError):
        await tex_errors('$x$')
    assert process.returncode == -9
    process.wait.assert_awaited_once()
