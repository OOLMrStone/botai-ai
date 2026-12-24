"""Contract checks for a single optional post-grade call."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from types import SimpleNamespace
from pipeline.runner import ModelTurnBudget
from pipeline.locations import locate_steps, parse_locations
from pipeline.tests.test_v3_strip_reading import photo
from pipeline.locations import attach_navigation, fill_missing

LINES = {'1': ['first'], '2': ['second']}


@pytest.mark.parametrize('bad', [
    [], [[0, 0, 0, 5, 5]], [[3, 0, 0, 5, 5]], [[True, 0, 0, 5, 5]],
    [[1, -1, 0, 3, 5]], [[1, 0, 4, 5, 4]], [[1, 0, 0, 1001, 4]],
    [[1, 0, None, 2, 4]], [[1, 0.1, 1, 2, 3]], [[1, 0, 0, 2, 3]] * 33,
    [[2, 0, 0, 5, 5], [1, 0, 0, 5, 5]],
])
def test_bad_locations_cannot_displace_valid_neighbors(bad):
    response = {'content': json.dumps({'1': bad, '2': [[2, 10, 0, 1000, 52]]})}
    assert parse_locations(response, LINES, 2) == [[], [{'page':2,'bbox':[10,0,1000,52],'kind':'text'}]]


async def test_one_call_multiple_regions_and_pages():
    provider = AsyncMock(supports_json_schema=True)
    provider.chat.return_value = {'content': '{"1":[[1,0,0,12,16],[2,50,5,320,350]],"2":[[2,0,5,65,58]]}'}
    images = [photo()] * 2
    rows = await locate_steps(provider, images, [{'lines': v} for v in LINES.values()])
    assert [len(row) for row in rows] == [2,1]
    provider.chat.assert_awaited_once()
    args, kw = provider.chat.await_args
    text, *pages = args[0][1]['content']
    assert json.loads(text['text']) == LINES and len(pages) == 2
    assert all(p['image_url']['url'].startswith('data:image/png;') for p in pages)
    assert kw['think'] is False
    schema = kw['response_schema']
    assert schema['required'] == ['1','2'] and not schema['additionalProperties']
    regions = schema['properties']['1']
    assert regions['minItems'] == 1
    assert regions['items']['prefixItems'][0] == {'type':'integer','minimum':1,'maximum':2}
    assert regions['items']['items']['maximum'] == 1000


async def test_navigation_cancellation_propagates():
    provider = AsyncMock(supports_json_schema=False)
    provider.chat.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await locate_steps(provider, [photo()], [{'lines':['a']}])


@pytest.mark.parametrize('remaining', [True,False])
async def test_recover_by_frozen_position_without_another_call(remaining):
    budget = ModelTurnBudget(int(remaining))
    provider = AsyncMock()
    trace = SimpleNamespace(emit=lambda *args: None, deadline=0 if remaining else None)
    reading = [{'text':'a','region':[1,1,y,90,y+4]} for y in (1,9,20)]
    steps = [{'lines':['a','a']}, {'lines':['a']}]
    await attach_navigation(provider,trace,[photo()],steps,reading,budget)
    provider.chat.assert_not_called()
    assert [[r['bbox'][1] for r in group] for group in trace.navigation] == [[1,9],[20]]
    assert fill_missing([],steps,reading[:-1],1) == [[],[]]


def test_recovery_never_reuses_a_neighbor_box():
    steps = [{'lines':['a']}, {'lines':['b']}]
    reading = [{'text':line,'region':[1,1,1,92,92]} for line in 'ab']
    valid = [{'page':1,'bbox':[1,1,92,92],'kind':'text'}]
    assert fill_missing([[],valid],steps,reading,1) == [[],valid]
    assert fill_missing([],steps,reading,1) == [[],[]]
