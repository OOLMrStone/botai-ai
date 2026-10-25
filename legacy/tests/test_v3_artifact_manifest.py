"""Only crops referenced by accepted OCR belong to the immutable final manifest."""
from copy import deepcopy
import json

import pytest

from app.grading.pipeline import CONTRACTS, Pipeline


IMAGE_ID = '22222222-2222-4222-8222-222222222222'


def task(number=14):
    return dict(id='11111111-1111-4111-8111-111111111111', task_number=number,
                max_score=2 if number == 14 else 3, statement='Условие',
                reference_answer='7', reference_solution=None)


def crop(n):
    return dict(id=f'33333333-3333-4333-8333-{n:012d}', kind='diagram',
                source_image_id=IMAGE_ID, bbox=dict(x=0.1, y=0.1, width=0.5, height=0.5),
                media_type='image/jpeg', byte_size=100, width=32, height=32, sha256='a' * 64)


def ocr(artifact=None):
    figure = None if artifact is None else dict(kind='image', artifact_id=artifact['id'], alt='Чертёж')
    return dict(steps=[dict(id='s1', type='other', title='Запись', lines=['$x=7$'], figure=figure)], answer='7')


async def open_write(pipeline, output):
    request_data = None
    for path in pipeline.read_order:
        if output in pipeline.allowed_write_paths:
            break
        result = await pipeline.execute('read_file', {'path': path})
        if path == CONTRACTS[2]:
            request_data = result['request_data']
    assert output in pipeline.allowed_write_paths
    return request_data


async def write(pipeline, path, value):
    return await pipeline.execute('write_file', dict(path=path, content=json.dumps(value, ensure_ascii=False)))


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
async def test_crop_then_omit_keeps_private_pool_but_final_manifest_is_empty(number):
    pipeline = Pipeline(task(number), [IMAGE_ID], figures_enabled=True)
    await open_write(pipeline, 'ocr_result.json')
    created = crop(1)
    pipeline.add_artifact(created)
    original = ocr()
    assert (await write(pipeline, 'ocr_result.json', original))['accepted']
    assert pipeline._artifacts == [created]
    assert pipeline._context()['artifacts'] == []
    result = await grading_input(pipeline, original)
    assert result['artifacts'] == []
    assert (await write(pipeline, 'result.json', result))['accepted']
    assert json.loads(pipeline.finalize())['artifacts'] == []
    assert pipeline._artifacts == [created]


async def test_recrop_selects_only_used_server_metadata_once():
    pipeline = Pipeline(task(), [IMAGE_ID], figures_enabled=True)
    await open_write(pipeline, 'ocr_result.json')
    first, replacement = crop(1), crop(2)
    pipeline.add_artifact(first)
    pipeline.add_artifact(replacement)
    original = ocr(replacement)
    original['steps'].append({**deepcopy(original['steps'][0]), 'id': 's2'})
    assert (await write(pipeline, 'ocr_result.json', original))['accepted']
    result = await grading_input(pipeline, original)
    assert result['artifacts'] == [replacement]
    assert pipeline._artifacts == [first, replacement]
    assert (await write(pipeline, 'result.json', result))['accepted']


async def test_unknown_crop_still_rejects_ocr_without_opening_analysis():
    pipeline = Pipeline(task(), [IMAGE_ID], figures_enabled=True)
    await open_write(pipeline, 'ocr_result.json')
    created = crop(1)
    pipeline.add_artifact(created)
    rejected = await write(pipeline, 'ocr_result.json', ocr(crop(2)))
    assert rejected['accepted'] is False
    assert any('unknown server crop' in error for error in rejected['errors'])
    assert pipeline.stage == 0
    assert pipeline.accepted_results == {}
    assert pipeline._context()['artifacts'] == [created]
    assert (await write(pipeline, 'ocr_result.json', ocr(created)))['accepted']


async def test_selection_preserves_accepted_ocr_bytes_and_fields():
    pipeline = Pipeline(task(), [IMAGE_ID], figures_enabled=True)
    await open_write(pipeline, 'ocr_result.json')
    first, selected = crop(1), crop(2)
    pipeline.add_artifact(first)
    pipeline.add_artifact(selected)
    original = ocr(selected)
    raw = ' \n' + json.dumps(original, ensure_ascii=False, indent=2) + '\t\n'
    assert (await pipeline.execute('write_file', dict(path='ocr_result.json', content=raw)))['accepted']
    assert pipeline.accepted_results['ocr_result.json'] == original
    result = await grading_input(pipeline, original)
    read = await pipeline.execute('read_file', {'path': 'ocr_result.json'})
    assert read['content'] == raw
    for actual, expected in zip(result['solution']['steps'], original['steps']):
        assert {key: value for key, value in actual.items() if key != 'analysis'} == expected
    assert result['solution']['answer'] == original['answer']
    assert result['artifacts'] == [selected]
    result['artifacts'][0]['bbox']['x'] = 0.2
    assert pipeline._context()['artifacts'] == [selected]


async def test_final_cannot_add_unused_crops_or_drop_selected_crop():
    pipeline = Pipeline(task(), [IMAGE_ID], figures_enabled=True)
    await open_write(pipeline, 'ocr_result.json')
    unused, selected = crop(1), crop(2)
    pipeline.add_artifact(unused)
    pipeline.add_artifact(selected)
    original = ocr(selected)
    assert (await write(pipeline, 'ocr_result.json', original))['accepted']
    result = await grading_input(pipeline, original)
    assert result['artifacts'] == [selected]
    for manifest in ([unused, selected], []):
        invalid = {**result, 'artifacts': manifest}
        rejected = await write(pipeline, 'result.json', invalid)
        assert rejected['accepted'] is False
        assert any('$.artifacts' in error for error in rejected['errors'])
        assert not pipeline.complete
    assert (await write(pipeline, 'result.json', result))['accepted']
