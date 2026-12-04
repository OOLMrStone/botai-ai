"""Synthetic, non-private pipeline inputs."""
def task(number=14):
    return dict(id='task', task_number=number, max_score={14:2,15:3,16:2,17:2,18:3,19:4,20:4}[number],
                statement='SECRET STATEMENT', reference_answer='SECRET ANSWER', reference_solution=None)


def ocr(lines=None):
    return {'steps': [dict(id=f's{i+1}', type='other', title='Запись', lines=[line], figure=None)
                      for i, line in enumerate(lines or ['$x=7$', '$7^2=49$'])], 'answer': None}


def layout_for(value):
    """Corresponding layout for synthetic assembled OCR, without copying its text."""
    index=0;steps=[];answer=[]
    for step in value['steps']:
        ids=[f'l{i+1}' for i in range(index,index+len(step['lines']))]
        for lid,line in zip(ids,step['lines']):
            if value.get('answer')==line:answer.append(lid)
        steps.append({key:step[key] for key in ('id','type','title')} | {'line_ids':ids})
        index+=len(ids)
    return {'steps':steps,'answer_line_ids':answer}


async def freeze(p,lines=None,votes=None):
    p.prepare_stage()
    return await p.accept_reading({'lines':lines if lines is not None else [
        'Демонстрация mock: изображения не распознавались.']},votes or {})


async def run_frozen_pipeline(p,provider,**kwargs):
    """Exercise layout and downstream retries from an explicitly accepted reading."""
    from pipeline.runner import run_pipeline
    if p.stage==0 and p.reading_lines is None:
        assert (await freeze(p))['accepted']
    return await run_pipeline(p,[],provider,**kwargs)


