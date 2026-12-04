"""The active material tree contains only current, independently importable inputs."""
import ast
import importlib.util
from pathlib import Path

import pytest
from pipeline.files import RepositoryFiles, TASK_OCR_CONTRACT


PIPELINE = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('number', range(14, 21))
def test_each_number_has_its_current_materials(number):
    task = PIPELINE / str(number)
    for name in ('ocr_specialties.md', 'analysis_specialties.md', 'criteria.md'):
        assert (task / 'prompts' / name).read_text(encoding='utf-8').strip()
    assert (task / 'contracts' / 'ocr_contract.py').is_file()
    assert (task / 'prompts' / 'ege_status.md').is_file() == (number in (15, 18))


def test_common_materials_are_explicit():
    for name in ('main', 'preparation', 'reading', 'ocr', 'analysis', 'grading',
                 'expert_grading', 'expert_tex_repair'):
        assert (PIPELINE / 'common' / 'prompts' / f'{name}.md').read_text(encoding='utf-8').strip()
    for name in ('preparation', 'ocr', 'analysis', 'result'):
        assert (PIPELINE / 'common' / 'contracts' / f'{name}_contract.py').is_file()


def test_active_materials_have_no_archive_or_research_directories():
    forbidden = {'legacy', 'legacy_prompts', 'hypotheses', 'research', 'evals'}
    for directory in [PIPELINE / 'common', *(PIPELINE / str(n) for n in range(14, 21))]:
        assert not [p for p in directory.rglob('*') if p.name in forbidden]


def test_material_contracts_do_not_import_previous_application():
    contracts = list(PIPELINE.glob('*/contracts/*.py'))
    assert len(contracts) >= 10
    for path in contracts:
        tree = ast.parse(path.read_text(encoding='utf-8'))
        imports = [node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
        imports += [alias.name for node in ast.walk(tree) if isinstance(node, ast.Import)
                    for alias in node.names]
        assert not [name for name in imports if name and name.split('.')[0] in ('app', 'tasks', 'legacy')]


@pytest.mark.parametrize('number', range(14, 21))
def test_every_ocr_contract_runs_without_old_material_loaders(number):
    path = PIPELINE / str(number) / 'contracts' / 'ocr_contract.py'
    spec = importlib.util.spec_from_file_location(f'task_{number}_ocr', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.TASK_NUMBER == number
    assert type(module.STEP_TYPES) is tuple
    value = {'steps': [{'id': 's1', 'type': 'answer', 'title': 'Ответ',
                        'lines': ['$x = 1$'], 'figure': None}], 'answer': '$x = 1$'}
    repository = RepositoryFiles(number)
    assert repository.validate(TASK_OCR_CONTRACT, value, {'figures_enabled': False}) == []
    assert repository.validate(TASK_OCR_CONTRACT, {**value, 'analysis': {}}, {'figures_enabled': False})
