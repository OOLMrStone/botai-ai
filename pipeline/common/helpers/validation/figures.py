"""Pure figure-schema validation, without crop execution."""
from copy import deepcopy

def project_native_figure_for_validation(figure, path):
    """Validate v2 limits/path, then project a copy for the unchanged v1 validator."""
    projection = deepcopy(figure)
    errors = []
    if type(figure) is not dict or figure.get('kind') not in ('number_line', 'unit_circle'):
        return errors, projection
    for key, limit in (('points', 64), ('arcs', 128)):
        if type(figure.get(key)) is list and len(figure[key]) > limit:
            errors.append(f'{path}.{key}: at most {limit} entries')
    if type(figure.get('points')) is list:
        for index, point in enumerate(figure['points']):
            if type(point) is not dict:
                continue
            for key, limit in (('id', 128), ('value', 500)):
                if type(point.get(key)) is str and len(point[key]) > limit:
                    errors.append(f'{path}.points[{index}].{key}: at most {limit} characters')
    if figure['kind'] == 'number_line':
        for key, limit in (('variable', 64), ('note', 2000)):
            if type(figure.get(key)) is str and len(figure[key]) > limit:
                errors.append(f'{path}.{key}: at most {limit} characters')
        return errors, projection
    arcs = figure.get('arcs')
    if type(arcs) is not list:
        return errors, projection  # The shared validator handles the remaining shape.
    for index, arc in enumerate(arcs):
        if type(arc) is not dict:
            continue
        where = f'{path}.arcs[{index}]'
        if arc.get('direction') not in ('cw', 'ccw'):
            errors.append(f'{where}.direction: required cw or ccw; no default is inferred')
        full_circle = arc.get('full_circle')
        if type(full_circle) is not bool:
            errors.append(f'{where}.full_circle: required boolean')
        elif (type(arc.get('from')) is str and type(arc.get('to')) is str
              and full_circle != (arc['from'] == arc['to'])):
            errors.append(f'{where}.full_circle: must be true exactly when endpoint IDs are equal')
        projection['arcs'][index].pop('direction', None)
        projection['arcs'][index].pop('full_circle', None)
    return errors, projection

