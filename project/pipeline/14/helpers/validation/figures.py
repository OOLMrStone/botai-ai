"""Tagged figure cases for task 14; no rendering or image cropping.

All listed fields are required; unknown fields are forbidden.
number_line = {kind: number_line, variable: nonempty str <=64, note: nonempty str <=2000|null,
               points: [point] <=64, arcs: [arc] <=128}
point = {id: nonempty str <=128, value: nonempty str <=500, included: bool,
         sign: +|-|0|null}. Optional bound: bool; bound=true permits included=null.
arc = {from: point ID or -inf/+inf, to: point ID or -inf/+inf,
       sign: +|-|0|null, selected: bool}. Point IDs are unique.
unit_circle = {kind: unit_circle, points: [point] <=64, arcs: [circle_arc] <=128}.
A circle_arc has the arc fields plus direction: cw|ccw and full_circle: bool.
Circle endpoints must be point IDs; full_circle is true iff endpoint IDs are equal.
"""
from enum import StrEnum


class FigureKind(StrEnum):
    NUMBER_LINE = 'number_line'
    UNIT_CIRCLE = 'unit_circle'


SIGNS = ('+', '-', '0')


ENDS = ('-inf', '+inf')


def _is_text(value):
    return type(value) is str and bool(value.strip())


def _fields(value, required, path, optional=()):
    """Missing nullable members are errors too; callers have checked the object type."""
    return ([f'{path}.{key}: missing required field' for key in required if key not in value]
            + [f'{path}.{key}: unexpected field' for key in value
               if key not in required and key not in optional])


def validate(figure, path):
    if type(figure) is not dict:
        return [f'{path}: expected an object or null']
    errors = []
    kind = figure.get('kind')
    if kind not in tuple(case.value for case in FigureKind):
        return [f'{path}.kind: unknown case; use [рисунок] in lines with figure=null']
    required = ('kind', 'points', 'arcs') + (('variable', 'note') if kind == 'number_line' else ())
    errors += _fields(figure, required, path)
    if kind == 'number_line':
        if not _is_text(figure.get('variable')) or len(figure['variable']) > 64:
            errors.append(f'{path}.variable: expected a non-empty string')
        if figure.get('note') is not None and (not _is_text(figure.get('note')) or len(figure['note']) > 2000):
            errors.append(f'{path}.note: expected a string or null')
    points = figure.get('points')
    ids = set()
    if type(points) is not list:
        errors.append(f'{path}.points: expected a list')
        points = []
    if len(points) > 64:
        errors.append(f'{path}.points: at most 64 entries')
    for i, point in enumerate(points):
        where = f'{path}.points[{i}]'
        if type(point) is not dict:
            errors.append(f'{where}: expected an object')
            continue
        errors += _fields(point, ('id', 'value', 'included', 'sign'), where, ('bound',))
        if not _is_text(point.get('id')) or len(point['id']) > 128 or point['id'] in ENDS:
            errors.append(f'{where}.id: expected a non-empty string other than -inf/+inf')
        elif point['id'] in ids:
            errors.append(f'{where}.id: duplicate "{point["id"]}"')
        else:
            ids.add(point['id'])
        if not _is_text(point.get('value')) or len(point['value']) > 500:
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
    if len(arcs) > 128:
        errors.append(f'{path}.arcs: at most 128 entries')
    ends = ids | (set(ENDS) if kind == 'number_line' else set())
    for i, arc in enumerate(arcs):
        where = f'{path}.arcs[{i}]'
        if type(arc) is not dict:
            errors.append(f'{where}: expected an object')
            continue
        required = ('from', 'to', 'sign', 'selected')
        if kind == 'unit_circle':
            required += ('direction', 'full_circle')
            if arc.get('direction') not in ('cw', 'ccw'):
                errors.append(f'{where}.direction: expected cw or ccw')
            if type(arc.get('full_circle')) is not bool:
                errors.append(f'{where}.full_circle: expected true or false')
            elif arc['full_circle'] != (arc.get('from') == arc.get('to')):
                errors.append(f'{where}.full_circle: true exactly when endpoint IDs are equal')
        errors += _fields(arc, required, where)
        for end in ('from', 'to'):
            if type(arc.get(end)) is not str or arc[end] not in ends:
                errors.append(f'{where}.{end}: expected a point id' + (' or -inf/+inf' if kind == 'number_line' else ''))
        if arc.get('sign') is not None and arc.get('sign') not in SIGNS:
            errors.append(f'{where}.sign: expected "+", "-", "0" or null')
        if type(arc.get('selected')) is not bool:
            errors.append(f'{where}.selected: expected true or false')
    return errors
