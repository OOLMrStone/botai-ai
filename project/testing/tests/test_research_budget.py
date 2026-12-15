"""Research calls share one durable, fail-closed budget per session."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace

import pytest


@pytest.fixture
def budget_module(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / 'tools'))
    import research_budget
    return research_budget


def test_settle_once_in_own_session_after_restart(budget_module, tmp_path):
    db = tmp_path / 'budget.db'
    ticket = budget_module.Budget(db, 'a').reserve()
    usage = SimpleNamespace(prompt_tokens=100_000, completion_tokens=20_000, reasoning_tokens=5_000,
                            completion_tokens_details=SimpleNamespace(reasoning_tokens=5_000))
    other = budget_module.Budget(db, 'b')
    with pytest.raises(ValueError):
        other.settle(ticket, usage)
    assert other.summary()['remaining_usd'] == 4
    budget = budget_module.Budget(db, 'a')
    assert budget.summary()['pending'] == 1
    budget.settle(ticket, usage)
    with pytest.raises(ValueError):
        budget.settle(ticket, None)
    assert budget_module.Budget(db, 'a').summary() == pytest.approx(
        dict(calls=1, pending=0, committed_usd=0.054, remaining_usd=3.946))


@pytest.mark.parametrize('usage', [
    None, SimpleNamespace(prompt_tokens=0),
    SimpleNamespace(prompt_tokens=50, completion_tokens=1, total_tokens=500),
    SimpleNamespace(prompt_tokens=50, completion_tokens=1,
                    completion_tokens_details=SimpleNamespace(reasoning_tokens=10_000)),
    SimpleNamespace(prompt_tokens=-1, completion_tokens=1),
    SimpleNamespace(prompt_tokens=1, completion_tokens=False),
    SimpleNamespace(prompt_tokens=1.5, completion_tokens=0),
])
def test_untrusted_usage_keeps_full_charge(budget_module, tmp_path, usage):
    budget = budget_module.Budget(tmp_path / 'budget.db', 'a')
    ticket = budget.reserve()
    budget.settle(ticket, usage)
    assert budget.summary()['committed_usd'] == pytest.approx(0.84)
    with pytest.raises(ValueError):
        budget.settle(ticket, SimpleNamespace(prompt_tokens=0, completion_tokens=0))


def test_concurrent_connections_cannot_reserve_a_fifth_call(budget_module, tmp_path):
    db = tmp_path / 'budget.db'
    start = Barrier(5)

    def reserve(_):
        start.wait(timeout=5)
        try:
            return budget_module.Budget(db, 'a').reserve()
        except budget_module.BudgetExceeded:
            return None

    with ThreadPoolExecutor(max_workers=5) as pool:
        tickets = list(pool.map(reserve, range(5)))
    assert tickets.count(None) == 1 and len(set(tickets)) == 5
    budget = budget_module.Budget(db, 'a')
    assert budget.summary() == pytest.approx(
        dict(calls=4, pending=4, committed_usd=3.36, remaining_usd=0.64))
    ticket = next(t for t in tickets if t is not None)
    budget.settle(ticket, SimpleNamespace(prompt_tokens=1_000, completion_tokens=1_000))
    budget.reserve()
    assert budget.summary()['committed_usd'] == pytest.approx(3.3615)
    with pytest.raises(budget_module.BudgetExceeded):
        budget.reserve()


@pytest.mark.parametrize('url, model, options', [
    (None, 'deepseek-flash', {}),
    ('https://proxy.invalid', 'deepseek-flash', {}),
    ('https://api.deepseek.com', 'other-model', {}),
    ('https://api.deepseek.com', 'deepseek-flash', {'n': 2}),
])
def test_unpriced_request_is_blocked(budget_module, url, model, options):
    with pytest.raises(ValueError):
        budget_module.validate_flash(SimpleNamespace(base_url=url, model=model, extra_body=options))


async def test_stale_reservation_never_released_by_timeout(budget_module, tmp_path):
    budget = budget_module.Budget(tmp_path/'ledger.db', 'test')
    for _ in range(4):
        budget.reserve()
    with pytest.raises(budget_module.InFlight):
        await budget.acquire(wait_seconds=0)
    with closing(sqlite3.connect(budget.path)) as db, db:
        db.execute("UPDATE calls SET created_at=datetime('now', '-400 seconds')")
    with pytest.raises(budget_module.BudgetExceeded) as stopped:
        budget.reserve()
    assert not isinstance(stopped.value, budget_module.InFlight)
    assert budget.summary()['pending'] == 4


def test_unexpected_usage_blocks_future_calls(budget_module, tmp_path):
    budget = budget_module.Budget(tmp_path/'ledger.db', 'test')
    with pytest.raises(budget_module.BudgetExceeded):
        budget.settle(budget.reserve(), SimpleNamespace(prompt_tokens=1, completion_tokens=1_000_000))
    with pytest.raises(budget_module.BudgetExceeded):
        budget.reserve()
    assert budget.summary()['remaining_usd'] == 0
