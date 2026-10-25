from pipeline.tests.fixtures import run_frozen_pipeline, freeze, layout_for
"""Behavioral boundaries for the standalone active pipeline (no network)."""
import asyncio
import ast
from copy import deepcopy
import json
from pathlib import Path

import pytest

from pipeline.runner import MockProvider, run_pipeline, tools_for, independent_reading
from pipeline.state import Pipeline
from pipeline.common.helpers.system.errors import LLMError, LLMConfigError, LLMTimeoutError
from pipeline.common.helpers.validation.json import parse_json
from pipeline.common.helpers.validation.identity import identity_errors


def task():
    return {'id':'00000000-0000-0000-0000-000000000001','task_number':14,
            'max_score':2,'statement':'x=1','reference_answer':'1','reference_solution':None}


def test_no_active_import_of_archive_http_or_old_application():
    for path in Path('pipeline').rglob('*.py'):
        if 'tests' in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            names = ([node.module or ''] if isinstance(node, ast.ImportFrom) else
                     [a.name for a in node.names] if isinstance(node, ast.Import) else [])
            assert not any(name.split('.')[0] in {'app','api','legacy','testing','Testing'}
                           for name in names), str(path)


def test_duplicate_keys_and_boolean_number_identity_are_not_accepted():
    with pytest.raises(ValueError, match='duplicate'):
        parse_json('{"score":1,"score":2}')
    assert identity_errors({'n':True}, {'n':1})


def test_crop_capability_never_offered_even_for_old_enabled_setting():
    p = Pipeline(task(), [], figures_enabled=True)
    p.prepare_stage()
    assert 'crop_figure' not in {tool['function']['name'] for tool in tools_for(p)}
    assert p._context()['figures_enabled'] is False


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['ocr','analysis','grading'])
async def test_network_failure_retries_only_current_stage(stage):
    class Provider(MockProvider):
        def __init__(self):
            super().__init__(); self.seen=[]; self.failed=False
        async def chat(self, messages, tools=None, **kwargs):
            content=messages[1]['content']
            data=json.loads(content[0]['text'] if isinstance(content,list) else content)
            phase=data['stage']; self.seen.append(phase)
            if phase==stage and not self.failed:
                self.failed=True
                raise LLMTimeoutError('temporary timeout')
            return await super().chat(messages,tools,**kwargs)
    provider=Provider(); p=Pipeline(task(), [])
    value=json.loads(await run_frozen_pipeline(p, provider))
    assert value['is_graded'] is True
    assert provider.seen.count(stage)==2
    assert all(provider.seen.count(other)==1 for other in {'ocr','analysis','grading'}-{stage})
    assert value['solution']==p.accepted_results['analysis_result.json']
    projected=deepcopy(value['solution'])
    for step in projected['steps']: step.pop('analysis')
    assert projected==p.accepted_results['ocr_result.json']


@pytest.mark.asyncio
async def test_network_attempts_are_bounded_and_config_failure_not_retried():
    class Failing:
        def __init__(self, error): self.error=error; self.calls=0
        async def chat(self,*args,**kwargs): self.calls+=1; raise self.error
    for error, expected in [(LLMError('network'),4),(LLMConfigError('bad key'),1)]:
        provider=Failing(error)
        with pytest.raises(type(error)):
            await run_frozen_pipeline(Pipeline(task(),[]), provider)
        assert provider.calls==expected


@pytest.mark.asyncio
async def test_cancellation_escapes_without_another_model_call():
    class Cancelled:
        calls=0
        async def chat(self,*args,**kwargs):
            self.calls+=1; raise asyncio.CancelledError
    provider=Cancelled()
    with pytest.raises(asyncio.CancelledError):
        await run_frozen_pipeline(Pipeline(task(),[]),provider)
    assert provider.calls==1


@pytest.mark.asyncio
async def test_independent_reader_network_failure_does_not_become_a_vote():
    class Reader:
        calls=0
        async def chat(self,*args,**kwargs):
            self.calls+=1
            if self.calls==1: raise LLMTimeoutError('temporary')
            return {'role':'assistant','content':'{"reading":"7"}'}
    provider=Reader()
    assert await independent_reading(provider,Pipeline(task(),[]),[], 'x=⟪ФРАГМЕНТ⟫')=='7'
    assert provider.calls==2


@pytest.mark.asyncio
async def test_transport_and_invalid_json_share_one_attempt_budget():
    class Provider:
        calls=0
        async def chat(self,*args,**kwargs):
            self.calls+=1
            if self.calls % 2:
                raise LLMTimeoutError('temporary')
            return {'role':'assistant','content':'{"unexpected":"field"}'}
    provider=Provider(); p=Pipeline(task(),[])
    with pytest.raises(LLMError):
        await run_frozen_pipeline(p,provider)
    assert provider.calls==4 and p.accepted_results=={}


def test_image_geometry_keeps_three_full_width_overlapping_bands():
    from io import BytesIO
    from PIL import Image
    from pipeline.common.helpers.images.safe import SafeImage
    from pipeline.common.helpers.images.transforms import strips
    data=BytesIO(); Image.new('RGB',(100,90),'white').save(data,'JPEG')
    bands=strips(SafeImage(data.getvalue()))
    assert [Image.open(BytesIO(band.data)).size for band in bands]==[(400,136),(400,152),(400,136)]


@pytest.mark.asyncio
async def test_independent_reader_calls_also_count_towards_run_budget():
    from pipeline.runner import ModelTurnBudget, resolve_reading
    from pipeline.common.helpers.system.errors import LLMResponseFormatError
    class Reader:
        calls=0
        async def chat(self,*args,**kwargs):
            self.calls+=1
            return {'role':'assistant','content':'{"reading":null}'}
    p=Pipeline(task(),[]);p.prepare_stage();provider=Reader()
    with pytest.raises(LLMResponseFormatError,match='допустимое число'):
        await resolve_reading(provider,p,[], {'lines':['x=[неразборчиво]']},budget=ModelTurnBudget(2))
    assert provider.calls==2 and p.reading_lines is None
