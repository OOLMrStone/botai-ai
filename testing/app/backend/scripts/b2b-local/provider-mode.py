#!/usr/bin/env python3
"""Prepare explicit private live controls or switch only an accepted, idle B2B runtime."""
import argparse
import json
import os
import subprocess
import sys
import uuid
from common import (ROOT, RUNTIME, COMPOSE, assert_isolated, assert_local_docker,
                    private_file, db, PROJECT, assert_project_owner, runtime_lock)
from provenance import current_build, running_ids, image_override, write_state, read_state

OVERRIDE = RUNTIME / 'live.compose.json'
MODE = RUNTIME / 'provider-mode.json'
SWITCH = RUNTIME / 'provider-switch.json'


def prepare():
    keyfile = RUNTIME / 'provider-key.json'
    profile = RUNTIME / 'provider-profile.json'
    for path in (keyfile, profile):
        if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
            raise RuntimeError('Private key and approved public provider profile required')
    key = json.loads(keyfile.read_text()).get('apiKey')
    public = json.loads(profile.read_text())
    if (not isinstance(key, str) or not key or any(c.isspace() for c in key)
            or public.get('baseUrl') != 'https://api.deepseek.com/v1'
            or not isinstance(public.get('model'), str) or not public['model']
            or public.get('timeoutSeconds') != 360 or public.get('maxOutputTokens') != 32000):
        raise RuntimeError('Provider profile does not match the authorized local configuration')
    value = {'services': {
        'ai': {'environment': {'LLM_PROVIDER': 'openai', 'LLM_VISION_PROVIDER': 'openai',
            'LLM_API_KEY': key, 'LLM_BASE_URL': public['baseUrl'], 'LLM_MODEL': public['model'],
            'LLM_TIMEOUT_S': '360', 'LLM_MAX_OUTPUT_TOKENS': '32000', 'LLM_MAX_RETRIES': '0',
            'LOCAL_DEMO_AI_ALLOW_LIVE': 'true'}, 'networks': ['grading', 'provider']},
        'backend': {'environment': {'APP_B2B_ALLOW_LIVE': 'true', 'APP_EXPERT_GRADING_ALLOW_LIVE': 'true'}}},
        'networks': {'provider': {}}}
    text = json.dumps(value, indent=2) + '\n'
    if OVERRIDE.is_symlink() or (OVERRIDE.exists() and OVERRIDE.read_text() != text):
        raise RuntimeError('Existing private live override differs; preserved for review')
    private_file(OVERRIDE, text)


def idle(mode):
    states = "'queued','pending','unknown'" if mode == 'live' else "'queued','pending'"
    count = db("SELECT (SELECT count(*) FROM grading_submissions WHERE status IN('queued','running'))"
               "+(SELECT count(*) FROM expert_grading_jobs WHERE state IN(" + states + "));", query=True)
    if count != '0':
        raise RuntimeError('B2B queued/running/unknown work exists; do not change provider during a run')


def stop_owned():
    """Best effort stop, but never mistake a CLI failure for confirmed containment."""
    try:
        subprocess.run([str(COMPOSE), 'stop', '--timeout', '15', 'backend', 'ai'], capture_output=True)
    except BaseException:
        pass
    stopped = True
    for service in ('backend', 'ai'):
        try:
            result = subprocess.run(['docker', 'ps', '-q', '--filter',
                'label=com.docker.compose.project=' + PROJECT, '--filter',
                'label=com.docker.compose.service=' + service], capture_output=True, text=True)
            stopped = stopped and result.returncode == 0 and not result.stdout.strip()
        except BaseException:
            stopped = False
    return stopped


def apply(mode, accepted_build):
    assert_local_docker()
    assert_project_owner()
    proof = current_build(current_source=mode == 'live')
    # A stopped service may be recovered to mock, but neither direction may roll
    # back images to a stale acceptance receipt or another build.
    if running_ids(healthy=mode == 'live') != proof['images']:
        raise RuntimeError('Actual containers differ from current build; rebuild before switching')
    if mode == 'live':
        accepted = read_state(RUNTIME / 'accepted-build.json')
        if (accepted.get('buildId') != proof['buildId'] or accepted.get('securityReviewed') is not True
                or accepted_build != proof['buildId']):
            raise RuntimeError('Explicit reviewed acceptance of the current build is required')
        receipt = read_state(RUNTIME / 'partner-mock-verification.json')
        if (receipt.get('buildId') != proof['buildId'] or receipt.get('images') != proof['images']
                or receipt.get('passed') is not True or not (RUNTIME / 'fixtures.json').is_file()):
            raise RuntimeError('Completed mock verification of the current build and school seed required')
        prepare()
    subprocess.run([sys.executable, str(ROOT / 'scripts/b2b-local/check.py'), '--mode', mode], check=True)
    idle(mode)
    pins = image_override(proof, RUNTIME / 'switch-images.compose.json')
    attempt = {'attemptId': uuid.uuid4().hex, 'state': 'switching', 'targetMode': mode,
               'expectedImages': proof['images'], 'buildId': proof['buildId']}
    write_state(SWITCH, attempt)
    try:
        # Freeze admission/workers, then check again so a last-moment enqueue cannot switch providers.
        subprocess.run([str(COMPOSE), 'stop', 'backend'], check=True)
        idle(mode)
        if current_build(current_source=mode == 'live')['buildId'] != proof['buildId']:
            raise RuntimeError('Current build changed during provider switch')
        command = ([str(COMPOSE)] + (['-f', str(OVERRIDE)] if mode == 'live' else [])
                   + ['-f', str(pins)])
        for service in ('ai', 'backend'):
            subprocess.run(command + ['up', '-d', '--no-deps', '--no-build', '--pull', 'never', '--force-recreate', '--wait',
                                       '--wait-timeout', '120', service], check=True)
        if current_build(current_source=mode == 'live')['buildId'] != proof['buildId']:
            raise RuntimeError('Current build changed during provider switch')
        if running_ids() != proof['images']:
            raise RuntimeError('Actual running image IDs differ after switch')
        # State persistence is part of the mutation: disk errors or Ctrl-C here must contain live services.
        write_state(MODE, {'mode': mode, 'buildId': proof['buildId'], 'images': proof['images']})
        write_state(SWITCH, {**attempt, 'state': 'succeeded'})
    except BaseException:
        stopped = stop_owned()
        # Containment precedes persistence. If disk writes fail, the prewritten switching marker remains.
        for path, value in ((SWITCH, {**attempt, 'state': 'failed_stopped' if stopped else 'unknown_running',
                                      'stoppedConfirmed': stopped}),
                            (MODE, {'mode': 'unknown', 'switchAttempt': attempt['attemptId']})):
            try:
                write_state(path, value)
            except BaseException:
                pass
        print('Provider switch failed; owned AI/backend stop confirmed: ' + str(stopped).lower()
              + '. Failure marker retained; explicit mock reconciliation required.', file=sys.stderr)
        raise
    print('B2B provider mode applied: ' + mode + '. Only AI/backend recreated; no model request dispatched.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('status', 'prepare-live', 'enable-live', 'disable-live'))
    parser.add_argument('--apply', action='store_true', help='Explicitly recreate only accepted, idle B2B AI/backend')
    parser.add_argument('--accepted-build', help='Current saved-file buildId, required to apply live mode')
    args = parser.parse_args()
    assert_isolated()
    if args.action == 'status':
        mode = json.loads(MODE.read_text()).get('mode') if MODE.is_file() and not MODE.is_symlink() else 'mock (default/unapplied)'
        print('Recorded provider mode: ' + str(mode) + '; private live override prepared: ' + str(OVERRIDE.is_file()).lower())
        print('This is saved configuration, not a claim about running containers.')
        return
    if args.action == 'prepare-live':
        if args.apply:
            parser.error('prepare-live never applies runtime changes')
        prepare()
        print('Private live override prepared0600; not loaded, mock defaults unchanged, no Docker/model call.')
        return
    if not args.apply:
        parser.error('Runtime changes require explicit --apply; use prepare-live for preparation only')
    with runtime_lock():
        apply('live' if args.action == 'enable-live' else 'mock', args.accepted_build)


if __name__ == '__main__':
    main()
