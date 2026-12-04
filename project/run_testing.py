#!/usr/bin/env python3
"""Start all three local cabinets from the current saved working tree (Python 3.9+)."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import datetime
import fcntl
import hashlib
import importlib.util
import json
import os
import re
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parent
APP = ROOT/'testing/app'
FRONT = APP/'frontend'
SITE_ROUTES = (('student','/school'), ('expert','/grade'), ('dev','/grade/dev'))
API_SMOKE_SCRIPT = 'smoke-read.py'
BUILD_NAME = re.compile(r'[0-9]{8}-[0-9]{6}-[0-9a-f]{6}')
COMPOSE_SOURCE = 'testing/app/backend/compose.b2b-local.yaml'
BUILD_RECIPE = 'compose.yaml'
IGNORED = {'node_modules','.git','.gradle','build','runtime','__pycache__','.pytest_cache','.testing-local'}


class LaunchError(RuntimeError):
    pass


def run(command, *, cwd=None, env=None, log=None):
    with open(log, 'ab') if log else open(os.devnull, 'wb') as stream:
        result = subprocess.run([str(x) for x in command], cwd=cwd, env=env,
                                stdout=stream, stderr=subprocess.STDOUT)
    if result.returncode:
        raise LaunchError(f'Команда {Path(str(command[0])).name} завершилась с ошибкой. Лог: {log}')


def output(command, *, cwd=None):
    result = subprocess.run([str(x) for x in command], cwd=cwd, capture_output=True, text=True)
    if result.returncode:
        raise LaunchError(f'Не удалось выполнить {Path(str(command[0])).name}; проверь локальный Docker и зависимости.')
    return result.stdout.strip()


def load_module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module

PROFILES = load_module(APP/'backend/scripts/b2b-local/profiles.py', 'botai_b2b_profiles').PROFILES


def fingerprint(folder):
    files = {}
    for current, directories, names in os.walk(folder):
        directories[:] = sorted(d for d in directories if d not in IGNORED and not d.startswith('.next'))
        for name in directories + names:
            path = Path(current)/name
            if name.startswith('.env') or name.endswith(('.pyc','.tsbuildinfo')) or name in ('.DS_Store','next-env.d.ts'):
                continue
            if path.is_symlink():
                raise LaunchError(f'Символьная ссылка в исходниках сборки: {path}')
            if path.is_file():
                files[path.relative_to(folder).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def runtime_snapshot(root, exported_names):
    """Check every exported source, including relocated build inputs."""
    aliases = {'Dockerfile': 'scripts/Dockerfile.runtime',
               'deploy/docker-compose.prod.yml': 'scripts/deploy/docker-compose.prod.yml'}
    hashes = {}
    for name in exported_names:
        relative = aliases.get(name, name)
        path = root / relative
        if not path.resolve().is_relative_to(root.resolve()) or path.is_symlink():
            raise LaunchError(f'Небезопасный путь исходника сборки: {relative}')
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def assert_snapshot(before, after):
    if before != after:
        raise LaunchError('Файлы изменились во время сборки. Сохрани их и повтори команду; новая сборка не применена.')


def source_snapshot(root):
    """Re-export to include added/deleted inputs as well as changed saved bytes."""
    exporter = load_module(root/'scripts/build_runtime.py', 'workspace_exporter')
    with tempfile.TemporaryDirectory(prefix='botai-source-check-') as temporary:
        ai = exporter.export_runtime(Path(temporary)/'ai', root)
    controls = {name: hashlib.sha256((root/name).read_bytes()).hexdigest() for name in (
        'run_testing.py', 'scripts/build_runtime.py', 'testing/app/run.py', 'testing/app/verify_flow.py', COMPOSE_SOURCE)}
    return {'ai': ai, 'frontend': fingerprint(root/'testing/app/frontend'),
            'backend': fingerprint(root/'testing/app/backend'), 'controls': controls}


def choose_owner(root, owners, *, instance='default'):
    current = (root/'testing/app/backend').resolve()
    repo = root.parent
    sibling = (repo.parent/'botai-back').resolve()
    previous = (repo/'testing/app/backend', repo/'Testing/App/backend')
    existing = [path.resolve() for path in previous if (path/'runtime').is_dir()]
    if len(existing) == 2 and existing[0].samefile(existing[1]):
        existing.pop()
    aliases = {path: next((owner for owner in existing if path.is_dir() and path.samefile(owner)), current)
               for path in previous}

    if not owners:
        runtime = PROFILES[instance].runtime_relative
        return next((path for path in existing if (path/runtime).is_dir()), current)
    if any(not value for value in owners):
        raise LaunchError('У локального Docker-проекта неизвестный владелец.')
    unique = {aliases.get(Path(value), Path(value).resolve()) for value in owners}
    if len(unique) != 1 or not unique <= {current, sibling, *existing}:
        raise LaunchError('Этот Docker-проект занят другим клоном. Используй --instance partner-check.')
    return unique.pop()


def discover_runtime_owner(root, instance):
    project = PROFILES[instance].project
    ids = output(['docker','ps','-aq','--filter','label=com.docker.compose.project='+project]).split()
    owners = [output(['docker','inspect','--format','{{index .Config.Labels "com.docker.compose.project.working_dir"}}',cid])
              for cid in ids]
    return choose_owner(root, owners, instance=instance), ids


def safe_json(path):
    if path.is_symlink() or not path.is_file():
        raise LaunchError(f'Ожидался обычный локальный файл: {path}')
    return json.loads(path.read_text())


def provider_config(runtime):
    switch = runtime/'provider-switch.json'
    if switch.exists() or switch.is_symlink():
        if safe_json(switch).get('state') != 'succeeded':
            raise LaunchError('Не завершено прежнее переключение провайдера; настройки сохранены.')
    state = runtime/'provider-mode.json'
    mode = safe_json(state).get('mode') if state.exists() or state.is_symlink() else 'mock'
    if mode not in ('mock','live'):
        raise LaunchError('Неизвестный режим провайдера; автоматическое переключение запрещено.')
    paths = []
    if mode == 'live':
        path = runtime/'live.compose.json'
        safe_json(path)
        paths.append(path)
    return mode, paths


def image_override(images):
    return {'services':{name:{'image':image,'pull_policy':'never'} for name,image in images.items()}}


def ensure_idle(common):
    exists = common.db("SELECT to_regclass('public.grading_submissions') IS NOT NULL;", query=True)
    if exists != 't':
        return
    count = common.db("SELECT (SELECT count(*) FROM grading_submissions WHERE status IN('queued','running'))"
                      "+(SELECT count(*) FROM expert_grading_jobs WHERE state IN('queued','pending','unknown'));", query=True)
    if count != '0':
        raise LaunchError('Есть незавершённые проверки. Дождись их завершения и повтори запуск.')


def ensure_database_running(base, project, owner, env, log):
    """Resume only the existing owned DB, without changing its image or config."""
    ids = output(base+['ps','-aq','postgres'],cwd=owner).split()
    if len(ids) != 1:
        raise LaunchError('Нужен один существующий PostgreSQL-контейнер; инфраструктура сохранена.')
    container = ids[0]
    template = ('{{index .Config.Labels "com.docker.compose.project"}}\n'
                '{{index .Config.Labels "com.docker.compose.service"}}\n'
                '{{index .Config.Labels "com.docker.compose.project.working_dir"}}\n'
                '{{.State.Status}}\n{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}\n{{.Image}}')
    def inspect():
        parts = output(['docker','inspect','--format',template,container]).splitlines()
        if (len(parts) != 6 or parts[:2] != [project,'postgres']
                or choose_owner(ROOT,[parts[2]]) != owner):
            raise LaunchError('Владелец PostgreSQL не совпадает; контейнер сохранён.')
        return parts[3:]
    status, health, image = inspect()
    if health == 'unhealthy' or status not in ('running','exited','created'):
        raise LaunchError('PostgreSQL не готов; инфраструктура сохранена без пересоздания.')
    if status in ('exited','created'):
        say('Запускаю прежний PostgreSQL для проверки очереди; его образ и настройки сохраняются.')
        run(['docker','start',container],env=env,log=log)
    deadline = time.monotonic() + 60
    while True:
        status, health, actual_image = inspect()
        if actual_image != image or status != 'running' or health not in ('healthy','starting'):
            raise LaunchError('PostgreSQL не готов; дальнейшее обновление стенда остановлено.')
        if health == 'healthy':
            return
        if time.monotonic() >= deadline:
            raise LaunchError('PostgreSQL не стал healthy за 60 секунд; остальные службы сохранены.')
        time.sleep(.2)


def is_frontend_process(front, cwd, command):
    location = Path(cwd).resolve()
    root = front.resolve().parents[2]
    owned = location.is_relative_to(front.resolve()) or (
        any(location.is_relative_to(parent/'.testing-local') for parent in (root, root.parent)) and
        location.parts[-3:] == ('frontend','.next','standalone'))
    return (owned and
            (command.startswith('next-server (v') or
             ('node' in command and any(part in command for part in ('next','server.js')))))


def frontend_owner(port):
    result = subprocess.run(['lsof','-nP','-t',f'-iTCP:{port}','-sTCP:LISTEN'], capture_output=True, text=True)
    pids = set(result.stdout.split())
    if not pids:
        return None
    if len(pids) != 1:
        raise LaunchError(f'Неоднозначный владелец порта {port}; процессы сохранены.')
    pid = int(pids.pop())
    cwd = next((line[1:] for line in output(['lsof','-a','-p',pid,'-d','cwd','-Fn']).splitlines() if line.startswith('n')), '')
    command = output(['ps','-p',pid,'-o','args='])
    if not cwd or not is_frontend_process(FRONT, Path(cwd), command):
        raise LaunchError(f'Порт {port} занят другим приложением; оно не остановлено.')
    return pid


def stop_frontend(port):
    pid = frontend_owner(port)
    if pid is None:
        return
    # A Next dev worker has a supervising Node process in the same checkout.
    parent = int(output(['ps','-p',pid,'-o','ppid=']))
    parent_command = output(['ps','-p',parent,'-o','args='])
    if 'node' in parent_command and ('next dev' in parent_command or 'next start' in parent_command):
        parent_cwd = output(['lsof','-a','-p',parent,'-d','cwd','-Fn'])
        if 'n'+str(FRONT) in parent_cwd.splitlines():
            os.kill(parent, signal.SIGTERM)
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    for _ in range(50):
        with socket.socket() as sock:
            if sock.connect_ex(('127.0.0.1',port)) != 0:
                return
        time.sleep(.1)
    raise LaunchError(f'Старый frontend не освободил порт {port}.')


def check_sites(port):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for host, path in SITE_ROUTES:
        request = urllib.request.Request(f'http://127.0.0.1:{port}{path}', headers={'Host':f'{host}.localhost:{port}'})
        with opener.open(request, timeout=20) as response:
            if response.status != 200:
                raise LaunchError(f'Кабинет {host} не открылся.')


def say(text):
    print(text, flush=True)


def reusable_build(state, provenance, snapshot):
    try:
        proof = provenance.current_build(current_source=False)
        if proof['sourceSnapshot'] != snapshot:
            return None
        server = Path(proof['frontendBuild'])
        build = server.parents[2]
        recipe = build/BUILD_RECIPE
        if (build.parent != state or not BUILD_NAME.fullmatch(build.name)
                or build.is_symlink() or server.resolve() != server
                or server != build/'frontend/.next/standalone'
                or proof['aiExport'] != str(build/'ai')
                or proof['composeOverride'] != str(build/'images.compose.json')
                or recipe.is_symlink()
                or hashlib.sha256(recipe.read_bytes()).hexdigest() != snapshot['controls'][COMPOSE_SOURCE]
                or (server/'server.js').is_symlink() or not (server/'server.js').is_file()):
            return None
        return build, proof
    except (RuntimeError, ValueError, OSError, KeyError, TypeError, IndexError,
            subprocess.CalledProcessError):
        return None


def build_is_running(proof, provenance, mode, frontend_pid, port):
    if frontend_pid is None or frontend_pid != proof.get('frontendPid') or mode != proof.get('providerMode'):
        return False
    try:
        if provenance.running_ids() != proof['images']:
            return False
        check_sites(port)
    except (RuntimeError, OSError, subprocess.CalledProcessError):
        return False
    return True


def clean_builds(state, current):
    for build in state.iterdir():
        if build != current and BUILD_NAME.fullmatch(build.name) and not build.is_symlink() and build.is_dir():
            shutil.rmtree(build)


def stop_candidate_frontend(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def discard_candidate(build, log):
    frontend_log = build/'frontend.log'
    if frontend_log.is_file():
        with frontend_log.open('rb') as source, log.open('ab') as target:
            shutil.copyfileobj(source, target)
    shutil.rmtree(build)


def build_saved_files(build, before, project, image_label, front_env, log):
    recipe = (ROOT/COMPOSE_SOURCE).read_bytes()
    assert_snapshot(before['controls'][COMPOSE_SOURCE], hashlib.sha256(recipe).hexdigest())
    (build/BUILD_RECIPE).write_bytes(recipe)
    exporter = load_module(ROOT/'scripts/build_runtime.py', 'workspace_exporter')
    with tempfile.TemporaryDirectory(prefix='botai-working-tree-') as temporary:
        exported = Path(temporary)/'ai'
        hashes = exporter.export_runtime(exported, ROOT)
        shutil.move(exported, build/'ai')
    assert_snapshot(hashes, before['ai'])
    say('Собираю AI, backend и PDF renderer.')
    for service, cwd, options in (
        ('ai', build/'ai', []),
        ('backend', APP/'backend', ['--target','runtime','-f','Dockerfile.integration']),
        ('pdf-renderer', APP/'backend', ['-f','renderer/pdf/Dockerfile']),
    ):
        run(['docker','build','--label',image_label,'-t',project+'-'+service,*options,'.'], cwd=cwd, log=log)
    images = {name:output(['docker','image','inspect','--format','{{.Id}}',project+'-'+name])
              for name in ('ai','backend','pdf-renderer')}
    say('Собираю frontend трёх кабинетов.')
    # Next writes generated files into its source tree. Keep only the standalone output.
    with tempfile.TemporaryDirectory(prefix='.frontend-', dir=build) as temporary:
        front_source = Path(temporary)/'frontend'

        def ignore_generated(directory, names):
            return [name for name in names if name in IGNORED or name.startswith(('.next','.env'))
                    or name in ('next-env.d.ts','.DS_Store') or name.endswith(('.pyc','.tsbuildinfo'))]

        shutil.copytree(FRONT, front_source, ignore=ignore_generated)
        assert_snapshot(before['frontend'], fingerprint(front_source))
        run(['npm','ci','--no-audit','--no-fund'], cwd=front_source, env={**front_env,'HUSKY':'0'}, log=log)
        run([front_source/'node_modules/.bin/next','build','--webpack'], cwd=front_source, env=front_env, log=log)
        dist = front_source/'.next'
        standalone = dist/'standalone'
        shutil.copytree(front_source/'public', standalone/'public', dirs_exist_ok=True)
        shutil.copytree(dist/'static', standalone/'.next/static', dirs_exist_ok=True)
        server = build/'frontend/.next/standalone'
        server.parent.mkdir(parents=True)
        standalone.rename(server)
    return images


def cleanup_after_launch(state, build, project, images, image_label, log):
    try:
        clean_builds(state, build)
        for service, image in images.items():
            run(['docker','image','tag',image,project+'-'+service], log=log)
        run(['docker','image','prune','--force','--filter','label='+image_label], log=log)
    except (LaunchError, OSError) as exc:
        say(f'Стенд готов, очистка сборок завершилась с ошибкой: {exc}')


def report_sites(port, runtime):
    say('Готово. Сайты работают в фоне; терминал можно закрыть.')
    for host,path in SITE_ROUTES:
        say(f'http://{host}.localhost:{port}{path}')
    say(f'Аккаунты: {runtime / "credentials.json"}\nПроверки модели автоматически не запускались.')


def main(argv=None):
    parser = argparse.ArgumentParser(description='Собрать текущие сохранённые файлы и поднять три кабинета BotAI.')
    parser.add_argument('--instance', choices=PROFILES, default='default')
    args = parser.parse_args(argv)
    if sys.version_info < (3,9):
        raise LaunchError('Нужен Python 3.9 или новее.')
    for binary in ('docker','node','npm','lsof'):
        if not shutil.which(binary):
            raise LaunchError(f'Не найдена команда {binary}. Установи её и повтори запуск.')
    if int(output(['node','--version']).lstrip('v').split('.')[0]) < 22:
        raise LaunchError('Нужен Node.js 22 или новее.')
    endpoint = output(['docker','context','inspect','--format','{{(index .Endpoints "docker").Host}}'])
    if not endpoint.startswith('unix://') or not os.environ.get('DOCKER_HOST','unix://').startswith('unix://'):
        raise LaunchError('Разрешён только локальный Docker через Unix socket.')
    output(['docker','info','--format','{{.ServerVersion}}'])
    output(['docker','compose','version'])
    profile = PROFILES[args.instance]
    project = profile.project
    port, api_port, mail_port = profile.frontend_port, profile.api_port, profile.mail_port
    state = ROOT/'.testing-local'/args.instance
    if state.parent.is_symlink() or state.is_symlink():
        raise LaunchError('Папка сборок должна находиться внутри текущего проекта.')
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = os.fdopen(os.open(state.parent/'launch.lock', os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600), 'a')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise LaunchError('Сборка этого стенда уже запущена.') from None
    owner, ids = discover_runtime_owner(ROOT, args.instance)
    runtime = owner/profile.runtime_relative
    frontend_pid = frontend_owner(port)
    owned_ports = set()
    for cid in ids:
        bindings = json.loads(output(['docker','inspect','--format','{{json .NetworkSettings.Ports}}',cid]))
        owned_ports.update(int(item['HostPort']) for values in bindings.values() for item in values or [])
    for number in (api_port,mail_port):
        with socket.socket() as sock:
            if sock.connect_ex(('127.0.0.1',number)) == 0 and number not in owned_ports:
                raise LaunchError(f'Порт {number} занят другим приложением; оно сохранено.')
    log = state/'launch.log'
    os.close(os.open(log, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_TRUNC, 0o600))
    env = {**os.environ,'B2B_LOCAL_INSTANCE':args.instance,'B2B_RUNTIME_OWNER':str(owner)}
    # common.py reads only the selected local profile; keep its private state in place.
    os.environ['B2B_LOCAL_INSTANCE'] = args.instance
    os.environ['B2B_RUNTIME_OWNER'] = str(owner)
    scripts = APP/'backend/scripts/b2b-local'
    sys.path.insert(0, str(scripts))
    common = load_module(scripts/'common.py','common')
    provenance = load_module(scripts/'provenance.py','provenance')
    common.assert_local_docker()
    run([sys.executable, scripts/'init.py'], cwd=APP/'backend', env=env, log=log)
    common.assert_isolated()
    runtime_lock = common.runtime_lock()
    mode, config = provider_config(runtime)
    common.assert_project_owner()
    run([sys.executable,scripts/'check.py','--mode',mode], cwd=APP/'backend', env=env, log=log)
    base = [scripts/'compose.sh']
    for path in config:
        base += ['-f',path]
    say(f'Исходники: {ROOT}\nРежим провайдера: {mode}. Лог: {log}')
    before = source_snapshot(ROOT)
    image_label = 'local.botai.build=' + hashlib.sha256(f'{ROOT}:{args.instance}'.encode()).hexdigest()
    front_env = {**env,'NEXT_DIST_DIR':'.next','NEXT_PUBLIC_APP_ENV':'local',
                 'NEXT_PUBLIC_API_MOCK':'0','BACKEND_URL':f'http://127.0.0.1:{api_port}'}
    cached = reusable_build(state, provenance, before)
    if cached and build_is_running(cached[1], provenance, mode, frontend_pid, port):
        run([sys.executable,scripts/API_SMOKE_SCRIPT], cwd=APP/'backend', env=env, log=log)
        assert_snapshot(before, source_snapshot(ROOT))
        say('Актуальная сборка уже запущена.')
        cleanup_after_launch(state, cached[0], project, cached[1]['images'], image_label, log)
        report_sites(port, runtime)
        return
    with ExitStack() as failed_candidate:
        if cached:
            build, proof = cached
            images = proof['images']
            say('Использую актуальную сборку.')
        else:
            stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:6]
            build = state/stamp
            build.mkdir(mode=0o700)
            failed_candidate.callback(discard_candidate, build, log)
            images = build_saved_files(build, before, project, image_label, front_env, log)
        assert_snapshot(before, source_snapshot(ROOT))
        pins = build/'images.compose.json'
        provenance.write_state(pins, image_override(images))
        command = [base[0], '--saved-recipe', build/BUILD_RECIPE, *base[1:], '-f', pins]
        server = build/'frontend/.next/standalone'
        say('Поднимаю службы; существующие аккаунты и работы сохраняются.')
        running_backend = ''
        if ids:
            ensure_database_running(base, project, owner, env, log)
            # SharedGradingQueue uses this DB admission lock for both photo and
            # expert enqueue. Hold it until the old backend can no longer admit work.
            stop_attempted = False
            try:
                with common.pause_admission():
                    ensure_idle(common)
                    running_backend = output(base+['ps','-q','--status','running','backend'],cwd=owner)
                    if running_backend:
                        stop_attempted = True
                        run(base+['stop','backend'], cwd=owner, env=env, log=log)
                    ensure_idle(common)
            except BaseException:
                if stop_attempted:
                    run(['docker','start',running_backend], log=log)
                raise
        try:
            run(command+['pull','postgres','garage','mailpit'], cwd=owner, env=env, log=log)
            assert_snapshot(before, source_snapshot(ROOT))
        except BaseException:
            if running_backend:
                run(['docker','start',running_backend], log=log)
            raise
        run(command+['up','-d','--no-build','--pull','never','--wait','--wait-timeout','180',
                     'postgres','garage','mailpit'], cwd=owner, env=env, log=log)
        if not ids:
            # Fresh containers may attach existing volumes. No backend is admitting
            # work yet, so inspect the newly accessible DB before starting workers.
            ensure_idle(common)
        run(command+['up','-d','--no-build','--pull','never','--wait','--wait-timeout','180',
                     'ai','pdf-renderer','backend'], cwd=owner, env=env, log=log)
        run(command+['exec','-T','garage','/garage','bucket','set-quotas','botai',
                     '--max-size','1GiB','--max-objects','1000'], cwd=owner, env=env, log=log)
        if not (runtime/'fixtures.json').exists():
            helper = load_module(APP/'run.py','workspace_fixture_launcher')
            helper.BACK,helper.RUNTIME = APP/'backend',runtime
            helper.fixtures(ai_image=images['ai'])
            run([sys.executable,scripts/'seed.py'], cwd=APP/'backend', env=env, log=log)
            run(command+['up','-d','--no-deps','--no-build','--pull','never','--force-recreate','--wait','backend'], cwd=owner, env=env, log=log)
        run([sys.executable,scripts/API_SMOKE_SCRIPT], cwd=APP/'backend', env=env, log=log)
        stop_frontend(port)
        frontend_log_path = build/'frontend.log'
        failure_log = frontend_log_path if cached else log
        with frontend_log_path.open('ab') as frontend_log:
            process = subprocess.Popen([shutil.which('node'),str(server/'server.js')],cwd=server,
                env={**front_env,'PORT':str(port),'HOSTNAME':'127.0.0.1'},stdin=subprocess.DEVNULL,
                stdout=frontend_log,stderr=frontend_log,start_new_session=True)
        failed_candidate.callback(stop_candidate_frontend, process)
        for _ in range(50):
            if process.poll() is not None:
                raise LaunchError(f'Frontend завершился. Лог: {failure_log}')
            try:
                check_sites(port)
                break
            except (OSError,LaunchError):
                time.sleep(.2)
        else:
            raise LaunchError(f'Frontend не ответил. Лог: {failure_log}')
        # Verify the actual running images, not merely successful Docker build output.
        for name,expected in images.items():
            cid = output(command+['ps','-q',name],cwd=owner)
            if output(['docker','inspect','--format','{{.Image}}',cid]) != expected:
                raise LaunchError(f'Запущен другой образ {name}.')
        proof = provenance.make_proof(before, images, build/'ai', providerMode=mode,
            frontendPid=process.pid, frontendBuild=str(server), composeOverride=str(pins), modelCalls=0)
        # Check the newly running build against its captured inputs. Future
        # saved edits invalidate cache reuse, not the record of what was started.
        provenance.verify_proof(proof, current_source=False)
        provenance.write_state(runtime/'build-proof.json', proof)
        failed_candidate.pop_all()
    cleanup_after_launch(state, build, project, images, image_label, log)
    report_sites(port, runtime)


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, OSError, ValueError) as exc:
        print(f'Ошибка: {exc}',file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print('\nЗапуск прерван. Существующие данные сохранены.',file=sys.stderr)
        sys.exit(130)
