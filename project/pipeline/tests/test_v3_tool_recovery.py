from pipeline.tests.fixtures import run_frozen_pipeline, freeze, layout_for
"""Recover bounded tool mistakes without opening gates or replaying the grading job."""
import json
from io import BytesIO
from uuid import uuid4

import pytest
from PIL import Image

from pipeline.common.helpers.system.errors import LLMResponseFormatError, LLMTimeoutError
from pipeline import runner as v3_service
from pipeline.common.helpers.images.safe import SafeImage
from pipeline.common.helpers.system.observability import RunStore, Trace
from pipeline.state import Pipeline
from pipeline.tests.test_contract_pipeline import task


@pytest.mark.parametrize('raw', ['{"line":}', '{"line":"a","line":"b"}', '[]'])
async def test_malformed_arguments_get_one_repair_before_any_action(raw):
    p = Pipeline(task(), ['image-1'])

    class Provider(v3_service.MockProvider):
        injected = False

        async def chat(self, messages, tools=None, **kwargs):
            if not self.injected:
                self.injected = True
                reply = v3_service.tool_call('reject_submission', {}, 99)
                reply['tool_calls'][0]['function']['arguments'] = raw
                return reply
            if not self.calls:
                assert p.stage == 0 and not p.accepted_results
                assert json.loads(messages[-1]['content'])['errors'] == ['invalid_tool_arguments']
                assert kwargs['think'] is False
            return await super().chat(messages, tools, **kwargs)

    provider = Provider()
    assert json.loads(await run_frozen_pipeline(p, provider))['is_graded'] is True
    assert provider.calls == 3


async def test_repeated_malformed_arguments_stop_after_one_repair():
    class Provider:
        calls = 0

        async def chat(self, *args, **kwargs):
            self.calls += 1
            reply = v3_service.tool_call('reject_submission', {}, self.calls)
            reply['tool_calls'][0]['function']['arguments'] = '{"path":}'
            return reply

    p = Pipeline(task(), ['image-1'])
    provider = Provider()
    with pytest.raises(LLMResponseFormatError):
        await run_frozen_pipeline(p, provider)
    assert provider.calls == 2
    assert p.stage == 0 and not p.accepted_results


@pytest.mark.parametrize('name,arguments', [
    ('reject_submission', {'reason': 'unknown'}),
    ('reject_submission', {'reason': False}),
    ('reject_submission', {'reason': 'unknown'}),
])
@pytest.mark.parametrize('first_response_invalid', [False, True])
async def test_invalid_tool_arguments_share_stage_retry_limit(name, arguments, first_response_invalid):
    class Provider:
        calls = 0

        async def chat(self, *args, **kwargs):
            self.calls += 1
            if first_response_invalid and self.calls == 1:
                return {'role': 'assistant', 'content': '{}'}
            return v3_service.tool_call(name, arguments, self.calls)

    p = Pipeline(task(), ['image-1'])
    provider = Provider()
    with pytest.raises(LLMResponseFormatError) as failure:
        await run_frozen_pipeline(p, provider)
    assert provider.calls == 4
    assert failure.value.details['exhausted'] is True
    assert p.stage == 0 and not p.accepted_results


async def test_invalid_tool_arguments_can_be_corrected_without_restarting_stage():
    class Provider(v3_service.MockProvider):
        invalid_sent = False

        async def chat(self, messages, tools=None, **kwargs):
            if not self.invalid_sent:
                self.invalid_sent = True
                return v3_service.tool_call('reject_submission', {
                    'reason': 'unknown'}, 99)
            if not self.calls:
                assert messages[-1]['role'] == 'tool'
                assert json.loads(messages[-1]['content'])['accepted'] is False
                assert p.stage == 0 and not p.accepted_results
            return await super().chat(messages, tools, **kwargs)

    p = Pipeline(task(), ['image-1'])
    provider = Provider()
    assert json.loads(await run_frozen_pipeline(p, provider))['is_graded'] is True
    assert provider.calls == 3


async def test_protocol_repair_shares_budget_with_network_arguments_and_response(monkeypatch):
    async def no_delay(_):
        pass
    monkeypatch.setattr(v3_service, 'backoff', no_delay)

    class Provider:
        calls = 0

        async def chat(self, *args, **kwargs):
            self.calls += 1
            if self.calls == 1:
                reply = v3_service.tool_call('reject_submission', {}, 1)
                reply['tool_calls'][0]['function']['arguments'] = '{"line":}'
                return reply
            if self.calls == 2:
                raise LLMTimeoutError('Synthetic timeout', retryable=True)
            if self.calls == 4:
                return {'role': 'assistant', 'content': '{}'}
            return v3_service.tool_call('reject_submission', {
                'reason': 'unknown'}, self.calls)

    p = Pipeline(task(), ['image-1'])
    provider = Provider()
    with pytest.raises(LLMResponseFormatError) as failure:
        await run_frozen_pipeline(p, provider)
    assert provider.calls == 4
    assert failure.value.details['exhausted'] is True
    assert p.stage == 0 and not p.accepted_results


def test_outer_argument_whitespace_is_valid_without_rewriting_content():
    reply = v3_service.tool_call('write_file', {'path': 'ocr_result.json', 'content': ' \n{}\t'}, 1)
    reply['tool_calls'][0]['function']['arguments'] = ' \n' + reply['tool_calls'][0]['function']['arguments'] + '\t'
    assert v3_service.call_from(reply, {'write_file'})[2]['content'] == ' \n{}\t'


async def test_reader_can_repair_malformed_json_without_a_vote_or_extra_read_access():
    class Reader:
        calls = 0
        async def chat(self, messages, tools=None, **kwargs):
            self.calls += 1
            assert tools is None
            if self.calls == 1:return {'role':'assistant','content':'{"reading":}'}
            assert json.loads(messages[-1]['content'])['accepted'] is False
            return {'role':'assistant','content':'{"reading":"7"}'}
    p = Pipeline(task(), ['image-1']);reader = Reader()
    assert await v3_service.independent_reading(reader, p, [], 'x=⟪ФРАГМЕНТ⟫') == '7'
    assert reader.calls == 2 and p._cursor == 0 and not p.accepted_results


@pytest.mark.parametrize('arguments', [
    {'image_id': 'image-1', 'bbox': {'x': .1, 'y': .1, 'width': .5, 'height': .5}},
    {'image_id': 'image-1', 'bbox': {'x': .9, 'y': .1, 'width': .5, 'height': .5}},
])
async def test_crop_tool_is_closed_before_any_action_or_repair(arguments):
    p = Pipeline(task(), ['image-1'], figures_enabled=True)

    class Provider:
        calls = 0

        async def chat(self, messages, tools=None, **kwargs):
            self.calls += 1
            assert 'crop_figure' not in {item['function']['name'] for item in tools}
            return v3_service.tool_call('crop_figure', arguments, self.calls)

    provider = Provider()
    with pytest.raises(LLMResponseFormatError):
        await run_frozen_pipeline(p, provider)
    assert provider.calls == 1
    assert p.stage == 0 and not p._artifacts and not p.accepted_results


async def test_malformed_closed_tool_cannot_trigger_repair_or_advance_permissions():
    class Provider:
        calls = 0

        async def chat(self, *args, **kwargs):
            self.calls += 1
            reply = v3_service.tool_call('write_file', {}, self.calls)
            reply['tool_calls'][0]['function']['arguments'] = '{"path":}'
            return reply

    p = Pipeline(task(), ['image-1'])
    provider = Provider()
    with pytest.raises(LLMResponseFormatError):
        await run_frozen_pipeline(p, provider)
    assert provider.calls == 1 and p.stage == 0 and not p.accepted_results
