"""Preparation's complete validation policy is owned by its explicit contract."""
from copy import deepcopy
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_preparation_prompt import PreparationTrace


def contract():
    return importlib.import_module('tasks.common.contracts.preparation_contract')


def ready():
    return dict(status='ready', statement='Условие', reference_answer='7', reference_solution=None)


@pytest.mark.parametrize('change, expected', [
    ('missing', '$: expected task preparation object'),
    ('extra', '$: expected task preparation object'),
    ('status', '$.status: invalid status'),
    ('blank', '$.statement: expected bounded nonempty text'),
    ('statement_limit', '$.statement: expected bounded nonempty text'),
    ('answer_limit', '$.reference_answer: expected bounded nonempty text'),
    ('solution_limit', '$.reference_solution: expected bounded nonempty text'),
    ('rejected_text', '$: rejected preparation must have null fields'),
])
async def test_schema_errors_stop_before_tex(change, expected, monkeypatch):
    module = contract()
    value = ready()
    if change == 'missing': value.pop('statement')
    elif change == 'extra': value['score'] = 2
    elif change == 'status': value['status'] = 'unknown'
    elif change == 'blank': value['statement'] = ' '
    elif change == 'statement_limit': value['statement'] = 'x' * 16001
    elif change == 'answer_limit': value['reference_answer'] = 'x' * 16001
    elif change == 'solution_limit': value['reference_solution'] = 'x' * 32001
    else: value['status'] = 'unclear'

    async def forbidden(value):
        raise AssertionError('TeX must run only after schema validation')

    monkeypatch.setattr(module, 'tex_errors', forbidden)
    assert await module.validate(value) == [expected]


@pytest.mark.parametrize('status', ['ready', 'unclear', 'attack'])
async def test_contract_explicitly_runs_tex_once_after_its_schema(status, monkeypatch):
    module = contract()
    value = ready() if status == 'ready' else dict(status=status, statement=None, reference_answer=None, reference_solution=None)
    before = deepcopy(value)
    calls = []

    async def tex_errors(data):
        calls.append(deepcopy(data))
        return ['$.statement: invalid_tex: fixture']

    monkeypatch.setattr(module, 'tex_errors', tex_errors)
    assert await module.validate(value) == ['$.statement: invalid_tex: fixture']
    assert calls == [before] and value == before


async def test_v3_preparation_invokes_complete_contract_without_hidden_v2_checks(settings, monkeypatch):
    from app.grading import v2_service, v3_service
    module = contract()
    calls = []

    async def validate(value):
        calls.append(deepcopy(value))
        return []

    async def chat(self, messages, tools=None, **kwargs):
        return {'content': json.dumps(ready(), ensure_ascii=False)}

    def forbidden(*args, **kwargs):
        raise AssertionError('Preparation coordinator must use the complete preparation contract')

    monkeypatch.setattr(module, 'validate', validate)
    monkeypatch.setattr(v2_service.V2MockProvider, 'chat', chat)
    monkeypatch.setattr(v2_service, '_json_stage', forbidden)
    monkeypatch.setattr(v2_service, '_preparation_errors', forbidden)
    monkeypatch.setattr(v2_service, 'tex_errors', forbidden)
    settings.llm.provider = 'mock'
    result = await v3_service.prepare_task(settings, {'task_id': 'task-id', 'task_number': 14},
        SimpleNamespace(part=lambda: {'type': 'image_url', 'image_url': {'url': 'mock-image'}}), PreparationTrace())
    assert calls == [ready()]
    assert result['reference_answer'] == '7'


async def test_v3_preparation_preserves_four_attempt_budget_and_error_classification(settings, monkeypatch):
    from app.core.errors import LLMResponseFormatError
    from app.grading import v2_service, v3_service
    module = contract()
    calls = []
    closed = []

    async def validate(value):
        return ['$.statement: invalid_tex: fixture']

    async def chat(self, messages, tools=None, **kwargs):
        calls.append(deepcopy(messages))
        return {'content': json.dumps(ready(), ensure_ascii=False)}

    async def close(self):
        closed.append(True)

    monkeypatch.setattr(module, 'validate', validate)
    monkeypatch.setattr(v2_service.V2MockProvider, 'chat', chat)
    monkeypatch.setattr(v2_service.V2MockProvider, 'close', close)
    settings.llm.provider = 'mock'
    with pytest.raises(LLMResponseFormatError) as caught:
        await v3_service.prepare_task(settings, {'task_id': 'task-id', 'task_number': 14},
            SimpleNamespace(part=lambda: {'type': 'image_url', 'image_url': {'url': 'mock-image'}}), PreparationTrace())
    assert len(calls) == 4 and closed == [True]
    assert caught.value.details['diagnostic_code'] == 609
    assert caught.value.details['exhausted'] is True
    assert caught.value.details['attempt'] == 4
    assert json.loads(calls[-1][-1]['content']) == {
        'accepted': False, 'errors': ['$.statement: invalid_tex: fixture']}


def test_tex_compatibility_import_uses_canonical_contract_helper():
    from app.grading import tex_validation as compatibility
    helper = importlib.import_module('tasks.common.contracts.helpers.tex_validation')
    assert compatibility.tex_errors is helper.tex_errors
    assert compatibility.TexValidatorUnavailable is helper.TexValidatorUnavailable
    assert compatibility.shutil is helper.shutil and compatibility.asyncio is helper.asyncio
    assert helper.SCRIPT == Path(helper.__file__).with_name('katex_runtime') / 'validate.cjs'
    assert helper.SCRIPT.is_file()


def test_runtime_contains_preparation_contract_and_exact_helper_tree(tmp_path):
    from deploy.build_runtime import export_runtime
    root = Path(__file__).resolve().parents[1]
    output = tmp_path / 'runtime'
    hashes = export_runtime(output)
    required = ['tasks/common/contracts/preparation_contract.py',
                'tasks/common/contracts/helpers/tex_validation.py']
    required += ['tasks/common/contracts/helpers/katex_runtime/' + name for name in
                 ('validate.cjs', 'package.json', 'package-lock.json', 'KATEX-LICENSE')]
    for path in required:
        assert path in hashes
        assert (output / path).read_bytes() == (root / path).read_bytes()
    assert not any('node_modules' in path or path.startswith('app/grading/katex_runtime/') for path in hashes)
    docker = (output / 'Dockerfile').read_text()
    assert 'COPY tasks/common/contracts/helpers/katex_runtime/package.json ' in docker
    assert '/srv/tasks/common/contracts/helpers/katex_runtime/node_modules' in docker
