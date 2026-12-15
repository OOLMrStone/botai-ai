"""The OCR benchmark captures only image inputs and preserves actual run boundaries."""
import asyncio
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
import pytest

from pipeline.common.helpers.system.errors import LLMConfigError


TOOLS = Path(__file__).resolve().parents[1] / 'tools'


@pytest.fixture
def capture_tool(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(TOOLS))
    spec = importlib.util.spec_from_file_location('capture_ocr14', TOOLS / 'capture_ocr14.py')
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    cases = {}
    for case_id, color in (('13.1.1', 'white'), ('13.1.2', 'gray')):
        folder = tmp_path / case_id
        folder.mkdir()
        path = folder / 'solution.png'
        Image.new('RGB', (40, 60), color).save(path)
        cases[case_id] = {
            'photos': ['solution.png'],
            'photo_sha256': [sha256(path.read_bytes()).hexdigest()],
            'reference_lines': ['HIDDEN REFERENCE'],
            'human': {'comment': 'HIDDEN COMMENT'},
        }
    manifest = tmp_path / 'ocr-review.json'
    manifest.write_text(json.dumps({'cases': cases}), encoding='utf-8')
    return tool, manifest


@pytest.mark.parametrize('recover', [True, False])
async def test_deadline_retries_once_and_reuses_accepted_strips(capture_tool, monkeypatch, tmp_path, recover):
    tool, reference = capture_tool
    counts = {}

    class HangingMock(tool.MockProvider):
        async def chat(self, *args, **kwargs):
            trace, _, _ = tool.USAGE_CONTEXT.get()
            step = trace.step_context['step']
            key = (trace.run_id, step)
            counts[key] = counts.get(key, 0) + 1
            if step == 'ocr.photo.1.strip.2' and (not recover or counts[key] == 1):
                await asyncio.Future()
            return await super().chat(*args, **kwargs)

    monkeypatch.setattr(tool, 'MockProvider', HangingMock)
    monkeypatch.setattr(tool, 'OCR_DEADLINE_SECONDS', 1)
    monkeypatch.setattr(tool, 'OCR_RETRY_DEADLINE_SECONDS', 2)
    result = await tool.capture(tmp_path / 'deadline', live=False, jobs=2, reference_path=reference)
    assert result['capture']['ocr_deadline_seconds'] == 1
    assert result['capture']['ocr_retry_deadline_seconds'] == 2
    for case in result['cases'].values():
        assert case['deadline_retry'] == {'deadline_seconds': 2, 'accepted_strips': 1}
        if recover:
            assert case['status'] == 'ok'
        else:
            assert case['status'] == 'failed'
            assert case['failure']['reason_code'] == 'run_deadline_exceeded'
            assert case['model_calls'] == 3
            assert case['events'][-1]['type'] == 'failed'
    assert all(count == 1 for (_, step), count in counts.items() if step == 'ocr.photo.1.strip.1')




@pytest.mark.parametrize('finish', ['aborted', 'insufficient_system_resource'])
@pytest.mark.parametrize('exhausted', [False, True])
async def test_interrupted_join_never_freezes_partial_json(capture_tool, monkeypatch, tmp_path, finish, exhausted):
    from pipeline import runner

    tool, reference = capture_tool
    llm = SimpleNamespace(
        provider='openai', base_url='https://api.deepseek.com', model='deepseek-flash',
        timeout_s=30, token_param='max_tokens', max_output_tokens=65536, extra_body=None,
    )
    join_requests = []
    partial = 'Частичный ответ'

    async def completion(**kwargs):
        messages = kwargs['messages']
        mode = json.loads(messages[1]['content'][0]['text'])['mode']
        interrupted = False
        if mode == 'join_reading':
            join_requests.append(json.dumps(kwargs, sort_keys=True))
            interrupted = exhausted or len(join_requests) == 1
        text = partial if interrupted else 'Принятое чтение'
        message = SimpleNamespace(model_dump=lambda **_: {
            'role': 'assistant', 'content': json.dumps({'lines': [text]}),
        })
        return SimpleNamespace(
            choices=[SimpleNamespace(finish_reason=finish if interrupted else 'stop', message=message)],
            usage=SimpleNamespace(prompt_tokens=30, completion_tokens=60),
        )

    async def no_wait(*_args):
        pass

    monkeypatch.setattr(tool.research_budget, 'database', lambda: tmp_path / 'budget.db')
    provider = object.__new__(tool.Provider)
    provider.settings = llm
    provider.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=completion)),
                                      close=no_wait)
    monkeypatch.setattr(tool, 'Provider', lambda *_args, **_kwargs: provider)
    monkeypatch.setattr(tool, 'get_settings', lambda: SimpleNamespace(llm=llm, photo=tool.PhotoSettings()))
    monkeypatch.setattr(runner, 'backoff', no_wait)

    snapshot = await tool.capture(tmp_path / 'interruption', live=True, jobs=1, reference_path=reference,
                                  case_ids=['13.1.1'], max_model_calls=8, research_session='run')
    entry = snapshot['cases']['13.1.1']
    assert len(join_requests) == (runner.MAX_ATTEMPTS if exhausted else 2)
    assert len(set(join_requests)) == 1
    assert entry['model_calls'] == 3 + len(join_requests)
    assert snapshot['capture']['session_budget']['calls'] == entry['model_calls']
    assert entry['usage'][3]['finish_reason'] == finish
    assert all(record['output_limit'] == 65536 for record in entry['usage'])
    failures = [event for event in entry['events'] if event['type'] == 'model_failed']
    assert len(failures) == (runner.MAX_ATTEMPTS if exhausted else 1)
    assert all(event['data']['reason_code'] == 'provider_generation_interrupted' for event in failures)
    if exhausted:
        assert entry['status'] == 'failed' and 'lines' not in entry
        assert entry['failure']['reason_code'] == 'provider_generation_interrupted'
    else:
        assert entry['status'] == 'ok'
        assert entry['lines'] == [{'id': 'l1', 'text': 'Принятое чтение'}]
    assert partial not in json.dumps(entry, ensure_ascii=False)


async def test_live_requires_session_and_call_limit_before_loading_inputs(capture_tool, tmp_path):
    tool, _ = capture_tool
    with pytest.raises(tool.CaptureSelectionError, match='session'):
        await tool.capture(tmp_path / 'live', live=True, jobs=1, reference_path=tmp_path / 'missing')
    with pytest.raises(tool.CaptureSelectionError, match='max-model-calls'):
        await tool.capture(tmp_path / 'live', live=True, jobs=1, research_session='run')


async def test_live_meter_waits_for_inflight_calls_and_stops_before_transport(capture_tool, tmp_path):
    tool, _ = capture_tool
    provider = object.__new__(tool.Provider)
    provider.budget = tool.research_budget.Budget(tmp_path/'ledger.db', 'test')
    requests = []

    async def send():
        requests.append(1)
        await asyncio.sleep(.01)
        return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=5, completion_tokens=1))

    provider.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=send)))
    await asyncio.gather(*(provider._create_completion() for _ in range(8)))
    assert len(requests) == 8
    for _ in range(4):
        provider.budget.settle(provider.budget.reserve(), None)
    with pytest.raises(tool.ResearchLimitError):
        await provider._create_completion()
    assert len(requests) == 8


@pytest.mark.parametrize('storage_error', [False, True])
async def test_live_meter_keeps_reservation_after_cancellation(capture_tool, tmp_path, storage_error):
    tool, _ = capture_tool
    provider = object.__new__(tool.Provider)
    provider.budget = tool.research_budget.Budget(tmp_path/'ledger.db', 'test')

    if storage_error:
        def fail(*_):
            raise tool.sqlite3.OperationalError('unavailable')
        provider.budget.settle = fail

    async def interrupted():
        raise asyncio.CancelledError

    provider.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=interrupted)))
    with pytest.raises(asyncio.CancelledError):
        await provider._create_completion()
    summary = provider.budget.summary()
    assert summary['pending'] == int(storage_error) and summary['committed_usd'] == 0.84
