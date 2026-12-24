"""Completion causes survive console logging and safe v2 events, without model text."""
import logging
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from pipeline.common.helpers.system.errors import LLMResponseFormatError
from pipeline.common.helpers.system.logging import ConsoleFormatter
from pipeline.common.helpers.system.observability import RunStore
from pipeline.common.helpers.system.provider import Provider, log_usage
from pipeline.common.helpers.system.observed_provider import ObservedProvider


@pytest.mark.parametrize('operation,limit', [('chat', 16000), ('chat_override', 32000), ('transcribe', 8000)])
@pytest.mark.parametrize('finish,cause', [('length', 'provider_output_truncated'),
                                       (None, 'provider_empty_choices')])
async def test_completion_failure_preserves_specific_cause_in_safe_events(caplog, operation, limit, finish, cause):
    completion = NS(choices=[NS(finish_reason=finish, message='private model text')] if finish else [],
                    usage=NS(prompt_tokens=42, completion_tokens=limit,
                             completion_tokens_details=NS(reasoning_tokens=limit-1)))
    provider = object.__new__(Provider)
    provider.settings = NS(model='test-model', max_output_tokens=16000, extra_body=None)
    create = AsyncMock(return_value=completion)
    provider.client = NS(chat=NS(completions=NS(create=create)))
    trace = RunStore().start(str(uuid4()), provider_mode='mock')
    observed = ObservedProvider(provider, trace, 'analysis')
    with caplog.at_level(logging.INFO, logger='pipeline.common.helpers.system.provider'):
        with pytest.raises(LLMResponseFormatError) as error:
            if operation.startswith('chat'):
                budget = {'max_output_tokens': limit} if operation == 'chat_override' else {}
                await observed.chat([{'role': 'user', 'content': 'private prompt'}], **budget)
            else:
                await observed.transcribe('private prompt')
    assert error.value.code == 'llm_bad_response'
    assert error.value.details == {'provider_failure': cause, 'output_limit': limit}
    assert create.await_count == 1
    assert create.call_args.kwargs['max_tokens'] == limit
    assert provider.settings.max_output_tokens == 16000
    event = trace.store.events(trace.run_id)['items'][-1]
    assert event['type'] == 'model_failed' and event['data']['error_code'] == cause
    record = next(r for r in caplog.records if r.name == 'pipeline.common.helpers.system.provider')
    record.request_id = 'test-request'
    text = ConsoleFormatter().format(record)
    assert f'finish_reason={finish or "missing_choices"}' in text
    assert f'output_limit={limit}' in text
    assert 'private' not in text and 'private' not in str(event)


@pytest.mark.parametrize('finish', ['private upstream value', {'private': 'value'}])
def test_usage_logging_does_not_accept_arbitrary_provider_strings(caplog, finish):
    completion = NS(choices=[NS(finish_reason=finish)],
                    usage=NS(prompt_tokens='private secret', completion_tokens=True,
                             completion_tokens_details=NS(reasoning_tokens=-1)))
    with caplog.at_level(logging.INFO, logger='pipeline.common.helpers.system.provider'):
        log_usage('reader', completion, 0, output_limit=8000)
    record = caplog.records[-1]
    assert record.finish_reason == 'other'
    assert record.prompt_tokens is record.completion_tokens is record.reasoning_tokens is None
    assert 'private' not in caplog.text


@pytest.mark.parametrize('operation', ['chat', 'transcribe'])
@pytest.mark.parametrize('failure,expected_type,retryable,cause', [
    ('timeout', 'LLMTimeoutError', True, 'provider_timeout'),
    ('connection', 'LLMError', True, 'provider_connection_error'),
    ('rate_limit', 'LLMRateLimitError', True, 'provider_rate_limit'),
    (429, 'LLMRateLimitError', True, 'provider_rate_limit'),
    (500, 'LLMError', True, 'provider_unavailable'),
    (503, 'LLMError', True, 'provider_unavailable'),
    (401, 'LLMConfigError', False, 'provider_authentication'),
    (403, 'LLMConfigError', False, 'provider_authentication'),
    (400, 'LLMBadRequestError', False, 'provider_bad_request'),
    (402, 'LLMBadRequestError', False, 'provider_bad_request'),
    (422, 'LLMBadRequestError', False, 'provider_bad_request'),
    ('unknown', 'LLMError', True, 'provider_error'),
])
async def test_upstream_failures_are_classified_without_exposing_private_payload(
        operation, failure, expected_type, retryable, cause):
    import httpx
    from openai import APIError, APIConnectionError, APIStatusError, APITimeoutError, RateLimitError
    from pipeline.common.helpers.system.errors import ServiceError

    request = httpx.Request('POST', 'https://provider.invalid/private-key',
                            headers={'Authorization': 'Bearer private-key'})
    if failure == 'timeout':
        upstream = APITimeoutError(request=request)
    elif failure == 'connection':
        upstream = APIConnectionError(message='private provider body', request=request)
    elif failure == 'unknown':
        upstream = APIError('private provider body', request=request, body={'secret': 'private-key'})
    else:
        status = 429 if failure == 'rate_limit' else failure
        response = httpx.Response(status, request=request)
        error_type = RateLimitError if failure == 'rate_limit' else APIStatusError
        upstream = error_type('private provider body', response=response, body={'secret': 'private-key'})
    create = AsyncMock(side_effect=upstream)
    provider = object.__new__(Provider)
    provider.settings = NS(model='test-model', max_output_tokens=16000, extra_body=None)
    provider.client = NS(chat=NS(completions=NS(create=create)))
    with pytest.raises(ServiceError) as caught:
        if operation == 'chat':
            await provider.chat([{'role': 'user', 'content': 'private prompt'}])
        else:
            await provider.transcribe('private prompt')
    error = caught.value
    assert type(error).__name__ == expected_type
    assert error.retryable is retryable
    assert error.details == {'provider_failure': cause}
    assert create.await_count == 1  # The adapter never repeats a model dispatch itself.
    assert 'private' not in str(error.to_payload())
    assert error.__suppress_context__ is True


async def test_deepseek_thinking_keeps_protocol_state_without_mutating_history():
    messages=[{'role':'user','content':'input'}, {'role':'assistant','tool_calls':[]},
              {'role':'assistant','content':'draft','reasoning_content':'PRIVATE REASONING'}]
    create=AsyncMock(return_value=NS(choices=[NS(finish_reason='tool_calls',message=NS(model_dump=lambda **kw:{}))],usage=None))
    provider=object.__new__(Provider)
    provider.settings=NS(model='test-model',max_output_tokens=16000,extra_body=None,base_url='https://api.deepseek.com/v1')
    provider.client=NS(chat=NS(completions=NS(create=create)))
    await provider.chat(messages,tools=[{'type':'function'}])
    assert create.call_args.kwargs['messages'][1]['reasoning_content']==''
    assert create.call_args.kwargs['messages'][2]['reasoning_content']=='PRIVATE REASONING'
    assert 'reasoning_content' not in messages[1]
    assert create.call_args.kwargs['extra_body']['thinking']['type']=='enabled'
    await provider.chat(messages,tools=[{'type':'function'}],think=False,tool_choice='required')
    assert create.call_args.kwargs['extra_body']['thinking']['type']=='disabled'
    assert 'reasoning_content' not in create.call_args.kwargs['messages'][2]
    assert messages[2]['reasoning_content']=='PRIVATE REASONING'
    assert create.call_args.kwargs['tool_choice']=='required'


@pytest.mark.parametrize('operation', ['chat', 'transcribe'])
@pytest.mark.parametrize('configured', [None, {'thinking': {'type': 'disabled'}, 'custom': 'value'}])
async def test_deepseek_uses_requested_reasoning_without_mutating_settings(operation, configured):
    from copy import deepcopy
    original=deepcopy(configured)
    create=AsyncMock(return_value=NS(choices=[NS(finish_reason='stop',message=NS(
        content='answer',model_dump=lambda **kw:{'content':'answer'}))],usage=None))
    provider=object.__new__(Provider)
    provider.settings=NS(model='test-model',max_output_tokens=16000,extra_body=configured,
                         base_url='https://api.deepseek.com/v1')
    provider.client=NS(chat=NS(completions=NS(create=create)))
    if operation=='chat':await provider.chat([{'role':'user','content':'input'}],think=False)
    else:await provider.transcribe('input')
    assert create.call_args.kwargs['extra_body']=={**(original or {}),'thinking':{'type':'disabled' if operation=='chat' else 'enabled'}}
    assert configured==original
    assert create.call_args.kwargs['max_tokens']==(16000 if operation=='chat' else 8000)
    assert create.await_count==1


@pytest.mark.parametrize('operation', ['chat', 'transcribe'])
@pytest.mark.parametrize('base_url', ['https://provider.invalid/v1', 'https://api.deepseek.com.invalid/v1'])
async def test_unknown_provider_never_receives_injected_deepseek_parameters(operation, base_url):
    create=AsyncMock(return_value=NS(choices=[NS(finish_reason='stop',message=NS(
        content='answer',model_dump=lambda **kw:{'content':'answer'}))],usage=None))
    provider=object.__new__(Provider)
    provider.settings=NS(model='test-model',max_output_tokens=16000,extra_body={'custom':'value'},
                         base_url=base_url)
    provider.client=NS(chat=NS(completions=NS(create=create)))
    if operation=='chat':await provider.chat([{'role':'user','content':'input'}],think=False)
    else:await provider.transcribe('input')
    assert create.call_args.kwargs['extra_body']=={'custom':'value'}
    assert create.await_count==1


async def test_parallel_readers_have_distinct_attempt_contexts_without_changing_join():
    import asyncio
    import json
    from pipeline.runner import resolve_reading
    from pipeline.state import Pipeline
    from pipeline.tests.test_runtime_migration import task

    calls = 0
    gate = asyncio.Event()
    class Reader:
        async def chat(self, messages, tools=None, **kwargs):
            nonlocal calls
            calls += 1
            number = calls
            if calls == 3:
                gate.set()
            await gate.wait()
            if number == 1:
                return {'content': '{}'}  # Only this reader retries its format.
            return {'content': '{"reading":"7"}'}

    trace = RunStore().start(str(uuid4()), provider_mode='mock')
    join = {'phase': 'ocr', 'step': 'ocr.join', 'attempt': 3, 'max_attempts': 4}
    trace.step_context = join.copy()
    p = Pipeline(task(), []); p.prepare_stage()
    votes = await resolve_reading(ObservedProvider(Reader(), trace, 'ocr'), p, [],
                                 {'lines': ['$x=[неразборчиво]$']}, trace=trace)
    assert votes == {(0, 0): ['7', '7', '7']}
    assert trace.step_context == join
    events = trace.store.events(trace.run_id)['items']
    started = [e['data'] for e in events if e['type'] == 'model_started']
    assert [(e['step'], e['attempt']) for e in started] == [
        ('ocr.resolve.line.1.fragment.1.reader.1', 1),
        ('ocr.resolve.line.1.fragment.1.reader.2', 1),
        ('ocr.resolve.line.1.fragment.1.reader.3', 1),
        ('ocr.resolve.line.1.fragment.1.reader.1', 2),
    ]
    finished = [e['data'] for e in events if e['type'] == 'model_completed']
    assert {(e['call_id'], e['step'], e['attempt']) for e in started} == {
        (e['call_id'], e['step'], e['attempt']) for e in finished}
    assert 'reading' not in json.dumps(events)


async def test_reader_failure_and_sibling_cancellation_keep_reader_identity():
    import asyncio
    from pipeline.runner import resolve_reading
    from pipeline.state import Pipeline
    from pipeline.tests.fixtures import task
    from pipeline.common.helpers.system.errors import LLMConfigError

    gate = asyncio.Event()
    calls = 0
    class Reader:
        async def chat(self, *args, **kwargs):
            nonlocal calls
            calls += 1
            number = calls
            if number == 3:
                gate.set()
            await gate.wait()
            if number == 1:
                raise LLMConfigError('Provider refused the call')
            await asyncio.Event().wait()

    trace = RunStore().start(str(uuid4()), provider_mode='mock')
    trace.step_context = {'phase': 'ocr', 'step': 'ocr.join', 'attempt': 1, 'max_attempts': 4}
    p = Pipeline(task(), []); p.prepare_stage()
    with pytest.raises(LLMConfigError) as caught:
        await resolve_reading(ObservedProvider(Reader(), trace, 'ocr'), p, [],
                              {'lines': ['$x=[неразборчиво]$']}, trace=trace)
    assert caught.value.details['step'] == 'ocr.resolve.line.1.fragment.1.reader.1'
    failed = [e['data'] for e in trace.store.events(trace.run_id)['items'] if e['type'] == 'model_failed']
    assert {e['step'] for e in failed} == {
        f'ocr.resolve.line.1.fragment.1.reader.{i}' for i in range(1, 4)}
    assert all(e['attempt'] == 1 for e in failed)
    assert trace.step_context['step'] == 'ocr.join'
    assert p.reading_lines is None


async def test_deepinfra_navigation_sends_strict_schema_and_disables_thinking():
    from pipeline.locations import _region_schema
    create = AsyncMock(return_value=NS(choices=[NS(finish_reason='stop', message=NS(
        model_dump=lambda **kw: {'content': '{}'}))], usage=None))
    provider = object.__new__(Provider)
    provider.settings = NS(model='deepseek-ai/DeepSeek-V4-Flash', max_output_tokens=16000,
                           extra_body=None, base_url='https://api.deepinfra.com/v1/openai')
    provider.client = NS(chat=NS(completions=NS(create=create)))
    schema = _region_schema(['1'], 2)
    assert provider.supports_json_schema
    await provider.chat([], think=False, response_schema=schema, max_output_tokens=2500)
    args = create.call_args.kwargs
    assert args['response_format'] == {'type':'json_schema', 'json_schema':{
        'name':'regions', 'strict':True, 'schema':schema}}
    assert args['extra_body']['thinking']['type'] == 'disabled'
    assert args['max_tokens'] == 2500
