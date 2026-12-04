"""Disabled diagrams cannot enter accepted OCR or the immutable final manifest."""
from copy import deepcopy
import json

import pytest

from pipeline.state import CONTRACTS, Pipeline, AccessDenied
from pipeline.runner import tools_for
from pipeline.tests.test_contract_pipeline import write as write_result
from pipeline.tests.fixtures import layout_for


IMAGE_ID = '22222222-2222-4222-8222-222222222222'


def task(number=14):
    return dict(id='11111111-1111-4111-8111-111111111111', task_number=number,
                max_score=2 if number == 14 else 3, statement='Условие',
                reference_answer='$x=7$', reference_solution=None)


def crop(n):
    return dict(id=f'33333333-3333-4333-8333-{n:012d}', kind='diagram',
                source_image_id=IMAGE_ID, bbox=dict(x=0.1, y=0.1, width=0.5, height=0.5),
                media_type='image/jpeg', byte_size=100, width=32, height=32, sha256='a' * 64)


def ocr(artifact=None):
    figure = None if artifact is None else dict(kind='image', artifact_id=artifact['id'], alt='Чертёж')
    return dict(steps=[dict(id='s1', type='other', title='Запись', lines=['$x=7$'], figure=figure)], answer='$x=7$')


async def open_write(pipeline, output):
    packet = pipeline.prepare_stage()
    assert output in pipeline.allowed_write_paths
    return packet['data'].get('request_data')


async def write(pipeline, path, value):
    # Exercise final validation of full server-assembled objects.
    assert path in pipeline.allowed_write_paths
    return await write_result(pipeline,path,value)


async def grading_input(pipeline, original):
    await open_write(pipeline, 'analysis_result.json')
    analysis = deepcopy(original)
    for step in analysis['steps']:
        step['analysis'] = dict(status='ok', explanation='Верно', caused_by=[])
    assert (await write(pipeline, 'analysis_result.json', analysis))['accepted']
    request = await open_write(pipeline, 'result.json')
    return dict(**request, is_graded=True, rejection_reason='', solution=analysis,
                grading=dict(score=2, criterion='Критерий', explanation='Обоснование'))


@pytest.mark.parametrize('number', [14, 15, 18])
@pytest.mark.parametrize('requested_figures', [False, True])
async def test_disabled_figures_cannot_be_enabled_by_old_setting(number, requested_figures):
    pipeline = Pipeline(task(number), [IMAGE_ID], figures_enabled=requested_figures)
    await open_write(pipeline, 'ocr_result.json')
    assert pipeline._context()['figures_enabled'] is False
    assert 'crop_figure' not in {tool['function']['name'] for tool in tools_for(pipeline)}
    with pytest.raises(AccessDenied):
        pipeline.add_artifact(crop(1))
    assert pipeline._artifacts == [] and pipeline._context()['artifacts'] == []
    rejected = await write(pipeline, 'ocr_result.json', ocr(crop(1)))
    assert rejected['accepted'] is False
    assert any('figures_disabled' in error for error in pipeline._repository.validate(CONTRACTS[0],ocr(crop(1)),pipeline._context()))
    assert pipeline.stage == 0 and pipeline.accepted_results == {}
    original = ocr()
    assert (await write(pipeline, 'ocr_result.json', original))['accepted']
    result = await grading_input(pipeline, original)
    assert result['artifacts'] == []
    assert (await write(pipeline, 'result.json', result))['accepted']
    assert json.loads(pipeline.finalize())['artifacts'] == []


async def test_empty_manifest_preserves_accepted_ocr_bytes_and_fields():
    pipeline = Pipeline(task(), [IMAGE_ID])
    await open_write(pipeline, 'ocr_result.json')
    original = ocr()
    raw = ' \n' + json.dumps(original, ensure_ascii=False, indent=2) + '\t\n'
    assert (await pipeline.accept_reading({'lines':['$x=7$']},{}))['accepted']
    assert (await pipeline._accept_result(raw,layout=layout_for(original)))['accepted']
    assert pipeline.accepted_results['ocr_result.json'] == original
    result = await grading_input(pipeline, original)
    assert pipeline._raw['ocr_result.json'] == raw
    for actual, expected in zip(result['solution']['steps'], original['steps']):
        assert {key: value for key, value in actual.items() if key != 'analysis'} == expected
    assert result['solution']['answer'] == original['answer']
    assert result['artifacts'] == []
    result['artifacts'].append(crop(1))
    assert pipeline._context()['artifacts'] == []


async def test_final_cannot_add_unissued_artifacts():
    pipeline = Pipeline(task(), [IMAGE_ID])
    await open_write(pipeline, 'ocr_result.json')
    original = ocr()
    assert (await write(pipeline, 'ocr_result.json', original))['accepted']
    result = await grading_input(pipeline, original)
    invalid = {**result, 'artifacts': [crop(1)]}
    rejected = await write(pipeline, 'result.json', invalid)
    assert rejected['accepted'] is False
    assert any('$.artifacts' in error for error in rejected['errors'])
    assert not pipeline.complete
    assert (await write(pipeline, 'result.json', result))['accepted']
