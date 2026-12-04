"""Server packets, ID bijection and immutable assembly across isolated stages."""
from copy import deepcopy
import json

import pytest

from pipeline.files import AccessDenied
from pipeline.state import Pipeline
from pipeline.tests.fixtures import task, ocr, layout_for
from pipeline.files import LAYOUT_PATH, READING_CONTRACT, OCR_CONTRACT


def statuses(value):
    return {'statuses': [dict(id=s['id'], status='ok', explanation='Верно', caused_by=[])
                         for s in value['steps']]}


async def accept_ocr(p, value=None):
    value = ocr() if value is None else value
    p.prepare_stage()
    assert (await p.accept_reading({'lines':[line for step in value['steps'] for line in step['lines']]},{}))['accepted']
    assert (await p.accept_response(json.dumps(layout_for(value))))['accepted']
    return value


@pytest.mark.parametrize('number', range(14, 21))
async def test_stage_packets_are_complete_isolated_and_task_bound(number):
    p = Pipeline(task(number), ['image-1'])
    first = p.prepare_stage()
    assert first['stage'] == 'ocr'
    assert [f['path'] for f in first['instructions']] == [p.read_order[0],LAYOUT_PATH,OCR_CONTRACT,p.read_order[3],READING_CONTRACT]
    assert first['data']['files'] == []
    assert 'SECRET ANSWER' not in json.dumps(first)
    assert 'SECRET STATEMENT' not in json.dumps(first)
    assert 'request_data' not in first['data']
    assert all(f['content'] for f in first['instructions'])
    original = await accept_ocr(p)
    second = p.prepare_stage()
    assert second['stage'] == 'analysis'
    assert {f['path'] for f in second['data']['files']} == {'statement.md', 'solution.md', 'ocr_result.json'}
    assert 'solution_image_ids' not in second['data']
    paths = [f['path'] for f in second['instructions']]
    assert paths[0] == 'pipeline/common/prompts/main.md'
    assert not any('ocr_specialties' in path or path.endswith('/ocr.md') for path in paths)
    assert ('pipeline/{task_number}/prompts/ege_status.md' in paths) == (number in (15, 18))
    assert (await p.accept_response(json.dumps(statuses(original))))['accepted']
    third = p.prepare_stage()
    assert third['stage'] == 'grading'
    assert [f['path'] for f in third['data']['files']] == ['analysis_result.json']
    assert third['data']['request_data']['task'] == task(number)
    assert third['data']['request_data']['solution_image_ids'] == ['image-1']
    assert not any('analysis_specialties' in f['path'] for f in third['instructions'])


async def test_response_without_server_packet_cannot_open_next_stage():
    p = Pipeline(task(), ['image-1'])
    with pytest.raises(AccessDenied):
        await p.accept_response(json.dumps(ocr()))
    assert p.stage == 0 and p.accepted_results == {}


def test_packet_loading_is_atomic_on_file_failure(monkeypatch):
    p = Pipeline(task(), ['image-1'])
    read = p._repository.read
    def broken(path):
        if path.endswith('ocr_specialties.md'):
            raise AccessDenied('Required file unavailable')
        return read(path)
    monkeypatch.setattr(p._repository, 'read', broken)
    with pytest.raises(AccessDenied):
        p.prepare_stage()
    assert p._cursor == 0 and not p.allowed_write_paths


@pytest.mark.parametrize('change', ['missing', 'duplicate', 'unknown', 'extra_root', 'extra_step', 'wrong_type', 'full_ocr'])
async def test_analysis_bijection_rejects_invalid_response_without_mutation(change):
    p = Pipeline(task(), ['image-1'])
    original = await accept_ocr(p)
    p.prepare_stage()
    value = statuses(original)
    if change == 'missing': value['statuses'].pop()
    elif change == 'duplicate': value['statuses'][-1]['id'] = value['statuses'][0]['id']
    elif change == 'unknown': value['statuses'][0]['id'] = 's999'
    elif change == 'extra_root': value['steps'] = original['steps']
    elif change == 'extra_step': value['statuses'][0]['lines'] = ['Changed OCR']
    elif change == 'wrong_type': value['statuses'][0]['id'] = []
    elif change == 'full_ocr': value = original
    reply = await p.accept_response(json.dumps(value))
    assert not reply['accepted']
    assert p.stage == 1
    assert p.accepted_results == {'ocr_result.json': original}
    with pytest.raises(AccessDenied): p.finalize()


async def test_analysis_response_order_does_not_reorder_ocr_and_input_is_not_mutated():
    p = Pipeline(task(), ['image-1'])
    original = await accept_ocr(p)
    p.prepare_stage()
    value = statuses(original)
    value['statuses'][0].update(status='error', explanation='Неверный переход')
    value['statuses'][1].update(status='consequence', caused_by=['s1'])
    value['statuses'].reverse()
    before = deepcopy(value)
    assert (await p.accept_response(json.dumps(value)))['accepted']
    saved = p.accepted_results['analysis_result.json']
    assert [s['id'] for s in saved['steps']] == [s['id'] for s in original['steps']]
    assert saved['steps'][1]['analysis']['caused_by'] == ['s1']
    assert value == before
    projection = deepcopy(saved)
    for step in projection['steps']: step.pop('analysis')
    assert projection == original


@pytest.mark.parametrize('bad', ['unknown_cause', 'missing_explanation', 'uncertain_without_marker'])
async def test_analysis_semantic_contract_still_runs_after_assembly(bad):
    p = Pipeline(task(), ['image-1'])
    original = await accept_ocr(p)
    p.prepare_stage()
    value = statuses(original)
    if bad == 'unknown_cause': value['statuses'][1].update(status='consequence', caused_by=['s999'])
    elif bad == 'missing_explanation': value['statuses'][0]['explanation'] = ''
    else: value['statuses'][0]['status'] = 'uncertain'
    assert not (await p.accept_response(json.dumps(value)))['accepted']
    assert p.stage == 1


async def test_grading_only_adds_validated_fields_to_server_owned_result():
    p = Pipeline(task(), ['image-1'])
    original = await accept_ocr(p)
    p.prepare_stage()
    assert (await p.accept_response(json.dumps(statuses(original))))['accepted']
    accepted_analysis = p.accepted_results['analysis_result.json']
    p.prepare_stage()
    grading = {'score': 1, 'criterion': 'Критерий', 'explanation': 'Обоснование'}
    for candidate in ({'grading': {**grading, 'score': 999}},
                      {'grading': {**grading, 'score': True}},
                      {'grading': grading, 'solution': {'steps': []}},
                      {'grading': grading, 'task': task()}):
        assert not (await p.accept_response(json.dumps(candidate)))['accepted']
        assert p.accepted_results['analysis_result.json'] == accepted_analysis
        assert p.stage == 2
    assert (await p.accept_response(json.dumps({'grading': grading})))['accepted']
    result = json.loads(p.finalize())
    assert result['solution'] == accepted_analysis
    assert result['task'] == task()
    assert result['grading'] == grading
    with pytest.raises(AccessDenied): p.prepare_stage()
    with pytest.raises(AccessDenied): await p.accept_response('{}')
