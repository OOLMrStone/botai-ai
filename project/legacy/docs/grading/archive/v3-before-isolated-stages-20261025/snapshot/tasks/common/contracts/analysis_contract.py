"""Copy ocr_result.json exactly, adding only analysis to each step.
analysis = {status: ok|error|consequence|minor|uncertain,
            explanation: nonempty Russian text, caused_by: [previous error step ids]}.
No error_id or E-code field. Describe the problem in words, including unfamiliar errors.
A marker [неразборчиво] in lines requires uncertain; no marker means another status.
Uncertainty does not propagate: assess the next readable step independently.
Only consequence has nonempty caused_by, referring directly to earlier error steps.
The server checks JSON identity, including types and array order, without normalization.
"""
from copy import deepcopy
from app.grading.contract_checks import identity_errors

STATUSES=('ok','error','consequence','minor','uncertain')


def validate(value, context):
    original=context['ocr']
    if type(value) is not dict or type(value.get('steps')) is not list:
        return ['$: expected OCR object with analysis additions']
    projection=deepcopy(value);errors=[];previous_errors=set()
    for i,step in enumerate(value['steps']):
        path=f'$.steps[{i}].analysis'
        if type(step) is not dict:
            return [path+': expected step object']
        a=projection['steps'][i].pop('analysis',None)
        if type(a) is not dict or set(a)!={'status','explanation','caused_by'}:
            errors.append(path+': expected only status, explanation, caused_by');continue
        status=a['status'];links=a['caused_by']
        if type(status) is not str or status not in STATUSES:
            errors.append(path+'.status: invalid status')
        if type(a['explanation']) is not str or not a['explanation'].strip() or len(a['explanation'])>16000:
            errors.append(path+'.explanation: expected nonempty bounded text')
        lines=step.get('lines',[])
        uncertain=type(lines) is list and any(type(x) is str and '[неразборчиво]' in x for x in lines)
        if uncertain!=(status=='uncertain'):
            errors.append(path+'.status: uncertain must exactly match a marker in lines')
        if type(links) is not list or any(type(x) is not str for x in links):
            errors.append(path+'.caused_by: expected step IDs')
        elif status=='consequence':
            if not links or len(set(links))!=len(links) or not set(links)<=previous_errors:
                errors.append(path+'.caused_by: use unique earlier error step IDs')
        elif links:
            errors.append(path+'.caused_by: only consequence can have causes')
        if status=='error' and type(step.get('id')) is str:previous_errors.add(step['id'])
    errors.extend(identity_errors(projection,original))
    return errors
