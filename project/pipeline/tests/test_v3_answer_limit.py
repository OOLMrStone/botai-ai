"""Reject oversized OCR answers before immutable downstream stages begin."""
import json

import pytest

from pipeline.state import Pipeline


@pytest.mark.parametrize('number', range(14, 21))
@pytest.mark.parametrize('character', ['x', '𝑥'])
async def test_answer_limit_matches_cabinet_and_can_be_corrected_in_ocr(number, character):
    task = dict(id='task', task_number=number,
                max_score={14: 2, 15: 3, 16: 2, 17: 2, 18: 3, 19: 4, 20: 4}[number],
                statement='Условие', reference_answer='Ответ', reference_solution=None)
    pipeline = Pipeline(task, ['image-1'])
    pipeline.prepare_stage()
    lines=[character*16000,character]
    assert (await pipeline.accept_reading({'lines':lines},{}))['accepted']
    candidate = {'steps': [{'id': 's1', 'type': 'answer', 'title': 'Ответ',
                           'line_ids': ['l1','l2']}], 'answer_line_ids':['l1','l2']}

    async def write():
        return await pipeline.accept_response(json.dumps(candidate, ensure_ascii=False))

    rejected = await write()
    assert not rejected['accepted']
    assert any('$.answer' in error for error in rejected['errors'])
    assert pipeline.stage == 0 and not pipeline.accepted_results
    candidate['answer_line_ids'] = ['l1']
    assert (await write())['accepted']
    assert pipeline.accepted_results['ocr_result.json'] == {
        'steps':[{'id':'s1','type':'answer','title':'Ответ','lines':lines,'figure':None}],
        'answer':character*16000}
