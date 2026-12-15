#!/usr/bin/env python3
"""Capture the current OCR pipeline on the approved FIPI 2026 task-14 photos."""

import argparse
import asyncio
from contextlib import suppress
from contextvars import ContextVar
from hashlib import sha256
import json
import logging
import re
import sqlite3
from pathlib import Path
import subprocess
import sys
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

import research_budget
from evaluate_ocr14 import REFERENCES, load

PROJECT = REFERENCES.parents[4]
sys.path.insert(0, str(PROJECT))

from api.config import PhotoSettings, get_settings
from pipeline.common.helpers.images.safe import sanitize
from pipeline.common.helpers.images.transforms import STRIPS
from pipeline.common.helpers.system.errors import LLMResponseFormatError, ServiceError, ValidationError
from pipeline.common.helpers.system.mock_provider import MockProvider
from pipeline.common.helpers.system.observability import RunStore
from pipeline.common.helpers.system.observed_provider import ObservedProvider
from pipeline.common.helpers.system.provider import Provider as BaseProvider
from pipeline.common.helpers.validation.diagnostics import classify
from pipeline.runner import ModelTurnBudget, read_ocr_photos
from pipeline.state import Pipeline

TASK = {'task_number': 14, 'max_score': 2, 'statement': '', 'reference_answer': None, 'reference_solution': None}
OCR_DEADLINE_SECONDS = 720
OCR_RETRY_DEADLINE_SECONDS = 1200
CASE_ID = re.compile(r'13\.[0-9]+\.[0-9]+')
USAGE_CONTEXT = ContextVar('ocr14_usage', default=None)
USAGE_KEYS = ('response_model', 'system_fingerprint', 'finish_reason', 'prompt_tokens',
              'completion_tokens', 'reasoning_tokens', 'output_limit', 'duration_ms')
REQUEST_KEYS = {'model', 'messages', 'response_format', 'tools', 'tool_choice', 'parallel_tool_calls',
                'max_tokens', 'max_completion_tokens', 'max_output_tokens', 'n', 'stream'}


class ResearchLimitError(ValidationError):
    code = 'research_budget_exhausted'


class Provider(BaseProvider):
    """Meter the actual transport step before parsing or retrying any response."""
    async def _create_completion(self, **kwargs):
        try:
            ticket = await self.budget.acquire()
            context = USAGE_CONTEXT.get()
            if context is not None:
                context[2].sent += 1
            try:
                response = await super()._create_completion(**kwargs)
            except asyncio.CancelledError:
                # A pending ticket already holds the full reservation on disk.
                with suppress(sqlite3.Error):
                    self.budget.settle(ticket, None)
                raise
            except Exception:
                self.budget.settle(ticket, None)
                raise
            self.budget.settle(ticket, getattr(response, 'usage', None))
            return response
        except (research_budget.BudgetExceeded, sqlite3.Error) as exc:
            raise ResearchLimitError('Cannot authorize research call',
                                     details={'reason_code': ResearchLimitError.code}) from exc


class CaptureSelectionError(ValueError):
    """Invalid requested cases or call budget."""


class CaptureLimitError(ValidationError):
    code = 'capture_call_budget_exhausted'


class CaptureBudget(ModelTurnBudget):
    def __init__(self, maximum, shared, reserved):
        super().__init__(maximum)
        self.sent = 0
        self.shared = shared
        self.reserved = reserved

    def consume(self):
        if self.shared is None or self.used >= self.maximum:
            return super().consume()
        # Spend the paper's own allocation before drawing from shared retries.
        if self.reserved:
            self.reserved -= 1
        else:
            try:
                self.shared.consume()
            except LLMResponseFormatError:
                raise CaptureLimitError('The capture reached its total model call limit') from None
        super().consume()

    def release_unused(self):
        if self.shared is not None:
            self.shared.maximum += self.reserved
            self.reserved = 0


class UsageHandler(logging.Handler):
    def emit(self, record):
        context = USAGE_CONTEXT.get()
        if context is None or not hasattr(record, 'finish_reason'):
            return
        trace, usage, _ = context
        usage.append({**trace.step_context, **{key: getattr(record, key) for key in USAGE_KEYS}})


def git(*args):
    return subprocess.check_output(('git', *args), cwd=PROJECT)


def source_version():
    paths = set(git('ls-files', '-c', '-o', '--exclude-standard', '-z', '--',
                    'pipeline', 'api/config.py', 'pyproject.toml', 'requirements.txt', 'requirements-dev.txt',
                    'testing/tools/research_budget.py', 'testing/tools/evaluate_ocr14.py',
                    'testing/tools/capture_ocr14.py').decode().rstrip('\0').split('\0'))
    contents = {}
    for path in sorted(paths):
        if path and (PROJECT / path).is_file():
            contents[path] = sha256((PROJECT / path).read_bytes()).hexdigest()
    if not contents:
        raise ValueError('Current OCR source files could not be fingerprinted')
    combined = json.dumps(contents, sort_keys=True, separators=(',', ':')).encode()
    return {'git_head': git('rev-parse', 'HEAD').decode().strip(),
            'source_sha256': sha256(combined).hexdigest(), 'files': contents}


def load_photos(reference_path, case_ids=None):
    reference, digest = load(reference_path)
    approved = reference['cases']
    selected = sorted(approved) if case_ids is None else tuple(case_ids)
    if len(set(selected)) != len(selected):
        raise CaptureSelectionError('Duplicate case selection')
    if any(case not in approved for case in selected):
        raise CaptureSelectionError('Unknown approved OCR case')
    cases = {}
    for case in selected:
        data = approved[case]
        names = data['photos']
        if not CASE_ID.fullmatch(case) or not names or len(names) != len(set(names)):
            raise ValueError(f'Invalid photo list for {case}')
        paths = [reference_path.parent / case / name for name in names if Path(name).name == name]
        photos = [path.read_bytes() for path in paths]
        hashes = [sha256(photo).hexdigest() for photo in photos]
        if hashes != data['photo_sha256'] or not hashes:
            raise ValueError(f'Photo mismatch for {case}')
        cases[case] = (hashes, [sanitize(photo) for photo in photos])
    if not cases:
        raise ValueError('No approved OCR cases')
    return cases, digest


def write_json(path, data):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
    temporary.replace(path)


def case_events(store, run_id):
    events = []
    cursor = 0
    while True:
        page = store.events(run_id, after=cursor)
        events.extend(page['items'])
        if not page['has_more']:
            return events
        cursor = page['next_after']


async def capture_case(store, provider, mode, hashes, photos, budget, deadline, record_path):
    run_id = str(uuid4())
    trace = store.start(run_id, provider_mode=mode)
    pipeline = Pipeline(TASK, hashes, root=PROJECT)
    pipeline.prepare_stage()
    usage, accepted_strips = [], []
    token = USAGE_CONTEXT.set((trace, usage, budget))
    start = monotonic()
    cancelled = None
    deadline_retry = None
    try:
        with trace.stage('ocr'):
            observed = ObservedProvider(provider, trace, 'ocr')
            first_timeout = asyncio.timeout(deadline)
            try:
                async with first_timeout:
                    await read_ocr_photos(pipeline, photos, observed, budget=budget, trace=trace,
                                          on_strip=accepted_strips.append)
            except TimeoutError:
                if not first_timeout.expired():
                    raise
                deadline_retry = {'deadline_seconds': OCR_RETRY_DEADLINE_SECONDS,
                                  'accepted_strips': len(accepted_strips)}
                async with asyncio.timeout(OCR_RETRY_DEADLINE_SECONDS):
                    await read_ocr_photos(pipeline, photos, observed, budget=budget, trace=trace,
                                          on_strip=accepted_strips.append, accepted_strips=accepted_strips)
        trace.emit('completed', 'ocr')
        result = {'status': 'ok', 'lines': pipeline.reading_lines}
    except asyncio.CancelledError as error:
        cancelled = error
        trace.emit('cancelled', 'ocr')
        result = {'status': 'cancelled'}
    except (ServiceError, TimeoutError) as error:
        failure = classify(error, 'ocr')
        trace.emit('failed', 'ocr', failure)
        result = {'status': 'failed', 'failure': failure}
    finally:
        USAGE_CONTEXT.reset(token)
    result.update(image_sha256=hashes, encoded_image_sha256=[sha256(photo.data).hexdigest() for photo in photos],
                  model_calls=budget.sent if mode == 'live' else budget.used, seconds=round(monotonic() - start, 3),
                  usage=usage, accepted_strips=accepted_strips, events=case_events(store, run_id))
    if deadline_retry is not None:
        result['deadline_retry'] = deadline_retry
    write_json(record_path, result)
    if cancelled is not None:
        raise cancelled
    return result


def live_metadata(settings):
    options = settings.extra_body or {}
    if REQUEST_KEYS.intersection(options):
        raise ValueError('LLM_EXTRA_BODY overrides fields controlled by the OCR runner')
    parameters = json.dumps(options, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    return {'provider_hostname': urlsplit(settings.base_url or '').hostname,
            'extra_body_sha256': sha256(parameters).hexdigest(),
            'token_param': settings.token_param, 'timeout_seconds': min(settings.timeout_s, 360)}


async def capture(output, *, live, jobs, reference_path=REFERENCES, case_ids=None, max_model_calls=None,
                  research_session=None):
    if live and not research_session:
        raise CaptureSelectionError('Live OCR requires --research-session shared by all agents')
    if live and max_model_calls is None:
        raise CaptureSelectionError('Live OCR requires --max-model-calls including retries')
    if not 1 <= jobs <= 8:
        raise ValueError('Jobs must be between 1 and 8')
    cases, reference_digest = load_photos(reference_path, case_ids)
    photo_count = sum(len(hashes) for hashes, _ in cases.values())
    minimum = STRIPS * photo_count + len(cases)
    if max_model_calls is not None and (type(max_model_calls) is not int or max_model_calls < minimum):
        raise CaptureSelectionError(f'Selected cases require at least {minimum} model calls')
    shared_budget = ModelTurnBudget(max_model_calls - minimum) if max_model_calls is not None else None
    version = source_version()
    settings = get_settings() if live else None
    if settings is not None and settings.llm.provider != 'openai':
        raise ValueError('Live capture requires the configured API provider')
    photo_settings = settings.photo if settings else PhotoSettings()
    max_turns = photo_settings.max_model_turns
    deadline = OCR_DEADLINE_SECONDS
    model = settings.llm.model if settings else 'mock'
    mode = 'live' if live else 'mock'
    meta = {'mode': mode, 'model': model, 'max_model_turns': max_turns, 'jobs': jobs,
            'ocr_deadline_seconds': deadline, 'ocr_retry_deadline_seconds': OCR_RETRY_DEADLINE_SECONDS,
            'case_count': len(cases), 'photo_count': photo_count, 'max_model_calls': max_model_calls,
            'reference_sha256': reference_digest, 'source_version': version}
    if settings:
        research_budget.validate_flash(settings.llm)
        meta.update(live_metadata(settings.llm))
        budget = research_budget.Budget(research_budget.database(), research_session)
        meta['research_session'] = research_session
    output.mkdir(mode=0o700)
    write_json(output / 'manifest.json', meta)
    provider = Provider(settings.llm, trust_env=False) if settings else MockProvider()
    if settings:
        provider.budget = budget
    logger = logging.getLogger('pipeline.common.helpers.system.provider')
    usage_handler = UsageHandler()
    saved_level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(usage_handler)
    semaphore = asyncio.Semaphore(jobs)
    store = RunStore(max_runs=len(cases))
    results = {}

    async def one(case, hashes, photos):
        async with semaphore:
            budget = CaptureBudget(max_turns, shared_budget, STRIPS * len(photos) + 1)
            try:
                result = await capture_case(store, provider, mode, hashes, photos, budget, deadline,
                                            output / f'{case}.json')
            finally:
                budget.release_unused()
            results[case] = result
            print(f'{case} {result["status"]} {result["model_calls"]} calls', flush=True)

    try:
        async with asyncio.TaskGroup() as group:
            for case, (hashes, photos) in cases.items():
                group.create_task(one(case, hashes, photos))
    finally:
        logger.removeHandler(usage_handler)
        logger.setLevel(saved_level)
        await provider.close()
    if source_version() != version or sha256(reference_path.read_bytes()).hexdigest() != reference_digest:
        raise ValueError('OCR source or references changed during capture; case records were kept')
    if settings:
        meta['session_budget'] = budget.summary()
    snapshot = {'capture': meta, 'cases': {case: results[case] for case in cases}}
    write_json(output / 'ocr-snapshot.json', snapshot)
    return snapshot


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='New local output directory')
    parser.add_argument('--case', action='append', metavar='ID', help='Approved FIPI case, repeat to select several')
    parser.add_argument('--max-model-calls', type=int, metavar='N', help='Total call limit, including retries and rereads')
    parser.add_argument('--research-session', help='Shared session ID for the entire live research task')
    parser.add_argument('--live', action='store_true', help='Call the configured model; default is mock')
    parser.add_argument('--jobs', type=int, choices=range(1, 9), default=4, metavar='1..8')
    args = parser.parse_args()
    try:
        snapshot = asyncio.run(capture(args.output, live=args.live, jobs=args.jobs,
                                       case_ids=args.case, max_model_calls=args.max_model_calls,
                                       research_session=args.research_session))
    except CaptureSelectionError as error:
        parser.error(str(error))
    except (OSError, ValueError, sqlite3.Error, ServiceError, subprocess.CalledProcessError):
        parser.exit(1, 'OCR capture failed. Check the input files, output directory and provider settings.\n')
    if args.live:
        print(json.dumps(snapshot['capture']['session_budget']))
    print(f'{len(snapshot["cases"])} cases saved to {args.output / "ocr-snapshot.json"}')
    if any(case['status'] != 'ok' for case in snapshot['cases'].values()):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
