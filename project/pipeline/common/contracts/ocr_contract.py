"""The assembled OCR result, without mathematical assessment.

Required fields, with no extras:
  result = {steps: [step], answer: nonempty str <=16000 | null}
  step = {id: s1..s999, type: one of the task contract's STEP_TYPES,
          title: nonempty str <=500, lines: [nonempty str <=16000] <=64,
          figure: null | a task-local tagged enum case {kind, ...case fields}}
There are 1..200 steps, unique IDs, in source order. Empty lines require a figure.
The task contract declares its figure validator; common code knows no figure kinds.
Unknown drawings are represented by [рисунок] in lines and figure=null. Do not
invent a kind or discard the drawing. With figures_enabled=false all figures are
null. Invalid known-case payloads are errors, never silently converted to null.

Unreadable text uses exactly [неразборчиво], only within lines. At most two steps
may contain it; [рисунок] is not unreadability. Formula strings use TeX inside
$...$ or $$...$$. Duplicate JSON keys are forbidden at the JSON input boundary.
The layout response is defined in reading_contract.py: line IDs, not new text.
Validation never changes accepted content or supplies missing values.
"""
import re

from pipeline.common.helpers.validation.notation import transcript_errors

UNREADABLE_MARKER = '[неразборчиво]'
MAX_UNCERTAIN_STEPS = 2


def contains_marker(value):
    if type(value) is str:
        return '[неразборчиво' in value
    if type(value) is dict:
        return any(contains_marker(item) for item in value.values())
    if type(value) is list:
        return any(contains_marker(item) for item in value)
    return False


def text(value, limit):
    return type(value) is str and bool(value.strip()) and len(value) <= limit


def validate(value, context):
    """context supplies trusted step_types and the selected task's figure_validator."""
    if type(value) is not dict or set(value) != {'steps', 'answer'}:
        return ['$: expected only steps and answer']
    steps = value['steps']
    if type(steps) is not list or not 1 <= len(steps) <= 200:
        return ['$.steps: expected 1..200 steps']
    errors = []
    if value['answer'] is not None and not text(value['answer'], 16000):
        errors.append('$.answer: expected nonempty text, at most 16000 characters, or null')
    if contains_marker(value['answer']):
        errors.append('$.answer: unreadable markers belong only in lines')
    ids = set()
    for i, step in enumerate(steps):
        path = f'$.steps[{i}]'
        if type(step) is not dict:
            errors.append(path + ': expected object')
            continue
        if set(step) != {'id', 'type', 'title', 'lines', 'figure'}:
            errors.append(path + ': expected only id, type, title, lines and figure')
        sid = step.get('id')
        if type(sid) is not str or not re.fullmatch(r's[1-9][0-9]{0,2}', sid):
            errors.append(path + '.id: expected s1..s999')
        elif sid in ids:
            errors.append(path + '.id: duplicate step ID')
        else:
            ids.add(sid)
        if step.get('type') not in context['step_types']:
            errors.append(path + '.type: expected one of ' + ', '.join(context['step_types']))
        if not text(step.get('title'), 500):
            errors.append(path + '.title: expected nonempty text, at most 500 characters')
        if contains_marker({key: item for key, item in step.items() if key != 'lines'}):
            errors.append(path + ': unreadable markers belong only in lines')
        lines = step.get('lines')
        if type(lines) is not list or len(lines) > 64 or any(not text(line, 16000) for line in lines):
            errors.append(path + '.lines: expected bounded text lines')
        elif lines:
            errors.extend(path + ': ' + error for error in transcript_errors('\n'.join(lines)))
            if any('[неразборчиво' in line.replace(UNREADABLE_MARKER, '') for line in lines):
                errors.append(path + '.lines: use exactly [неразборчиво]')
        figure = step.get('figure')
        if figure is None:
            if not lines:
                errors.append(path + ': expected lines or a figure')
        elif not context.get('figures_enabled', False):
            errors.append(path + '.figure: figures_disabled')
        elif context['figure_validator'] is None:
            errors.append(path + '.figure: no structured cases for this task; use [рисунок] in lines')
        else:
            errors.extend(context['figure_validator'](figure, path + '.figure'))
    if not errors and sum(any(UNREADABLE_MARKER in line for line in step['lines'])
                          for step in steps) > MAX_UNCERTAIN_STEPS:
        errors.append('$.steps: uncertain_step_limit')
    return errors
