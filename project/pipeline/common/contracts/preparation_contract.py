"""Preparation JSON: status, statement, reference_answer, reference_solution.
Validate the field contract first, then TeX with the shared offline helper.
"""
from pipeline.common.helpers.validation.tex_validation import tex_errors


def validate_fields(data):
    fields = {'status', 'statement', 'reference_answer', 'reference_solution'}
    if type(data) is not dict or set(data) != fields:
        return ['$: expected task preparation object']
    if data['status'] not in ('ready', 'unclear', 'attack'):
        return ['$.status: invalid status']
    if data['status'] != 'ready':
        return [] if all(data[k] is None for k in fields - {'status'}) else ['$: rejected preparation must have null fields']
    errors = []
    for key, limit in [('statement', 16000), ('reference_answer', 16000), ('reference_solution', 32000)]:
        value = data[key]
        if key == 'reference_solution' and value is None:
            continue
        if type(value) is not str or not value.strip() or len(value) > limit:
            errors.append(f'$.{key}: expected bounded nonempty text')
    return errors


async def validate(data):
    errors = validate_fields(data)
    if errors:
        return errors
    return await tex_errors(data)
