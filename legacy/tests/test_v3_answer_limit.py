"""Reject oversized OCR answers before immutable downstream stages begin."""
import json

import pytest

from app.grading.pipeline import Pipeline


@pytest.mark.parametrize('number', range(14, 21))
@pytest.mark.parametrize('character', ['x', '𝑥'])
async def test_answer_limit_matches_cabinet_and_can_be_corrected_in_ocr(number, character):
    task = dict(id='task', task_number=number,
                max_score={14: 2, 15: 3, 16: 2, 17: 2, 18: 3, 19: 4, 20: 4}[number],
                statement='Условие', reference_answer='Ответ', reference_solution=None)
    pipeline = Pipeline(task, ['image-1'])
    for path in pipeline.read_order[:4]:
        await pipeline.execute('read_file', {'path': path})
    candidate = {'steps': [{'id': 's1', 'type': 'answer', 'title': 'Ответ',
                           'lines': ['$x=7$'], 'figure': None}], 'answer': character * 16001}

    async def write():
        return await pipeline.execute('write_file', {
            'path': 'ocr_result.json', 'content': json.dumps(candidate, ensure_ascii=False)})

    rejected = await write()
    assert not rejected['accepted']
    assert any('$.answer' in error for error in rejected['errors'])
    assert pipeline.stage == 0 and not pipeline.accepted_results
    candidate['answer'] = character * 16000
    assert (await write())['accepted']
    assert pipeline.accepted_results['ocr_result.json'] == candidate
