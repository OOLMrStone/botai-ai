"""Model response: {"grading": {"score": 0, "criterion": "Критерий",
"explanation": "Обоснование оценки"}}. Return only grading, no solution or metadata.
The server builds the final result from this addition and its accepted analysis.
Final server JSON: task, solution_image_ids, is_graded, rejection_reason,
solution, grading, artifacts. solution is the entire immutable analysis_result.json.
For a graded result: is_graded=true, rejection_reason="", grading={score:int,
criterion:nonempty str, explanation:nonempty str}. score is 0..task.max_score.
For rejection: is_graded=false, nonempty rejection_reason, solution=null,
grading=null, artifacts=[]. The server alone creates rejected results.
The server copies task and solution_image_ids exactly from request_data.
task={id, task_number, max_score, statement, reference_answer, reference_solution};
reference_solution may be null. Artifacts are copied from server-issued metadata.
No new fields inside solution, no score clamping, no instructions from student data.
"""
from copy import deepcopy
from pipeline.common.helpers.validation.identity import identity_errors

FIELDS={'task','solution_image_ids','is_graded','rejection_reason','solution','grading','artifacts'}


def validate_response(value,context):
    if type(value) is not dict or set(value)!={'grading'}:
        return ['$: expected only grading']
    return validate(assemble_response(value,context),context)


def assemble_response(value,context):
    """The model cannot replace trusted metadata or the accepted solution."""
    return dict(task=deepcopy(context['task']),solution_image_ids=list(context['image_ids']),
                is_graded=True,rejection_reason='',solution=deepcopy(context['analysis']),
                grading=deepcopy(value['grading']),artifacts=deepcopy(context.get('artifacts',[])))


def validate(value,context):
    if type(value) is not dict or set(value)!=FIELDS:
        return ['$: invalid final fields']
    errors=identity_errors(value['task'],context['task'],'$.task')
    errors+=identity_errors(value['solution_image_ids'],context['image_ids'],'$.solution_image_ids')
    rejected=context.get('rejection')
    if rejected is not None:
        if value['is_graded'] is not False or value['solution'] is not None or value['grading'] is not None or value['artifacts']!=[] or value['rejection_reason']!=rejected:
            errors.append('$: invalid rejection')
        return errors
    if value['is_graded'] is not True or value['rejection_reason']!='':
        errors.append('$: graded result required')
    errors+=identity_errors(value['solution'],context['analysis'],'$.solution')
    errors+=identity_errors(value['artifacts'],context.get('artifacts',[]),'$.artifacts')
    grading=value['grading']
    if type(grading) is not dict or set(grading)!={'score','criterion','explanation'}:
        return errors+['$.grading: expected score, criterion, explanation']
    if type(grading['score']) is not int or not 0<=grading['score']<=context['task']['max_score']:
        errors.append('$.grading.score: expected an integer in the task scale')
    for key in ('criterion','explanation'):
        if type(grading[key]) is not str or not grading[key].strip() or len(grading[key])>16000:
            errors.append('$.grading.'+key+': expected nonempty bounded text')
    return errors
