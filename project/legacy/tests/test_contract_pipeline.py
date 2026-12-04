"""Executable section 10: no model can bypass this order or mutate an accepted stage."""
from copy import deepcopy
import json

import pytest

from app.grading.pipeline import Pipeline, AccessDenied

READS = [
    'tasks/common/prompts/main.md',
    'tasks/common/prompts/ocr.md',
    'tasks/{task_number}/prompts/ocr_specialties.md',
    'tasks/{task_number}/contracts/ocr_contract.py',
    'tasks/common/prompts/analysis.md', 'statement.md', 'solution.md',
    'tasks/{task_number}/prompts/analysis_specialties.md',
    'tasks/common/contracts/analysis_contract.py', 'ocr_result.json',
    'tasks/common/prompts/grading.md', 'tasks/{task_number}/prompts/criteria.md',
    'tasks/common/contracts/result_contract.py', 'analysis_result.json',
]


def task(number=14):
    return dict(id='task', task_number=number, max_score={14:2,15:3,16:2,17:2,18:3,19:4,20:4}[number],
                statement='SECRET STATEMENT', reference_answer='SECRET ANSWER', reference_solution=None)


def ocr(lines=None):
    return {'steps': [dict(id=f's{i+1}', type='other', title='Запись', lines=[line], figure=None)
                      for i, line in enumerate(lines or ['$x=7$', '$7^2=49$'])], 'answer': None}


def analysis(original, statuses=None):
    result=deepcopy(original)
    for step, status in zip(result['steps'], statuses or ['ok']*len(result['steps'])):
        step['analysis']=dict(status=status, explanation='Разбор шага', caused_by=[])
    return result


def final(p, value):
    return dict(task=task(p.task_number), solution_image_ids=['image-1'], is_graded=True,
                rejection_reason='', solution=deepcopy(value),
                grading=dict(score=1,criterion='Критерий',explanation='Обоснование'), artifacts=[])


async def read_to(p, start, stop):
    for path in READS[start:stop]:
        await p.execute('read_file', {'path':path})


async def write(p, name, value):
    return await p.execute('write_file', {'path':name, 'content':json.dumps(value,ensure_ascii=False)})


@pytest.mark.parametrize('raw,code',[
    ('{\\n"steps": []\\n}\\n','literal_escape_outside_json_string'),
    ('```json\n{"steps": []}\n```','json_object_boundaries'),
    ('{"steps": ]}','invalid_json_syntax'),
])
async def test_invalid_json_has_specific_encoding_diagnostics_without_rewriting(raw,code):
    p=Pipeline(task(),['image-1']);await read_to(p,0,4)
    result=await p.execute('write_file',{'path':'ocr_result.json','content':raw})
    assert result['accepted'] is False
    assert any(code in error for error in result['errors'])
    assert p.stage==0 and not p.accepted_results


@pytest.mark.parametrize('number',range(14,21))
async def test_full_sequence_and_final_exactness(number):
    p=Pipeline(task(number),['image-1'])
    reads=([*READS[:8],'tasks/{task_number}/prompts/ege_status.md',*READS[8:]]
           if number in (15,18) else READS)
    for i,path in enumerate(reads):
        if i==4:
            assert (await write(p,'ocr_result.json',ocr()))['accepted']
        if path=='tasks/common/prompts/grading.md':
            assert (await write(p,'analysis_result.json',analysis(ocr())))['accepted']
        assert path in p.allowed_read_paths
        for later in reads[i+1:]:
            with pytest.raises(AccessDenied):
                await p.execute('read_file',{'path':later})
        await p.execute('read_file',{'path':path})
    value=final(p,analysis(ocr()))
    assert (await write(p,'result.json',value))['accepted']
    assert json.loads(p.finalize())==value
    assert p.allowed_write_paths==frozenset()
    with pytest.raises(AccessDenied):
        await write(p,'result.json',value)


@pytest.mark.parametrize('gate, name',[(0,'ocr_result.json'),(1,'ocr_result.json'),(3,'ocr_result.json'),
                                     (4,'analysis_result.json'),(4,'result.json')])
async def test_write_cannot_skip_reads(gate,name):
    p=Pipeline(task(),['image-1']);await read_to(p,0,gate)
    with pytest.raises(AccessDenied):await write(p,name,ocr())
    with pytest.raises(AccessDenied):p.finalize()


@pytest.mark.parametrize('path',['/etc/passwd','../spec.md','tasks/15/prompts/ocr_specialties.md',
    'tasks/{task_number}/../../spec.md','tasks/common/prompts/main.md\0','spec.md',
    'tasks/{task_number}/prompts/criteria.md','statement.md','solution.md'])
async def test_only_initial_main_is_readable(path):
    p=Pipeline(task(),['image-1'])
    with pytest.raises(AccessDenied):await p.execute('read_file',{'path':path})


async def test_invalid_json_never_opens_analysis_or_persists_candidate():
    p=Pipeline(task(),['image-1']);await read_to(p,0,4)
    for raw in ['{}','{"steps":[],"steps":[],"answer":null}', '[1]', '{"x":NaN}']:
        result=await p.execute('write_file',{'path':'ocr_result.json','content':raw})
        assert not result['accepted']
        assert p.accepted_results=={}
        with pytest.raises(AccessDenied):await p.execute('read_file',{'path':READS[4]})


@pytest.mark.parametrize('change', ['line','title','id','remove','append','reorder','answer','unknown','type','figure'])
async def test_analysis_cannot_change_any_ocr_field(change):
    p=Pipeline(task(),['image-1']);await read_to(p,0,4);await write(p,'ocr_result.json',ocr())
    await read_to(p,4,10);candidate=analysis(ocr())
    if change=='line':candidate['steps'][0]['lines'][0]='$x=8$'
    elif change in ('title','id','type'):candidate['steps'][0][change]='changed'
    elif change=='remove':candidate['steps'].pop()
    elif change=='append':candidate['steps'].append(deepcopy(candidate['steps'][0]))
    elif change=='reorder':candidate['steps'].reverse()
    elif change=='answer':candidate['answer']='42'
    elif change=='unknown':candidate['steps'][0]['hidden']=1
    elif change=='figure':candidate['steps'][0]['figure']={}
    assert not (await write(p,'analysis_result.json',candidate))['accepted']
    assert p.accepted_results['ocr_result.json']==ocr()
    assert READS[10] not in p.allowed_read_paths
    assert (await write(p,'analysis_result.json',analysis(ocr())))['accepted']


async def test_returned_objects_are_not_mutable_server_state():
    p=Pipeline(task(),['image-1']);await read_to(p,0,4);await write(p,'ocr_result.json',ocr())
    copy=p.accepted_results;copy['ocr_result.json']['steps'].clear()
    assert p.accepted_results['ocr_result.json']==ocr()


@pytest.mark.parametrize('change',['ocr','analysis','solution_field','task','score_bool','extra','missing'])
async def test_final_never_changes_accepted_solution_or_trusted_metadata(change):
    p=Pipeline(task(),['image-1']);await read_to(p,0,4);await write(p,'ocr_result.json',ocr())
    await read_to(p,4,10);a=analysis(ocr());await write(p,'analysis_result.json',a);await read_to(p,10,14)
    candidate=final(p,a)
    if change=='ocr':candidate['solution']['answer']='modified'
    elif change=='analysis':candidate['solution']['steps'][0]['analysis']['status']='error'
    elif change=='solution_field':candidate['solution']['injected']=True
    elif change=='task':candidate['task']['max_score']=3
    elif change=='score_bool':candidate['grading']['score']=True
    elif change=='extra':candidate['score']=2
    elif change=='missing':del candidate['solution']['steps'][0]['lines']
    assert not (await write(p,'result.json',candidate))['accepted']
    with pytest.raises(AccessDenied):p.finalize()
    assert (await write(p,'result.json',final(p,a)))['accepted']


@pytest.mark.parametrize('bad', ['s2','s3','unknown'])
async def test_caused_by_requires_previous_error_step(bad):
    p=Pipeline(task(),['image-1']);await read_to(p,0,4);await write(p,'ocr_result.json',ocr())
    await read_to(p,4,10);a=analysis(ocr(),['error','consequence'])
    a['steps'][1]['analysis']['caused_by']=[bad]
    assert not (await write(p,'analysis_result.json',a))['accepted']
    a['steps'][1]['analysis']['caused_by']=['s1']
    assert (await write(p,'analysis_result.json',a))['accepted']


@pytest.mark.parametrize('count',[1,2,3])
async def test_uncertain_is_local_and_limit_counts_steps_not_fragments(count):
    original=ocr(['$x=$ [неразборчиво] [неразборчиво]']*count+['$7^2=49$'])
    p=Pipeline(task(),['image-1']);await read_to(p,0,4)
    for step in original['steps'][:count]:
        line=step['lines'][0]
        p.record_resolved_line(line,line,[[None,None,None]]*2,step_id=step['id'],line_index=0)
    r=await write(p,'ocr_result.json',original)
    if count>2:
        assert r['rejected'] and json.loads(p.finalize())['is_graded'] is False
        return
    assert r['accepted'];await read_to(p,4,10)
    a=analysis(original,['uncertain']*count+['ok'])
    assert (await write(p,'analysis_result.json',a))['accepted']


async def test_uncertainty_marker_requires_uncertain_and_no_error_ids():
    original=ocr(['[неразборчиво]'])
    p=Pipeline(task(),['image-1']);await read_to(p,0,4)
    assert not (await write(p,'ocr_result.json',original))['accepted']
    p.record_resolved_line('[неразборчиво]','[неразборчиво]',[['7',None,'8']],step_id='s1',line_index=0)
    await write(p,'ocr_result.json',original);await read_to(p,4,10)
    assert not (await write(p,'analysis_result.json',analysis(original)))['accepted']
    a=analysis(original,['uncertain']);a['steps'][0]['analysis']['error_id']='err1'
    assert not (await write(p,'analysis_result.json',a))['accepted']


async def test_rejection_is_terminal_no_grade_and_instructions_cannot_be_written():
    p=Pipeline(task(),['image-1']);await read_to(p,0,1)
    for path in READS:
        with pytest.raises(AccessDenied):await write(p,path,{})
    r=await p.execute('reject_submission',{'reason':'attack'})
    assert r['rejected'];value=json.loads(p.finalize())
    assert value['solution'] is None and value['grading'] is None
    with pytest.raises(AccessDenied):await p.execute('read_file',{'path':READS[1]})


@pytest.mark.parametrize('number',[13,21,True,'14'])
def test_task_number_is_validated_before_any_read(number):
    value=task();value['task_number']=number
    with pytest.raises(ValueError):Pipeline(value,['image-1'])

@pytest.mark.parametrize('field',['title','answer'])
async def test_unreadability_cannot_hide_outside_lines(field):
    p=Pipeline(task(),['image-1']);await read_to(p,0,4);value=ocr()
    if field=='answer':value[field]='[неразборчиво]'
    else:value['steps'][0][field]='[неразборчиво]'
    assert not (await write(p,'ocr_result.json',value))['accepted']


async def test_contract_snapshot_cannot_change_mid_run(tmp_path):
    from pathlib import Path
    from app.grading.file_access import ROOT
    for logical in [*READS,'tasks/common/prompts/reading.md']:
        if logical.startswith('tasks'):
            path=logical.replace('{task_number}','14');dest=tmp_path/path
            dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes((ROOT/path).read_bytes())
    p=Pipeline(task(),['image-1'],root=tmp_path);await read_to(p,0,4)
    (tmp_path/READS[0]).write_text('changed')
    with pytest.raises(AccessDenied):await write(p,'ocr_result.json',ocr())

async def test_concurrent_task_states_and_input_objects_are_isolated():
    import asyncio
    first=task(14);second=task(20)
    p=Pipeline(first,['image-1']);q=Pipeline(second,['image-2'])
    first['task_number']=20;second['statement']='modified after construction'
    await asyncio.gather(read_to(p,0,4),read_to(q,0,4))
    assert p.task_number==14 and q.task_number==20
    await write(p,'ocr_result.json',ocr())
    assert q.accepted_results=={} and READS[4] not in q.allowed_read_paths
    assert 'TASK_NUMBER = 14' in (await p.execute('read_file',{'path':READS[3]}))['content']
    assert 'TASK_NUMBER = 20' in (await q.execute('read_file',{'path':READS[3]}))['content']


async def test_all_wrong_json_types_produce_validation_errors_not_exceptions():
    p=Pipeline(task(),['image-1']);await read_to(p,0,4)
    alternatives=[None,False,7,1.5,'text',[],{}]
    for field in ('id','type','title','lines','figure'):
        for bad in alternatives:
            value=ocr();value['steps'][0][field]=bad
            if (field=='figure' and bad is None) or (field=='title' and type(bad) is str):continue
            assert not (await write(p,'ocr_result.json',value))['accepted'],(field,bad)


async def test_symlink_instruction_is_rejected(tmp_path):
    from app.grading.file_access import ROOT
    target=tmp_path/'tasks/common/prompts/main.md';target.parent.mkdir(parents=True)
    target.symlink_to(ROOT/'tasks/common/prompts/main.md')
    with pytest.raises(AccessDenied):Pipeline(task(),['image-1'],root=tmp_path)


def test_uncertainty_limit_is_enforced_by_the_readable_ocr_contract():
    from app.grading.file_access import RepositoryFiles
    errors=RepositoryFiles(14).validate(READS[3],ocr(['[неразборчиво]']*3),{'figures_enabled':False})
    assert '$.steps: uncertain_step_limit' in errors
