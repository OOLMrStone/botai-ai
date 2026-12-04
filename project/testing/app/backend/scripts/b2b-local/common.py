"""Helpers pinned to the isolated B2B sandbox, never a shared runtime."""
import hashlib
import json
import os
import subprocess
import http.cookiejar
import urllib.error
import urllib.request
import uuid
import shlex
import sys
import fcntl
import select
import time
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from profiles import PROFILES

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT.parents[2]
REPO = SOURCE.parent
OLD_BACKENDS = {REPO / 'testing/app/backend', REPO / 'Testing/App/backend'}
LOCAL_OWNERS = {path.resolve() for path in OLD_BACKENDS if (path / 'runtime').is_dir()}
OWNER = Path(os.environ.get('B2B_RUNTIME_OWNER', str(ROOT))).resolve()
if OWNER not in {ROOT.resolve(), (REPO.parent / 'botai-back').resolve(), *LOCAL_OWNERS}:
    raise RuntimeError('Runtime owner must be this checkout or its known sibling botai-back')
INSTANCE = os.environ.get('B2B_LOCAL_INSTANCE', 'default')
if INSTANCE not in PROFILES:
    raise RuntimeError('B2B_LOCAL_INSTANCE must be default or partner-check')
PROJECT, RUNTIME_RELATIVE, FRONTEND_PORT, API_PORT, MAIL_PORT = PROFILES[INSTANCE]
RUNTIME = OWNER / RUNTIME_RELATIVE
FRONTEND_URL = f'http://student.localhost:{FRONTEND_PORT}'
DATABASE = 'botai_b2b_local'
COMPOSE = ROOT / 'scripts/b2b-local/compose.sh'
BASE_URL = f'http://127.0.0.1:{API_PORT}'
FIXTURE_NAMESPACE = uuid.UUID('65b74f60-b245-49e4-9321-bd629d15b731')


def private_file(path, content):
    """Create once without following symlinks or replacing existing credentials."""
    if path.is_symlink():
        raise RuntimeError('Private runtime symlinks are forbidden')
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        if not path.is_file():
            raise RuntimeError('Expected a private runtime file')
        path.chmod(0o600)
        return False
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        stream.write(content)
    return True


def assert_isolated():
    marker = RUNTIME / 'ISOLATED_B2B_LOCAL'
    if RUNTIME.is_symlink() or marker.is_symlink() or marker.read_text().strip() != PROJECT:
        raise RuntimeError('Isolated B2B marker required')


def assert_local_docker():
    override = os.environ.get('DOCKER_HOST', '')
    if override and not override.startswith('unix://'):
        raise RuntimeError('B2B demo requires a local Unix Docker socket')
    endpoint = subprocess.check_output(['docker', 'context', 'inspect', '--format',
        '{{(index .Endpoints "docker").Host}}'], text=True).strip()
    if not endpoint.startswith('unix://'):
        raise RuntimeError('B2B demo requires a local Unix Docker context')


def assert_project_owner():
    ids = subprocess.check_output(['docker', 'ps', '-aq', '--filter',
        'label=com.docker.compose.project=' + PROJECT], text=True).split()
    for container in ids:
        value = subprocess.check_output(['docker', 'inspect', '--format',
            '{{index .Config.Labels "com.docker.compose.project.working_dir"}}', container], text=True).strip()
        actual = Path(value).resolve()
        if Path(value) in OLD_BACKENDS and actual not in LOCAL_OWNERS:
            actual = ROOT
        if not value or (actual != OWNER and not (actual.is_dir() and OWNER.is_dir() and actual.samefile(OWNER))):
            raise RuntimeError('Compose project belongs to another runtime owner; use testing/app/run.py')


def runtime_lock():
    """Serialize rebuild, verification and provider changes; released on exit."""
    fd = os.open(RUNTIME / '.operation.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    stream = os.fdopen(fd, 'a')
    try:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        stream.close()
        raise RuntimeError('Another build, verification or provider switch is in progress') from None
    return stream


@contextmanager
def pause_admission():
    """Hold SharedGradingQueue's existing enqueue lock until backend shutdown.

    The session must stay alive: separate db() calls release advisory locks as
    soon as psql exits. Acquisition is bounded and fails before runtime changes.
    """
    assert_isolated()
    command = [str(COMPOSE), 'exec', '-T', 'postgres', 'psql', '-X', '-qAt',
               '-v', 'ON_ERROR_STOP=1', '-U', 'botai_migrator', '-d', DATABASE]
    ready = ('admission-paused-' + uuid.uuid4().hex).encode()
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL)
    try:
        # SharedGradingQueue.java holds this transaction lock through both
        # full-photo and expert enqueue. A session lock blocks those same calls.
        process.stdin.write(b"SET statement_timeout='5s';\nSELECT pg_advisory_lock(726118013);\n"
                            + b'\\echo ' + ready + b'\n')
        process.stdin.flush()
        received = b''
        deadline = time.monotonic() + 10
        while ready not in received.splitlines():
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([process.stdout], [], [], remaining)[0]:
                raise RuntimeError('Could not pause admission; existing services preserved')
            chunk = os.read(process.stdout.fileno(), 4096)
            if not chunk:
                raise RuntimeError('Existing database unavailable; services preserved without recreation')
            received += chunk
        yield
        if process.poll() is not None:
            raise RuntimeError('Admission lock session ended before backend shutdown')
    finally:
        # EOF/\q releases the session lock on success, refusal and cancellation.
        try:
            process.communicate(b'\\q\n', timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate(timeout=5)
            raise RuntimeError('Admission lock cleanup timed out; inspect the local database') from None


def credentials():
    assert_isolated()
    path = RUNTIME / 'credentials.json'
    if path.is_symlink():
        raise RuntimeError('Private credentials symlinks are forbidden')
    accounts = json.loads(path.read_text())['accounts']
    expected = {'student': 'alexey.smirnov@math.example', 'expert': 'maria.orlova@math.example'}
    if set(accounts) != set(expected) or any(accounts[name]['email'] != email for name, email in expected.items()):
        raise RuntimeError('Only the two synthetic B2B accounts are allowed')
    return accounts


def sql_literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def db(sql, query=False):
    assert_isolated()
    command = [str(COMPOSE), 'exec', '-T', 'postgres', 'psql', '-v', 'ON_ERROR_STOP=1',
               '-U', 'botai_migrator', '-d', DATABASE, '-At']
    current = subprocess.check_output(command, input=b'SELECT current_database();',
                                      stderr=subprocess.DEVNULL).decode().strip()
    if current != DATABASE:
        raise RuntimeError('Refusing unexpected database')
    result = subprocess.run(command, input=sql.encode(), capture_output=True)
    if result.returncode:
        raise RuntimeError('B2B DB operation failed; private details withheld')
    return result.stdout.decode().strip() if query else None


class Client:
    def __init__(self, name=None):
        self.name = name or 'anonymous'
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                                  urllib.request.HTTPCookieProcessor(self.jar))
        self.request('GET', '/api/auth/csrf')
        if name:
            self.request('POST', '/api/auth/login', credentials()[name])
            self.request('GET', '/api/auth/csrf')

    def request(self, method, path, body=None, expected=200, headers=None, csrf=True, raw=False):
        if not path.startswith('/api/') or '://' in path:
            raise RuntimeError('Only fixed local API paths are allowed')
        headers = dict(headers or {})
        if body is not None and not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
            headers['Content-Type'] = 'application/json'
        if method not in ('GET', 'HEAD') and csrf:
            headers['X-XSRF-TOKEN'] = next(cookie.value for cookie in self.jar if cookie.name == 'XSRF-TOKEN')
        request = urllib.request.Request(BASE_URL + path, body, headers, method=method)
        try:
            with self.opener.open(request, timeout=30) as response:
                status, data, response_headers = response.status, response.read(), dict(response.headers.items())
        except urllib.error.HTTPError as error:
            status, data, response_headers = error.code, error.read(), dict(error.headers.items())
        allowed = expected if isinstance(expected, tuple) else (expected,)
        if status not in allowed:
            try:
                code = json.loads(data).get('code', 'unknown')
            except Exception:
                code = 'non-json'
            raise AssertionError(f'{self.name}: {method} API request expected {allowed}, got {status} ({code})')
        return (data, response_headers) if raw else (json.loads(data) if data else None)


def verify_export(directory):
    """Verify every payload byte and reject undeclared files and unsafe paths."""
    if directory.is_symlink() or not directory.is_dir():
        raise RuntimeError('Expected a private AI export directory')
    manifest_path = directory / 'manifest.json'
    if manifest_path.is_symlink():
        raise RuntimeError('AI manifest symlink forbidden')
    manifest = json.loads(manifest_path.read_text())
    if manifest.get('schema_version') != 1 or manifest.get('algorithm') != 'sha256':
        raise RuntimeError('Unsupported AI export manifest')
    files = manifest.get('files')
    if not isinstance(files, dict) or not files or not {'Dockerfile', 'requirements.txt'}.issubset(files):
        raise RuntimeError('Incomplete AI export manifest')
    for relative, expected in files.items():
        if not isinstance(relative, str):
            raise RuntimeError('Unsafe AI manifest path')
        parts = PurePosixPath(relative)
        if (parts.is_absolute() or '..' in parts.parts
                or str(parts) != relative or '\\' in relative or relative == 'manifest.json'):
            raise RuntimeError('Unsafe AI manifest path')
        path = directory / relative
        if (path.is_symlink() or not path.is_file() or directory.resolve() not in path.resolve().parents
                or not isinstance(expected, str) or hashlib.sha256(path.read_bytes()).hexdigest() != expected):
            raise RuntimeError('AI export integrity failure')
    actual = set()
    for path in directory.rglob('*'):
        if path.is_symlink():
            raise RuntimeError('AI export symlink forbidden')
        if path.is_file():
            actual.add(path.relative_to(directory).as_posix())
    if actual != set(files) | {'manifest.json'}:
        raise RuntimeError('Undeclared AI export files')
    return hashlib.sha256(manifest_path.read_bytes()).hexdigest()


if __name__ == '__main__':
    if sys.argv[1:] != ['--shell-profile']:
        raise SystemExit('Only --shell-profile is supported')
    # Fixed allowlisted values only; compose.sh uses these rather than inherited overrides.
    for key, value in {'B2B_PROJECT': PROJECT, 'B2B_RUNTIME_DIR': str(RUNTIME),
                       'B2B_SOURCE_DIR': str(ROOT), 'B2B_RUNTIME_OWNER': str(OWNER),
                       'B2B_FRONTEND_PORT': FRONTEND_PORT, 'B2B_API_PORT': API_PORT,
                       'B2B_MAIL_PORT': MAIL_PORT}.items():
        print('export ' + key + '=' + shlex.quote(str(value)))
