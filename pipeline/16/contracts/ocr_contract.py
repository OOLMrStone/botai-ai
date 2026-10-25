"""OCR result: preserve the student's visible record, without mathematical assessment.
This is the server-assembled result, not the layout model response. The model
returns line IDs under reading_contract.py; the server inserts accepted text.
Only steps and answer are allowed here. Unreadable text is [неразборчиво] within lines.
No more than two steps may contain this marker; unresolved votes do not invent text.

Schema (every listed field required):
  result = {steps: [step], answer: nonempty str | null}
  answer: at most 16000 Unicode code points, matching the cabinet contract.
  step = {id: s1..s999, type: one of STEP_TYPES, title: nonempty str <=500,
          lines: [nonempty str <=16000] <=64, figure: figure | null}
  steps: 1..200, unique ids, original order. Empty lines only with a figure.
  figure = {kind: number_line, variable: str <=64, note: str <=2000 | null,
            points: [point] <=64, arcs: [arc] <=128}
         | {kind: unit_circle, points: [point] <=64, arcs: [circle_arc] <=128}
         | {kind: image, artifact_id: a server-issued crop id, alt: str <=200}
  point = {id: str <=128, value: str <=500, included: bool, sign: +|-|0|null}
          Optional bound: bool; if bound=true, included may be null.
  arc = {from: point id or -inf, to: point id or +inf, sign: +|-|0|null, selected: bool}
  circle_arc additionally has direction: cw|ccw and full_circle: bool.
  A circle has no infinities; full_circle iff from==to. Point ids are unique.
  Geometry tasks use original image crops. Only tasks 14 and 16 use native figures.
  With figures_enabled=false every figure is null. Unknown fields are forbidden.
  Formula strings use TeX in $...$ or $$...$$. JSON duplicate keys are forbidden.
The server validates; it never changes the accepted record or supplies missing values.
"""
import re
from copy import deepcopy
from pipeline.common.helpers.validation.ocr import ocr_errors
from pipeline.common.helpers.validation.figures import project_native_figure_for_validation
from pipeline.common.helpers.validation.notation import transcript_errors

TASK_NUMBER = 16
STEP_TYPES = ('condition', 'odz', 'substitution', 'transform', 'solve', 'intervals', 'back_substitution', 'selection', 'answer', 'other')
UNREADABLE_MARKER = '[неразборчиво]'
MAX_UNCERTAIN_STEPS = 2


def validate(value, context):
    if type(value) is not dict or set(value) != {'steps', 'answer'}:
        return ['$: expected only steps and answer']
    steps=value['steps']
    if type(steps) is not list or not 1 <= len(steps) <= 200:
        return ['$.steps: expected 1..200 steps']
    errors=[]
    def contains_marker(obj):
        if type(obj) is str:return '[неразборчиво' in obj
        if type(obj) is dict:return any(contains_marker(x) for x in obj.values())
        if type(obj) is list:return any(contains_marker(x) for x in obj)
        return False
    if contains_marker(value['answer']):errors.append('$.answer: unreadable markers belong only in lines')
    if type(value['answer']) is str and len(value['answer'])>16000:
        errors.append('$.answer: at most 16000 characters')
    projected=deepcopy(value)
    for i,step in enumerate(steps):
        path=f'$.steps[{i}]'
        if type(step) is not dict:
            return [path+': expected object']
        if type(step.get('id')) is not str or not re.fullmatch(r's[1-9][0-9]{0,2}',step['id']):
            errors.append(path+'.id: expected s1..s999')
        if type(step.get('title')) is str and len(step['title'])>500:
            errors.append(path+'.title: at most 500 characters')
        if contains_marker({k:v for k,v in step.items() if k!='lines'}):
            errors.append(path+': unreadable markers belong only in lines')
        lines=step.get('lines')
        if type(lines) is not list or len(lines)>64 or any(type(x) is not str or not x.strip() or len(x)>16000 for x in lines):
            errors.append(path+'.lines: expected bounded text lines')
        elif lines:
            errors.extend(path+': '+e for e in transcript_errors('\n'.join(lines)))
            if any('[неразборчиво' in x.replace(UNREADABLE_MARKER,'') for x in lines):
                errors.append(path+'.lines: use exactly [неразборчиво]')
        figure=step.get('figure')
        if figure is not None:
            if not context.get('figures_enabled',False):
                errors.append(path+'.figure: figures_disabled')
            if type(figure) is dict and figure.get('kind')=='image':
                if set(figure)!={'kind','artifact_id','alt'} or type(figure.get('alt')) is not str or not figure['alt'].strip() or len(figure['alt'])>200:
                    errors.append(path+'.figure: invalid image figure')
                if not any(a['id']==figure.get('artifact_id') for a in context.get('artifacts',[])):
                    errors.append(path+'.figure.artifact_id: unknown server crop')
                projected['steps'][i]['figure']=None
                if not projected['steps'][i].get('lines'):
                    projected['steps'][i]['lines']=['image']
            else:
                if TASK_NUMBER not in (14,16):
                    errors.append(path+'.figure: this task requires an original image crop')
                extra,projection=project_native_figure_for_validation(figure,path+'.figure')
                errors.extend(extra);projected['steps'][i]['figure']=projection
    try:
        errors.extend(ocr_errors(projected,TASK_NUMBER))
    except (TypeError,KeyError,ValueError):
        errors.append('$: invalid OCR field types')
    if not errors and sum(any(UNREADABLE_MARKER in line for line in step['lines']) for step in steps)>MAX_UNCERTAIN_STEPS:
        errors.append('$.steps: uncertain_step_limit')
    return errors
