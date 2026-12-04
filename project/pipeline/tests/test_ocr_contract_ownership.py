"""One OCR skeleton, one task policy, and isolated figure cases."""
from copy import deepcopy
import importlib.util
import shutil

import pytest

from pipeline.files import AccessDenied, RepositoryFiles, ROOT
from pipeline.state import Pipeline
from pipeline.tests.fixtures import task, ocr

COMMON = 'pipeline/common/contracts/ocr_contract.py'
TASK = 'pipeline/{task_number}/contracts/ocr_contract.py'
FIGURES = 'pipeline/{task_number}/helpers/validation/figures.py'
TYPES = {
    14: ('condition', 'odz', 'substitution', 'transform', 'solve', 'back_substitution', 'selection', 'answer', 'other'),
    15: ('condition', 'construction', 'proof', 'computation', 'answer', 'other'),
    16: ('condition', 'odz', 'substitution', 'transform', 'solve', 'intervals', 'back_substitution', 'selection', 'answer', 'other'),
    17: ('condition', 'model', 'transform', 'computation', 'solve', 'answer', 'other'),
    18: ('condition', 'construction', 'proof', 'computation', 'answer', 'other'),
    19: ('condition', 'odz', 'substitution', 'transform', 'model', 'construction', 'critical', 'cases', 'answer', 'other'),
    20: ('condition', 'example', 'proof', 'estimate', 'computation', 'answer', 'other'),
}


@pytest.fixture
def repository(tmp_path):
    shutil.copytree(ROOT / 'pipeline', tmp_path / 'pipeline',
                    ignore=shutil.ignore_patterns('tests', '__pycache__', 'node_modules'))
    return tmp_path


def validate(number, value, root=ROOT, **context):
    return RepositoryFiles(number, root).validate(TASK, value, context)


@pytest.mark.parametrize('number', range(14, 21))
def test_task_type_set_remains_exact(number):
    repo = RepositoryFiles(number)
    for kind in set(sum(TYPES.values(), ())) | {'invented', None, 1}:
        value = ocr(); value['steps'][0]['type'] = kind
        assert bool(repo.validate(TASK, value, {})) == (kind not in TYPES[number])


@pytest.mark.parametrize('number', range(14, 21))
def test_editing_one_task_policy_changes_visible_and_executable_types(number, repository):
    path = repository / TASK.replace('{task_number}', str(number))
    path.write_text(path.read_text().replace("'other'", "'custom_step'"))
    pipeline = Pipeline(task(number), ['photo'], root=repository)
    packet = pipeline.prepare_stage()
    assert COMMON in [item['path'] for item in packet['instructions']]
    policy = next(item['content'] for item in packet['instructions'] if item['path'] == TASK)
    assert 'custom_step' in policy
    value = ocr()
    for step in value['steps']: step['type'] = 'custom_step'
    assert pipeline._repository.validate(TASK, value, {}) == []
    value['steps'][0]['type'] = 'other'
    assert pipeline._repository.validate(TASK, value, {})


def test_common_source_is_pinned_and_new_runs_execute_new_source(repository):
    old = RepositoryFiles(14, repository)
    path = repository / COMMON
    path.write_text(path.read_text() + '\ndef validate(value, context):\n    return ["changed common rule"]\n')
    with pytest.raises(AccessDenied, match='changed'):
        old.validate(TASK, ocr(), {})
    assert RepositoryFiles(14, repository).validate(TASK, ocr(), {}) == ['changed common rule']


@pytest.mark.parametrize('number', [14, 16])
def test_figure_dependency_is_task_bound_pinned_and_exported(number, repository, tmp_path):
    from scripts.build_runtime import export_runtime
    repo = RepositoryFiles(number, repository)
    assert FIGURES in repo.hashes
    with pytest.raises(AccessDenied):
        repo.read(FIGURES.replace('{task_number}', str(30-number)))
    path = repository / FIGURES.replace('{task_number}', str(number))
    path.write_text(path.read_text() + '\n# rule changed\n')
    with pytest.raises(AccessDenied, match='changed'): repo.assert_unchanged()
    output = tmp_path / 'runtime'
    hashes = export_runtime(output)
    assert FIGURES.replace('{task_number}', str(number)) in hashes
    assert RepositoryFiles(number, output).read(COMMON) == (ROOT / COMMON).read_text()


@pytest.mark.parametrize('problem', ['missing', 'symlink'])
def test_missing_or_unsafe_figure_helper_fails_before_request(repository, problem):
    path = repository / FIGURES.replace('{task_number}', '14')
    path.unlink()
    if problem == 'symlink': path.symlink_to(repository / COMMON)
    with pytest.raises(AccessDenied): RepositoryFiles(14, repository)


def test_task_without_structured_entities_needs_no_empty_helper():
    for number in (15, 17, 18, 19, 20):
        repo = RepositoryFiles(number)
        assert FIGURES not in repo.hashes
        assert validate(number, ocr(['[рисунок]'])) == []


def figure(kind):
    value = {'kind': kind, 'points': [dict(id='p', value='$0$', included=True, sign=None)],
             'arcs': [dict(**{'from': 'p', 'to': 'p'}, sign=None, selected=True)]}
    if kind == 'number_line': value.update(variable='x', note=None)
    else: value['arcs'][0].update(direction='ccw', full_circle=True)
    return value


@pytest.mark.parametrize('number,kinds', [(14, {'number_line', 'unit_circle'}), (16, {'number_line'})])
def test_figure_enum_cases_are_local_and_validate_payload(number, kinds):
    path = ROOT / FIGURES.replace('{task_number}', str(number))
    spec = importlib.util.spec_from_file_location(f'figures_{number}', path)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    assert {case.value for case in module.FigureKind} == kinds
    for kind in ('number_line', 'unit_circle', 'unknown', 'image'):
        value = ocr(); value['steps'][0]['figure'] = figure(kind)
        before = deepcopy(value)
        assert bool(validate(number, value, figures_enabled=True)) == (kind not in kinds)
        assert value == before
        assert validate(number, value, figures_enabled=False)
    if number == 16: assert 'unit_circle' not in path.read_text()


@pytest.mark.parametrize('change', ['extra', 'missing', 'duplicate_point', 'bad_endpoint', 'bool_int',
                                    'oversize', 'bad_direction', 'wrong_full_circle'])
def test_known_figure_malformed_payload_is_not_silently_repaired(change):
    value = ocr(); fig = value['steps'][0]['figure'] = figure('unit_circle')
    if change == 'extra': fig['unexpected'] = True
    elif change == 'missing': del fig['points'][0]['sign']
    elif change == 'duplicate_point': fig['points'].append(deepcopy(fig['points'][0]))
    elif change == 'bad_endpoint': fig['arcs'][0]['to'] = '-inf'
    elif change == 'bool_int': fig['points'][0]['included'] = 1
    elif change == 'oversize': fig['points'][0]['value'] = 'x' * 501
    elif change == 'bad_direction': fig['arcs'][0]['direction'] = 'left'
    elif change == 'wrong_full_circle': fig['arcs'][0]['full_circle'] = False
    before = deepcopy(value)
    assert validate(14, value, figures_enabled=True)
    assert value == before


@pytest.mark.parametrize('number', range(14, 21))
def test_drawing_marker_is_readable_and_never_counts_as_uncertain(number):
    assert validate(number, ocr(['[рисунок]'] * 3)) == []
    assert validate(number, ocr(['[неразборчиво]'] * 3)) == ['$.steps: uncertain_step_limit']
