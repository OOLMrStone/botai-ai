"""Recover bounded tool mistakes without opening gates or replaying the grading job."""
import json
from io import BytesIO
from uuid import uuid4

import pytest
from PIL import Image

from app.core.errors import LLMResponseFormatError
from app.grading import v3_service
from app.grading.images import SafeImage
from app.grading.observability import RunStore, Trace
from app.grading.pipeline import Pipeline
from tests.test_contract_pipeline import task


@pytest.mark.parametrize('raw', ['{"line":}', '{"line":"a","line":"b"}', '[]'])
async def test_malformed_arguments_get_one_repair_before_any_action(raw):
    p = Pipeline(task(), ['image-1'])

    class Provider(v3_service.MockProvider):
        injected = False

        async def chat(self, messages, tools=None, **kwargs):
            if not self.injected:
                self.injected = True
                reply = v3_service.tool_call('resolve_ambiguity', {}, 99)
                reply['tool_calls'][0]['function']['arguments'] = raw
                return reply
            if not self.calls:
                assert p.stage == 0 and not p.accepted_results
                assert json.loads(messages[-1]['content'])['errors'] == ['invalid_tool_arguments']
                assert kwargs['think'] is False
            return await super().chat(messages, tools, **kwargs)

    provider = Provider()
    assert json.loads(await v3_service.run_pipeline(p, [], provider))['is_graded'] is True
    assert provider.calls == 3


async def test_repeated_malformed_arguments_stop_after_one_repair():
    class Provider:
        calls = 0

        async def chat(self, *args, **kwargs):
            self.calls += 1
            reply = v3_service.tool_call('resolve_ambiguity', {}, self.calls)
            reply['tool_calls'][0]['function']['arguments'] = '{"path":}'
            return reply

    p = Pipeline(task(), ['image-1'])
    provider = Provider()
    with pytest.raises(LLMResponseFormatError):
        await v3_service.run_pipeline(p, [], provider)
    assert provider.calls == 2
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


async def test_crop_validation_returns_tool_error_and_can_be_repaired():
    image_id = str(uuid4())
    output = BytesIO()
    Image.new('RGB', (32, 32), 'white').save(output, 'JPEG')
    image = SafeImage(output.getvalue())
    p = Pipeline(task(), [image_id], figures_enabled=True)
    store = RunStore()
    run = str(uuid4())
    store.start(run, provider_mode='mock')
    trace = Trace(store, run)
    trace.solution_image_ids = [image_id]

    class Provider(v3_service.MockProvider):
        crops = 0

        async def chat(self, messages, tools=None, **kwargs):
            if any(t['function']['name']=='crop_figure' for t in (tools or [])) and self.crops < 2:
                self.crops += 1
                if self.crops == 2:
                    assert json.loads(messages[-1]['content'])['accepted'] is False
                    assert p.stage == 0 and not p.accepted_results and not p._artifacts
                return v3_service.tool_call('crop_figure', dict(image_id=image_id,
                    bbox=dict(x=.9 if self.crops == 1 else .1, y=.1, width=.5, height=.5)), 90+self.crops)
            return await super().chat(messages, tools, **kwargs)

    provider = Provider()
    result = json.loads(await v3_service.run_pipeline(p, [image], provider, trace=trace))
    assert result['is_graded'] is True
    assert provider.crops == 2 and len(p._artifacts) == 1
    assert result['artifacts'] == []  # The repaired crop was not selected by OCR.


async def test_bad_crop_does_not_escape_global_turn_budget():
    image_id = str(uuid4())
    p = Pipeline(task(), [image_id], figures_enabled=True)

    class Provider(v3_service.MockProvider):
        crops = 0

        async def chat(self, messages, tools=None, **kwargs):
            if any(t['function']['name']=='crop_figure' for t in (tools or [])):
                self.crops += 1
                return v3_service.tool_call('crop_figure', dict(image_id=image_id,
                    bbox=dict(x=.9, y=.1, width=.5, height=.5)), 90+self.crops)
            return await super().chat(messages, tools, **kwargs)

    from tests.test_v3_strip_reading import photo
    provider = Provider()
    with pytest.raises(LLMResponseFormatError, match='допустимое число'):
        await v3_service.run_pipeline(p, [photo()], provider, max_turns=6)
    assert provider.crops == 2 and not p._artifacts and not p.accepted_results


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
        await v3_service.run_pipeline(p, [], provider)
    assert provider.calls == 1 and p.stage == 0 and not p.accepted_results
