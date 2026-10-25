"""Structural OCR checks used by numbered contracts."""

TYPE_NAMES = {
    'condition': 'запись условия',
    'odz': 'ОДЗ',
    'substitution': 'замена',
    'transform': 'преобразование',
    'solve': 'решение простейшего уравнения или неравенства',
    'intervals': 'метод интервалов',
    'back_substitution': 'обратная замена',
    'selection': 'отбор: корни на отрезке, учёт ОДЗ',
    'construction': 'рисунок, построение, график',
    'proof': 'доказательство',
    'computation': 'вычисление',
    'model': 'модель: сведение задачи к уравнению, неравенству или системе',
    'critical': 'критические значения параметра',
    'cases': 'исследование случаев, число решений',
    'example': 'пример',
    'estimate': 'оценка',
    'answer': 'ответ',
    'other': 'другое',
}


TASK_STEP_TYPES = {
    14: ('condition', 'odz', 'substitution', 'transform', 'solve', 'back_substitution', 'selection', 'answer',
         'other'),
    15: ('condition', 'construction', 'proof', 'computation', 'answer', 'other'),
    16: ('condition', 'odz', 'substitution', 'transform', 'solve', 'intervals', 'back_substitution', 'selection',
         'answer', 'other'),
    17: ('condition', 'model', 'transform', 'computation', 'solve', 'answer', 'other'),
    18: ('condition', 'construction', 'proof', 'computation', 'answer', 'other'),
    19: ('condition', 'odz', 'substitution', 'transform', 'model', 'construction', 'critical', 'cases', 'answer',
         'other'),
    20: ('condition', 'example', 'proof', 'estimate', 'computation', 'answer', 'other'),
}


STEP_TYPES = tuple(TYPE_NAMES)


SIGNS = ('+', '-', '0')


ENDS = ('-inf', '+inf')


def _is_text(value, *, empty=False):
    return type(value) is str and (empty or bool(value.strip()))


def _fields(value, required, path, optional=()):
    """Missing nullable members are errors too; callers have checked the object type."""
    return ([f'{path}.{key}: missing required field' for key in required if key not in value]
            + [f'{path}.{key}: unexpected field' for key in value
               if key not in required and key not in optional])


def _figure_errors(figure, path):
    if type(figure) is not dict:
        return [f'{path}: expected an object or null']
    errors = []
    kind = figure.get('kind')
    if kind not in ('number_line', 'unit_circle'):
        return [f'{path}.kind: expected "number_line" or "unit_circle"']
    required = ('kind', 'points', 'arcs') + (('variable', 'note') if kind == 'number_line' else ())
    errors += _fields(figure, required, path)
    if kind == 'number_line':
        if not _is_text(figure.get('variable')):
            errors.append(f'{path}.variable: expected a non-empty string')
        if figure.get('note') is not None and not _is_text(figure.get('note')):
            errors.append(f'{path}.note: expected a string or null')
    points = figure.get('points')
    ids = set()
    if type(points) is not list:
        errors.append(f'{path}.points: expected a list')
        points = []
    for i, point in enumerate(points):
        where = f'{path}.points[{i}]'
        if type(point) is not dict:
            errors.append(f'{where}: expected an object')
            continue
        errors += _fields(point, ('id', 'value', 'included', 'sign'), where, ('bound',))
        if not _is_text(point.get('id')) or point.get('id') in ENDS:
            errors.append(f'{where}.id: expected a non-empty string other than -inf/+inf')
        elif point['id'] in ids:
            errors.append(f'{where}.id: duplicate "{point["id"]}"')
        else:
            ids.add(point['id'])
        if not _is_text(point.get('value')):
            errors.append(f'{where}.value: expected a non-empty string')
        bound = point.get('bound', False)
        if type(bound) is not bool:
            errors.append(f'{where}.bound: expected true or false')
        if type(point.get('included')) is not bool and not (bound is True and point.get('included') is None):
            errors.append(f'{where}.included: expected true or false')
        if point.get('sign') is not None and point.get('sign') not in SIGNS:
            errors.append(f'{where}.sign: expected "+", "-", "0" or null')
    arcs = figure.get('arcs')
    if type(arcs) is not list:
        errors.append(f'{path}.arcs: expected a list')
        arcs = []
    ends = ids | (set(ENDS) if kind == 'number_line' else set())
    for i, arc in enumerate(arcs):
        where = f'{path}.arcs[{i}]'
        if type(arc) is not dict:
            errors.append(f'{where}: expected an object')
            continue
        errors += _fields(arc, ('from', 'to', 'sign', 'selected'), where)
        for end in ('from', 'to'):
            if type(arc.get(end)) is not str or arc[end] not in ends:
                errors.append(f'{where}.{end}: expected a point id' + (' or -inf/+inf' if kind == 'number_line' else ''))
        if arc.get('sign') is not None and arc.get('sign') not in SIGNS:
            errors.append(f'{where}.sign: expected "+", "-", "0" or null')
        if type(arc.get('selected')) is not bool:
            errors.append(f'{where}.selected: expected true or false')
    return errors


def ocr_errors(ocr, task_number=None) -> list[str]:
    """Problems of the reader's structured transcript; [] when it is valid. Step types are the task's own."""
    if type(ocr) is not dict:
        return ['$.ocr: expected an object']
    errors = _fields(ocr, ('steps', 'answer'), '$.ocr')
    types = TASK_STEP_TYPES.get(task_number, STEP_TYPES) if type(task_number) is int else STEP_TYPES
    if task_number is not None and (type(task_number) is not int or task_number not in TASK_STEP_TYPES):
        errors.append('$.task.task_number: expected a supported task number')
    if ocr.get('answer') is not None and not _is_text(ocr.get('answer')):
        errors.append('$.ocr.answer: expected a string or null')
    steps = ocr.get('steps')
    if type(steps) is not list or not steps:
        return errors + ['$.ocr.steps: expected a non-empty list']
    ids = set()
    for i, step in enumerate(steps):
        where = f'$.ocr.steps[{i}]'
        if type(step) is not dict:
            errors.append(f'{where}: expected an object')
            continue
        errors += _fields(step, ('id', 'type', 'title', 'lines', 'figure'), where)
        if not _is_text(step.get('id')):
            errors.append(f'{where}.id: expected a non-empty string')
        elif step['id'] in ids:
            errors.append(f'{where}.id: duplicate "{step["id"]}"')
        else:
            ids.add(step['id'])
        if step.get('type') not in types:
            errors.append(f'{where}.type: expected one of {", ".join(types)}')
        if not _is_text(step.get('title')):
            errors.append(f'{where}.title: expected a non-empty string')
        lines = step.get('lines')
        if type(lines) is not list or not all(_is_text(line, empty=True) for line in lines):
            errors.append(f'{where}.lines: expected a list of strings')
        if step.get('figure') is not None:
            errors += _figure_errors(step['figure'], f'{where}.figure')
        if (type(lines) is not list or not any(_is_text(line) for line in lines)) and step.get('figure') is None:
            errors.append(f'{where}: expected lines or a figure')
    return errors

