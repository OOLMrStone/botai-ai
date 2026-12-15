"""Local USD reservations for research. No prompts, keys, or student data in SQLite."""
import asyncio
from contextlib import closing
from pathlib import Path
import re
import sqlite3
import subprocess

# https://api-docs.deepseek.com/quick_start/pricing/ (2026-12-16)
# Direct Flash, peak cache miss $0.30/M input + $1.20/M output incl. reasoning.
# Integer nano-USD. Pad both context (1M) and output (384K), even though they overlap.
USD = 1_000_000_000
LIMIT = 4 * USD
RESERVE = 1_100_000 * 300 + 425_000 * 1200
FLASH = {'deepseek-flash', 'deepseek-v4-flash', 'deepseek-v4-flash-vision-exp'}


class BudgetExceeded(Exception):
    pass


class InFlight(BudgetExceeded):
    pass


def database():
    root = subprocess.check_output(
        ['git', 'rev-parse', '--path-format=absolute', '--git-common-dir'],
        cwd=Path(__file__).resolve().parent, text=True).strip()
    return Path(root) / 'botai-research.sqlite3'


def validate_flash(settings):
    if ((settings.base_url or '').rstrip('/') not in ('https://api.deepseek.com', 'https://api.deepseek.com/v1')
            or settings.model not in FLASH or set(settings.extra_body or {}) - {'thinking', 'reasoning_effort'}):
        raise ValueError('Research pricing only supports direct DeepSeek Flash with standard options')


class Budget:
    def __init__(self, path, session):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}', session):
            raise ValueError('Invalid research session')
        self.path, self.session = path, session
        with closing(sqlite3.connect(path)) as db:
            db.execute('''CREATE TABLE IF NOT EXISTS calls (
                id INTEGER PRIMARY KEY, session TEXT NOT NULL, cost INTEGER NOT NULL,
                status TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP)''')

    def reserve(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            used, pending, violated = db.execute("""SELECT coalesce(sum(cost),0),
                count(*) FILTER(WHERE status='pending' AND created_at >= datetime('now','-365 seconds')),
                count(*) FILTER(WHERE status='unexpected')
                FROM calls WHERE session=?""",
                (self.session,)).fetchone()
            if violated:
                raise BudgetExceeded('Unverified rates, further charges disabled')
            if used + RESERVE > LIMIT:
                if pending and used - pending * RESERVE + RESERVE <= LIMIT:
                    raise InFlight('Another worker holds a reservation')
                raise BudgetExceeded('Not enough remaining USD to reserve the next call')
            return db.execute("INSERT INTO calls(session,cost,status) VALUES (?,?,'pending')",
                              (self.session, RESERVE)).lastrowid

    async def acquire(self, wait_seconds=365):
        # Do not convert temporary contention into a failed OCR case.
        deadline = asyncio.get_running_loop().time() + wait_seconds
        while True:
            try:
                return self.reserve()
            except InFlight:
                if asyncio.get_running_loop().time() >= deadline:
                    raise
                await asyncio.sleep(.1)

    def settle(self, ticket, usage):
        inp = getattr(usage, 'prompt_tokens', None)
        out = getattr(usage, 'completion_tokens', None)
        cost, status = RESERVE, 'unknown'
        total = getattr(usage, 'total_tokens', None)
        reasoning = getattr(getattr(usage, 'completion_tokens_details', None), 'reasoning_tokens', None)
        if (type(inp) is int and type(out) is int and inp > 0 and out >= 0
                and (total is None or (type(total) is int and total == inp + out))
                and (reasoning is None or (type(reasoning) is int and 0 <= reasoning <= out))):
            cost, status = inp * 300 + out * 1200, 'estimated'
            if cost > RESERVE:
                cost, status = RESERVE, 'unexpected'
        with closing(sqlite3.connect(self.path)) as db, db:
            updated = db.execute("""UPDATE calls SET cost=?, status=?
                WHERE id=? AND session=? AND status='pending'""", (cost, status, ticket, self.session))
            if updated.rowcount != 1:
                raise ValueError('Unknown or already settled reservation')
        if status == 'unexpected':
            raise BudgetExceeded('Provider usage exceeds the rate assumptions')

    def summary(self):
        with closing(sqlite3.connect(self.path)) as db:
            calls, pending, used, violated = db.execute("""SELECT count(*), count(*) FILTER(WHERE status='pending'),
                coalesce(sum(cost),0), count(*) FILTER(WHERE status='unexpected') FROM calls WHERE session=?""", (self.session,)).fetchone()
        return dict(calls=calls, pending=pending, committed_usd=used/USD,
                    remaining_usd=0 if violated else max(0, LIMIT-used)/USD)


if __name__ == '__main__':
    import argparse
    import json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('session')
    print(json.dumps(Budget(database(), parser.parse_args().session).summary(), indent=2))
