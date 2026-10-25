#!/usr/bin/env python3
"""Build saved files and manage the same local B2B runtime; no secrets are bundled."""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

APP = Path(__file__).resolve().parent
AI = APP.parents[1]
_spec = importlib.util.spec_from_file_location('cabinet_launcher', AI/'run_testing.py')
launcher = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(launcher)


def run(args, *, cwd=None, capture=False, data=None):
    return subprocess.run([str(x) for x in args], cwd=cwd, check=True,
                          input=data, stdout=subprocess.PIPE if capture else None)


def backend_script(name, *args):
    run([sys.executable, BACK / 'scripts/b2b-local' / name, *args], cwd=BACK)


def configure_runtime():
    """Choose private data by actual ownership while always executing this checkout."""
    global BACK, FRONT, RUNTIME, PORT, API_PORT
    BACK, FRONT = APP / 'backend', APP / 'frontend'
    suffix = '' if ARGS.instance == 'default' else '-partner-check'
    if not shutil.which('docker'):
        raise SystemExit('Install Docker and start its local daemon; see testing/app/prompt.md.')
    ids = run(['docker', 'ps', '-aq', '--filter',
               'label=com.docker.compose.project=botai-b2b-local' + suffix], capture=True).stdout.decode().split()
    owners = [run(['docker', 'inspect', '--format',
                  '{{index .Config.Labels "com.docker.compose.project.working_dir"}}', container],
                 capture=True).stdout.decode().strip() for container in ids]
    owner = launcher.choose_owner(AI, owners)
    RUNTIME = owner / ('runtime/b2b-local' + suffix)
    PORT, API_PORT = (13004, 18086) if ARGS.instance == 'default' else (13014, 18096)
    os.environ.update(B2B_LOCAL_INSTANCE=ARGS.instance, B2B_RUNTIME_OWNER=str(owner))


def current_build():
    scripts = BACK/'scripts/b2b-local'
    sys.path.insert(0, str(scripts))
    launcher.load_module(scripts/'common.py', 'common')
    return launcher.load_module(scripts/'provenance.py', 'provenance').current_build()


def read_json(path):
    return json.loads(path.read_text())


def private_write(path, value):
    if path.is_symlink():
        raise SystemExit(f'Refusing symlink: {path}')
    raw = value if isinstance(value, bytes) else value.encode()
    if path.exists():
        if path.read_bytes() != raw:
            raise SystemExit(f'Existing file differs and was preserved: {path}')
        return
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.open('xb') as stream:
        path.chmod(0o600)
        stream.write(raw)


def fixtures(ai_image=None):
    """Only public FIPI input images; never load expected scores/verdicts."""
    source = AI / 'testing/evals/14/fipi'
    target = RUNTIME / 'partner-seed'
    reference = (source / 'problems/13.3.png').read_bytes()
    image_id = ai_image or read_json(RUNTIME / 'build-proof.json')['images']['ai']
    crop = ('import sys; from io import BytesIO; from PIL import Image; '
            'im=Image.open(BytesIO(sys.stdin.buffer.read())); '
            'assert im.size==(1074,219); '
            'out=BytesIO(); im.crop((0,0,1074,130)).save(out,format="PNG"); '
            'sys.stdout.buffer.write(out.getvalue())')
    statement = run(['docker', 'run', '--rm', '-i', '--network', 'none', '--read-only',
                     '--entrypoint', 'python', image_id, '-c', crop], capture=True, data=reference).stdout
    private_write(target / 'statement.png', statement)
    private_write(target / 'reference.png', reference)
    private_write(target / 'solution.png', (source / '13.3.2/solution.png').read_bytes())
    manifest = {'version': 1, 'source': 'Public FIPI 2026 methodical recommendations, page 24',
      'cases': [{'id': 'fipi-13.3.2', 'projectNumber': 14, 'fipiId': '13.3.2', 'sourcePage': 24,
        'title': 'ФИПИ 13.3.2 — сокращение π', 'maxScore': 2,
        'statementText': 'а) Решите уравнение sin x · cos 2x + √2 cos²x + sin x = 0.\n'
                         'б) Укажите корни, принадлежащие отрезку [3π/2; 3π].',
        'referenceAnswer': 'а) π/2 + πk; −π/4 + 2πn; −3π/4 + 2πm, k,n,m ∈ Z. '
                           'б) 3π/2; 7π/4; 5π/2.',
        'referenceSolution': None, 'files': {'statement': 'statement.png',
          'taskReference': 'reference.png', 'studentSolution': 'solution.png'}}]}
    private_write(target / 'manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
    backend_script('prepare-fixtures.py', '--manifest', target / 'manifest.json')


def urls():
    for host, path in [('student', '/school'), ('expert', '/grade'), ('dev', '/grade/dev')]:
        print(f'http://{host}.localhost:{PORT}{path}', flush=True)
    print(f'Login credentials: {RUNTIME / "credentials.json"}', flush=True)


def up():
    run([sys.executable, AI/'run_testing.py', '--instance', ARGS.instance])


def frontend():
    if not (FRONT / 'node_modules/.package-lock.json').exists():
        subprocess.run(['npm', 'ci'], cwd=FRONT,
                       env={**os.environ, 'HUSKY': '0'}, check=True)
    urls()
    env = os.environ.copy()
    env.update(NEXT_DIST_DIR='.next-partner-local', BACKEND_URL=f'http://127.0.0.1:{API_PORT}')
    print('Keep this terminal open. Ctrl+C stops the frontend; backend data remains saved.', flush=True)
    subprocess.run(['npm', 'run', 'dev:api', '--', '--webpack', '--hostname', '127.0.0.1',
                    '--port', str(PORT)], cwd=FRONT, env=env, check=True)


def verify():
    backend_script('check.py')
    backend_script('smoke-read.py')
    run([sys.executable, APP / 'verify_flow.py', '--backend', BACK])
    urls()


def live():
    if not ARGS.accept_paid_requests:
        raise SystemExit('Use enable-live --accept-paid-requests only if you want real billed checks.')
    proof = current_build()
    receipt = read_json(RUNTIME / 'partner-mock-verification.json')
    if (receipt.get('buildId') != proof['buildId'] or receipt.get('images') != proof['images']
            or not receipt.get('passed')):
        raise SystemExit('Run verify on this exact mock build before enabling live.')
    backend_script('smoke-read.py')
    backend_script('accept-build.py', '--accepted-build', proof['buildId'], '--security-reviewed')
    import_partner_key()
    backend_script('set-provider-key.py')
    profile = RUNTIME / 'provider-profile.json'
    if not profile.exists() and not profile.is_symlink():
        private_write(profile, json.dumps({
            'baseUrl': 'https://api.deepseek.com/v1', 'model': 'deepseek-flash',
            'timeoutSeconds': 360, 'maxOutputTokens': 32000}, indent=2) + '\n')
    backend_script('provider-mode.py', 'prepare-live')
    backend_script('provider-mode.py', 'enable-live', '--apply', '--accepted-build', proof['buildId'])
    print('Live enabled. New UI checks can now incur provider charges; no model call was made by this command.')


def disable_live():
    backend_script('provider-mode.py', 'disable-live', '--apply')


def import_partner_key():
    """Import the owner's explicitly shared key from the private partner package."""
    source = APP / 'secrets/provider-key.json'
    if not source.exists():
        return
    if source.is_symlink() or not source.is_file():
        raise SystemExit('Expected a regular private partner key file.')
    value = read_json(source)
    key = value.get('apiKey') if isinstance(value, dict) else None
    if not isinstance(key, str) or not key or len(key) > 4096 or any(c.isspace() for c in key):
        raise SystemExit('Invalid partner key file; nothing imported.')
    target = RUNTIME / 'provider-key.json'
    if target.exists() or target.is_symlink():
        if target.is_symlink() or read_json(target).get('apiKey') != key:
            raise SystemExit('Existing runtime key differs; preserved without replacement.')
        return
    private_write(target, json.dumps({'schemaVersion': 1, 'apiKey': key}) + '\n')
    print('Shared partner key imported privately; key contents are not logged.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['up', 'frontend', 'verify', 'credentials', 'enable-live', 'disable-live', 'stop'])
    parser.add_argument('--instance', choices=['default', 'partner-check'], default='default')
    parser.add_argument('--accept-paid-requests', action='store_true')
    ARGS = parser.parse_args()
    try:
        configure_runtime()
        if ARGS.action == 'credentials':
            if not sys.stdout.isatty():
                raise SystemExit('Display passwords only in your interactive terminal; do not paste them into chat.')
            print((RUNTIME / 'credentials.json').read_text())
        elif ARGS.action == 'stop':
            run([BACK / 'scripts/b2b-local/compose.sh', 'stop'])
        else:
            {'up': up, 'frontend': frontend, 'verify': verify, 'enable-live': live, 'disable-live': disable_live}[ARGS.action]()
    except (RuntimeError, OSError, ValueError) as exc:
        raise SystemExit(str(exc)) from None
    except KeyboardInterrupt:
        print('\nFrontend stopped; backend and data preserved.')
    except subprocess.CalledProcessError as exc:
        raise SystemExit(f'Command failed (exit {exc.returncode}); resolve the reported prerequisite before retrying.') from None
