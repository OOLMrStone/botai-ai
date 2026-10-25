"""Model response: {"statuses": [{"id": "s1", "status": "ok",
"explanation": "Разбор шага", "caused_by": []}]}.
Return exactly one entry for every OCR step ID, without unknown IDs or duplicates.
Response entries may be in any order; references use the original OCR step order.
Do not return OCR fields or the full analysis_result.json. The server copies OCR
and attaches each entry without id as that step's analysis, preserving every OCR field.
analysis = {status: ok|error|consequence|minor|uncertain,
            explanation: nonempty Russian text, caused_by: [previous error step ids]}.
No error_id or E-code field. Describe the problem in words, including unfamiliar errors.
A marker [неразборчиво] in lines requires uncertain; no marker means another status.
Uncertainty does not propagate: assess the next readable step independently.
Only consequence has nonempty caused_by, referring directly to earlier error steps.
The server checks JSON identity, including types and array order, without normalization.
"""
from copy import deepcopy
from pipeline.common.helpers.validation.identity import identity_errors

STATUSES=('ok','error','consequence','minor','uncertain')


def validate_response(value,context):
    if type(value) is not dict or set(value)!={'statuses'} or type(value['statuses']) is not list:
        return ['$: expected only statuses array']
    ids={s['id'] for s in context['ocr']['steps']};seen=set();errors=[]
    for i,item in enumerate(value['statuses']):
        path=f'$.statuses[{i}]'
        if type(item) is not dict or set(item)!={'id','status','explanation','caused_by'}:
            errors.append(path+': expected only id, status, explanation, caused_by');continue
        sid=item['id']
        if type(sid) is not str or sid not in ids:errors.append(path+'.id: unknown OCR step')
        elif sid in seen:errors.append(path+'.id: duplicate OCR step')
        else:seen.add(sid)
    if seen!=ids:errors.append('$.statuses: every OCR step must have exactly one status')
    if errors:return errors
    return validate(assemble_response(value,context),context)


def assemble_response(value,context):
    """Called only after response validation; never modifies the accepted OCR or input."""
    result=deepcopy(context['ocr'])
    by_id={item['id']:item for item in value['statuses']}
    for step in result['steps']:
        addition=deepcopy(by_id[step['id']]);addition.pop('id')
        step['analysis']=addition
    return result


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
