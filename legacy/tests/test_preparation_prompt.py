"""Task preparation uses one explicit active prompt path without legacy fallback."""
from pathlib import Path
from contextlib import nullcontext
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from app.grading import prompt_files


def test_preparation_reads_only_the_active_path(tmp_path):
    active = tmp_path / 'tasks/common/prompts/preparation.md'
    active.parent.mkdir(parents=True)
    active.write_text('ACTIVE PREPARATION', encoding='utf-8')
    legacy = tmp_path / 'tasks/common/legacy_prompts/prep_prompt.md'
    legacy.parent.mkdir(parents=True)
    legacy.write_text('LEGACY MUST NOT BE USED', encoding='utf-8')
    assert prompt_files.preparation_prompt(root=tmp_path) == 'ACTIVE PREPARATION'
    active.unlink()
    with pytest.raises(FileNotFoundError):
        prompt_files.preparation_prompt(root=tmp_path)


def test_provider_uses_the_active_preparation_text():
    from app.grading.provider import PREP_PROMPT
    root = Path(__file__).resolve().parents[1]
    assert PREP_PROMPT == (root / 'tasks/common/prompts/preparation.md').read_text(encoding='utf-8')


def test_runtime_exports_preparation_at_its_exact_active_path(tmp_path):
    from deploy.build_runtime import export_runtime
    root = Path(__file__).resolve().parents[1]
    output = tmp_path / 'runtime'
    hashes = export_runtime(output)
    path = 'tasks/common/prompts/preparation.md'
    assert path in hashes
    assert (output / path).read_bytes() == (root / path).read_bytes()
    assert 'prompts/compatibility/prep_prompt.md' not in hashes


def test_preparation_explains_validation_feedback_in_the_active_file():
    assert ('Если получены ошибки валидации, исправь их и верни полный JSON '
            'по установленному формату') in prompt_files.preparation_prompt()


class PreparationTrace:
    step_context = {}

    def stage(self, phase):
        return nullcontext()

    def emit(self, *args):
        pass


@pytest.mark.parametrize('failure', ['schema', 'tex'])
async def test_v3_preparation_repair_is_json_data_without_legacy_prompts(settings, monkeypatch, failure):
    from app.grading import v2_service, v3_service
    from tasks.common.contracts import preparation_contract
    calls = []
    tex_calls = []
    ready = dict(status='ready', statement='Условие', reference_answer='7', reference_solution=None)

    async def chat(self, messages, tools=None, **kwargs):
        calls.append(deepcopy(messages))
        value = {} if failure == 'schema' and len(calls) == 1 else ready
        return {'role': 'assistant', 'content': json.dumps(value, ensure_ascii=False)}

    async def tex_errors(value):
        tex_calls.append(deepcopy(value))
        return ['$.statement: invalid_tex: example'] if failure == 'tex' and len(tex_calls) == 1 else []

    def forbidden(name):
        raise AssertionError(f'v3 preparation must not load legacy prompt {name}')

    monkeypatch.setattr(v2_service.V2MockProvider, 'chat', chat)
    monkeypatch.setattr(preparation_contract, 'tex_errors', tex_errors)
    monkeypatch.setattr(v2_service, 'legacy_prompt', forbidden)
    settings.llm.provider = 'mock'
    result = await v3_service.prepare_task(settings, {'task_id': 'task-id', 'task_number': 14},
        SimpleNamespace(part=lambda: {'type': 'image_url', 'image_url': {'url': 'mock-image'}}), PreparationTrace())
    assert len(calls) == 2
    assert calls[0][0]['content'] == prompt_files.preparation_prompt()
    feedback = json.loads(calls[1][-1]['content'])
    assert set(feedback) == {'accepted', 'errors'}
    assert feedback['accepted'] is False and feedback['errors']
    assert len(tex_calls) == (2 if failure == 'tex' else 1)
    assert result['statement'] == ready['statement'] and result['max_score'] == 2


async def test_v2_preparation_keeps_existing_repair_prompts(monkeypatch):
    from app.grading import v2_service
    calls = []
    names = []

    class Provider:
        def for_phase(self, phase):
            return self

        async def chat(self, messages, **kwargs):
            calls.append(deepcopy(messages))
            return {'content': '{}' if len(calls) == 1 else '{"ok":true}'}

    def legacy(name):
        names.append(name)
        return f'[{name}]'

    async def tex_errors(value):
        return []

    monkeypatch.setattr(v2_service, 'legacy_prompt', legacy)
    monkeypatch.setattr(v2_service, 'tex_errors', tex_errors)
    await v2_service._json_stage(Provider(), PreparationTrace(), 'preparation', [],
        lambda value: [] if value.get('ok') else ['$.ok: missing'])
    assert names == ['repair_response_prefix.md', 'repair_json_suffix.md']
    assert calls[1][-1]['content'] == '[repair_response_prefix.md]$.ok: missing[repair_json_suffix.md]'
