#!/usr/bin/env python3
"""Build the saved working tree and start all three local cabinets (Python 3.9+)."""
from __future__ import annotations

import argparse
import datetime
import fcntl
import hashlib
import importlib.util
import json
import os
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
        'run_testing.py', 'scripts/build_runtime.py', 'testing/app/run.py', 'testing/app/verify_flow.py')}
    return {'ai': ai, 'frontend': fingerprint(root/'testing/app/frontend'),
            'backend': fingerprint(root/'testing/app/backend'), 'controls': controls}


def choose_owner(root, owners):
    current = root/'testing/app/backend'
    legacy = root.parent/'botai-back'
    if not owners:
        return current
    if any(not value for value in owners):
        raise LaunchError('У локального Docker-проекта неизвестный владелец.')
    old_current = root/'Testing/App/backend'
    unique = {current.resolve() if Path(value) == old_current else Path(value).resolve() for value in owners}
    if len(unique) != 1 or not unique <= {current.resolve(), legacy.resolve()}:
        raise LaunchError('Этот Docker-проект занят другим клоном. Используй --instance partner-check.')
    return unique.pop()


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
    owned = location.is_relative_to(front.resolve()) or (
        location.is_relative_to(front.resolve().parents[2]/'.testing-local') and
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


def main(argv=None):
    parser = argparse.ArgumentParser(description='Собрать текущие сохранённые файлы и поднять три кабинета BotAI.')
    parser.add_argument('--instance', choices=['default','partner-check'], default='default')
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
    suffix = '' if args.instance == 'default' else '-partner-check'
    project = 'botai-b2b-local'+suffix
    port = 13004 if not suffix else 13014
    api_port = 18086 if not suffix else 18096
    mail_port = 18027 if not suffix else 18037
    state = ROOT/'.testing-local'/args.instance
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = (state.parent/'launch.lock').open('a')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise LaunchError('Сборка этого стенда уже запущена.') from None
    ids = output(['docker','ps','-aq','--filter','label=com.docker.compose.project='+project]).split()
    owners = [output(['docker','inspect','--format','{{index .Config.Labels "com.docker.compose.project.working_dir"}}',cid]) for cid in ids]
    owner = choose_owner(ROOT, owners)
    runtime = owner/('runtime/b2b-local'+suffix)
    frontend_owner(port)
    owned_ports = set()
    for cid in ids:
        bindings = json.loads(output(['docker','inspect','--format','{{json .NetworkSettings.Ports}}',cid]))
        owned_ports.update(int(item['HostPort']) for values in bindings.values() for item in values or [])
    for number in (api_port,mail_port):
        with socket.socket() as sock:
            if sock.connect_ex(('127.0.0.1',number)) == 0 and number not in owned_ports:
                raise LaunchError(f'Порт {number} занят другим приложением; оно сохранено.')
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:6]
    build = state/stamp
    build.mkdir(mode=0o700)
    log = build/'build.log'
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
    say('1/5 Сохраняю снимок текущих файлов; коммит не требуется.')
    exporter = load_module(ROOT/'scripts/build_runtime.py','workspace_exporter')
    with tempfile.TemporaryDirectory(prefix='botai-working-tree-') as temporary:
        exported = Path(temporary)/'ai'
        hashes = exporter.export_runtime(exported, ROOT)
        shutil.copytree(exported, build/'ai')
    def snapshot():
        return source_snapshot(ROOT)
    before = snapshot()
    assert_snapshot(hashes,before['ai'])
    say('2/5 Собираю AI и backend из этого репозитория.')
    run(['docker','build','-t',project+'-ai',build/'ai'], log=log)
    run(['docker','build','--target','runtime','-f','Dockerfile.integration','-t',project+'-backend','.'], cwd=APP/'backend', log=log)
    run(['docker','build','-f','renderer/pdf/Dockerfile','-t',project+'-pdf-renderer','.'], cwd=APP/'backend', log=log)
    images = {name:output(['docker','image','inspect','--format','{{.Id}}',project+'-'+name]) for name in ('ai','backend','pdf-renderer')}
    say('3/5 Собираю frontend и три кабинета.')
    # Next rewrites tsconfig/next-env. Let it do so only in this private copy.
    front_source = build/'frontend'
    def ignore_generated(directory, names):
        return [name for name in names if name in IGNORED or name.startswith(('.next','.env'))
                or name in ('next-env.d.ts','.DS_Store') or name.endswith(('.pyc','.tsbuildinfo'))]
    shutil.copytree(FRONT, front_source, ignore=ignore_generated)
    assert_snapshot(before['frontend'],fingerprint(front_source))
    run(['npm','ci','--no-audit','--no-fund'], cwd=front_source, env={**env,'HUSKY':'0'}, log=log)
    dist_name = '.next'
    front_env = {**env,'NEXT_DIST_DIR':dist_name,'NEXT_PUBLIC_APP_ENV':'local',
                 'NEXT_PUBLIC_API_MOCK':'0','BACKEND_URL':f'http://127.0.0.1:{api_port}'}
    run([front_source/'node_modules/.bin/next','build','--webpack'], cwd=front_source, env=front_env, log=log)
    dist = front_source/dist_name
    server = dist/'standalone'
    shutil.copytree(front_source/'public',server/'public',dirs_exist_ok=True)
    shutil.copytree(dist/'static',server/dist_name/'static',dirs_exist_ok=True)
    assert_snapshot(before,snapshot())
    pins = build/'images.compose.json'
    pins.write_text(json.dumps(image_override(images),indent=2)+'\n')
    command = base+['-f',pins]
    say('4/5 Поднимаю службы; существующие аккаунты и работы сохраняются.')
    if ids:
        ensure_database_running(base, project, owner, env, log)
        # SharedGradingQueue uses this DB admission lock for both photo and
        # expert enqueue. Hold it until the old backend can no longer admit work.
        running_backend = ''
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
    run(command+['pull','postgres','garage','mailpit'], cwd=owner, env=env, log=log)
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
    assert_snapshot(before,snapshot())
    stop_frontend(port)
    with (build/'frontend.log').open('ab') as frontend_log:
        process = subprocess.Popen([shutil.which('node'),str(server/'server.js')],cwd=server,
            env={**front_env,'PORT':str(port),'HOSTNAME':'127.0.0.1'},stdin=subprocess.DEVNULL,
            stdout=frontend_log,stderr=frontend_log,start_new_session=True)
    for _ in range(50):
        if process.poll() is not None:
            raise LaunchError(f'Frontend завершился. Лог: {build / "frontend.log"}')
        try:
            check_sites(port)
            break
        except (OSError,LaunchError):
            time.sleep(.2)
    else:
        raise LaunchError(f'Frontend не ответил. Лог: {build / "frontend.log"}')
    # Verify the actual running images, not merely successful Docker build output.
    for name,expected in images.items():
        cid = output(command+['ps','-q',name],cwd=owner)
        if output(['docker','inspect','--format','{{.Image}}',cid]) != expected:
            raise LaunchError(f'Запущен другой образ {name}.')
    assert_snapshot(before,snapshot())
    proof = provenance.make_proof(before, images, build/'ai', providerMode=mode,
        frontendPid=process.pid, frontendBuild=str(server), composeOverride=str(pins), modelCalls=0)
    provenance.verify_proof(proof)
    provenance.write_state(runtime/'build-proof.json', proof)
    say('5/5 Готово. Сайты работают в фоне; терминал можно закрыть.')
    for host,path in SITE_ROUTES:
        say(f'http://{host}.localhost:{port}{path}')
    say(f'Аккаунты: {runtime / "credentials.json"}\nПроверки модели автоматически не запускались.')


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, OSError, ValueError) as exc:
        print(f'Ошибка: {exc}',file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print('\nЗапуск прерван. Существующие данные сохранены.',file=sys.stderr)
        sys.exit(130)
