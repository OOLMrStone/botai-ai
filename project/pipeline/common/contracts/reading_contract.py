"""Frozen reading and its layout-only response.

Merged reading: {lines: [nonempty str], regions: [[page, x1, y1, x2, y2]]}.
There are 1..2000 lines of <=16000 characters. Older readings may omit regions.
Strip readings may also return an empty list when the band has no writing.
Each string is one complete text/TeX line, without embedded CR/LF. Mathematical
notation is already final. Unreadable fragments use exactly [неразборчиво].

Layout response: {steps: [{id, type, title, line_ids}], answer_line_ids: [line_id]}.
Use every supplied reading line ID exactly once across steps, in source order.
Each step has 1..64 line IDs; there are 1..200 steps. Step id/type/title follow
the task OCR contract. No text, answer string or figure is returned by the model.
answer_line_ids selects known lines once, in source order, or [] when no readable
student answer is present. The server copies selected strings without rewriting.
"""
import json

from pipeline.common.helpers.validation.notation import detached_implication, split_group_bracket, transcript_errors

MARKER = '[неразборчиво]'


def validate_reading(value, context=None):
    context = context or {}
    strip = context.get('allow_empty', False)
    if type(value) is not dict or 'lines' not in value or set(value) - {'lines', 'regions'}:
        return ['$: expected lines with optional whole-page regions']
    if strip and 'regions' in value:
        return ['$.regions: strip readings must contain only lines']
    lines = value['lines']
    minimum = 0 if strip else 1
    if type(lines) is not list or not minimum <= len(lines) <= 2000:
        return ['$.lines: expected 1..2000 reading lines']
    errors = []
    for i, line in enumerate(lines):
        path = f'$.lines[{i}]'
        if (type(line) is not str or not line.strip() or len(line) > 16000
                or '\n' in line or '\r' in line):
            errors.append(path + ': expected nonempty bounded single line')
        else:
            errors.extend(path + ': ' + error for error in transcript_errors(line))
            if context.get('require_complete_groups') and split_group_bracket(line):
                errors.append(path + ': split_group_bracket: encode each visible group as one TeX block')
            if context.get('require_joined_implication') and detached_implication(line):
                errors.append(path + ': split_group_bracket: recheck the photo and group the premises '
                              'before the right brace in a single TeX formula with its conclusion')
            if '[неразборчиво' in line.replace(MARKER, ''):
                errors.append(path + ': use exactly [неразборчиво]')
    if not errors and 'regions' in value:
        regions = value['regions']
        if type(regions) is not list or len(regions) != len(lines):
            return ['$.regions: expected one [page,x1,y1,x2,y2] per line in order']
        for i, row in enumerate(regions):
            if (type(row) is not list or len(row) != 5 or any(type(n) is not int for n in row)
                    or not 1 <= row[0] <= context.get('page_count', 0)
                    or not 0 <= row[1] < row[3] <= 1000 or not 0 <= row[2] < row[4] <= 1000):
                errors.append(f'$.regions[{i}]: expected existing page and ordered integer bounds in 0..1000')
    try:
        if len(json.dumps(value, ensure_ascii=False).encode('utf-8')) > 256000:
            errors.append('$.lines: reading_size_limit')
    except (TypeError, ValueError, UnicodeError):
        errors.append('$.lines: invalid reading encoding')
    return errors


def validate_response(value, context):
    if type(value) is not dict or set(value) != {'steps', 'answer_line_ids'}:
        return ['$: expected only steps and answer_line_ids']
    steps = value['steps']
    if type(steps) is not list or not 1 <= len(steps) <= 200:
        return ['$.steps: expected 1..200 layout steps']
    expected = [line['id'] for line in context['reading_lines']]
    covered = []
    errors = []
    for i, step in enumerate(steps):
        path = f'$.steps[{i}]'
        if type(step) is not dict or set(step) != {'id', 'type', 'title', 'line_ids'}:
            errors.append(path + ': expected only id, type, title and line_ids')
            continue
        ids = step['line_ids']
        if type(ids) is not list or not 1 <= len(ids) <= 64 or any(type(x) is not str for x in ids):
            errors.append(path + '.line_ids: expected 1..64 source line IDs')
        else:
            covered.extend(ids)
    if covered != expected:
        errors.append('$.steps.line_ids: source_coverage: use every source ID exactly once in source order')
    answer = value['answer_line_ids']
    if type(answer) is not list or any(type(x) is not str for x in answer):
        errors.append('$.answer_line_ids: expected source line IDs')
    elif len(set(answer)) != len(answer) or [x for x in expected if x in set(answer)] != answer:
        errors.append('$.answer_line_ids: answer_source_order: select existing IDs once in source order')
    return errors


def assemble_response(value, context):
    source = {line['id']: line['text'] for line in context['reading_lines']}
    return {'steps': [dict(id=step['id'], type=step['type'], title=step['title'],
                           lines=[source[lid] for lid in step['line_ids']], figure=None)
                      for step in value['steps']],
            'answer': '\n'.join(source[lid] for lid in value['answer_line_ids']) or None}
