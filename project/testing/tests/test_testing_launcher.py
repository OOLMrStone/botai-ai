"""Working-tree startup preserves local data and never dispatches model checks."""
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('testing_launcher', ROOT/'run_testing.py')
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


def test_source_snapshot_uses_saved_uncommitted_files_and_ignores_builds(tmp_path):
    (tmp_path/'src').mkdir()
    source = tmp_path/'src/page.tsx'
    source.write_text('first')
    (tmp_path/'.next-old').mkdir()
    (tmp_path/'.next-old/cache').write_text('generated')
    before = launcher.fingerprint(tmp_path)
    (tmp_path/'.next-old/cache').write_text('different generated cache')
    (tmp_path/'next-env.d.ts').write_text('generated Next.js type imports')
    assert launcher.fingerprint(tmp_path) == before
    source.write_text('unsaved-to-Git but saved-to-disk')
    assert launcher.fingerprint(tmp_path) != before


def test_snapshot_rejects_unexpected_symlinks(tmp_path):
    (tmp_path/'src').mkdir()
    (tmp_path/'src/secret').symlink_to('/etc/passwd')
    with pytest.raises(launcher.LaunchError):
        launcher.fingerprint(tmp_path)


@pytest.mark.parametrize('mode', ['mock', 'live'])
def test_provider_mode_is_preserved_and_private_override_never_logged(tmp_path, mode):
    (tmp_path/'provider-mode.json').write_text(json.dumps({'mode':mode}))
    (tmp_path/'provider-switch.json').write_text('{"state":"succeeded"}')
    override = tmp_path/'live.compose.json'
    override.write_text('{"secret":"not-for-logs"}')
    selected, paths = launcher.provider_config(tmp_path)
    assert selected == mode
    assert paths == ([override] if mode == 'live' else [])


@pytest.mark.parametrize('value', ['unknown', 'switching', 'failed_stopped'])
def test_incomplete_provider_state_cannot_silently_fall_back_to_mock(tmp_path,value):
    (tmp_path/'provider-switch.json').write_text(json.dumps({'state':value}))
    with pytest.raises(launcher.LaunchError):
        launcher.provider_config(tmp_path)


def test_fresh_launch_defaults_to_mock_even_when_key_exists(tmp_path):
    (tmp_path/'provider-key.json').write_text('{"apiKey":"private"}')
    assert launcher.provider_config(tmp_path) == ('mock', [])


def test_live_configuration_must_exist(tmp_path):
    (tmp_path/'provider-mode.json').write_text('{"mode":"live"}')
    with pytest.raises(launcher.LaunchError):
        launcher.provider_config(tmp_path)


def test_only_current_checkout_or_known_legacy_owner_can_be_reused(tmp_path):
    root = tmp_path/'botai-ai/project'
    current = root/'testing/app/backend'
    legacy = root.parent.parent/'botai-back'
    assert launcher.choose_owner(root, []) == current
    assert launcher.choose_owner(root, [str(current)]) == current
    assert launcher.choose_owner(root, [str(root.parent/'Testing/App/backend')]) == current
    assert launcher.choose_owner(root, [str(root.parent/'testing/app/backend')]) == current
    assert launcher.choose_owner(root, [str(legacy)]) == legacy
    for paths in ([str(tmp_path/'unrelated')], [str(current),str(legacy)], ['']):
        with pytest.raises(launcher.LaunchError):
            launcher.choose_owner(root, paths)


def test_moved_checkout_preserves_private_runtime_at_previous_location(tmp_path):
    root = tmp_path/'botai-ai/project'
    previous = root.parent/'testing/app/backend'
    (previous/'runtime/b2b-local').mkdir(parents=True)
    (previous/'runtime/b2b-local/provider-mode.json').write_text('{"mode":"live"}')
    (previous/'runtime/b2b-local/live.compose.json').write_text('{}')
    owner = launcher.choose_owner(root, [str(previous)])
    assert owner == previous
    assert launcher.provider_config(owner/'runtime/b2b-local')[0] == 'live'
    assert launcher.choose_owner(root, []) == previous
    assert launcher.choose_owner(root, [], instance='partner-check') == root/'testing/app/backend'


def test_frontend_ownership_rejects_another_project(tmp_path):
    front = tmp_path/'testing/app/frontend'
    assert launcher.is_frontend_process(front, front, 'node next dev --port 13004')
    assert launcher.is_frontend_process(front, front/'.next-a/standalone', 'node server.js')
    assert launcher.is_frontend_process(front, front/'.next-a/standalone', 'next-server (v16.3.8)')
    assert launcher.is_frontend_process(front, tmp_path/'.testing-local/default/build/frontend/.next/standalone', 'next-server (v16.3.8)')
    assert not launcher.is_frontend_process(front, tmp_path/'other', 'node next dev')
    assert not launcher.is_frontend_process(front, front, 'python server.py')


def test_new_images_are_pinned_without_changing_provider_environment():
    images = {name:'sha256:'+str(i)*64 for i,name in enumerate(('ai','backend','pdf-renderer'),1)}
    override = launcher.image_override(images)
    assert override == {'services':{name:{'image':image,'pull_policy':'never'} for name,image in images.items()}}
    assert 'environment' not in json.dumps(override)


def test_launch_guard_refuses_active_grading_before_restart():
    class Common:
        def db(self, sql, **kwargs):
            if 'to_regclass' in sql:
                return 't'
            return '1'
    with pytest.raises(launcher.LaunchError, match='провер'):
        launcher.ensure_idle(Common())


def test_source_change_blocks_switch_to_candidate():
    with pytest.raises(launcher.LaunchError, match='изменились'):
        launcher.assert_snapshot({'a':'old'}, {'a':'new'})


def test_checks_use_read_only_http_routes_and_not_grading_dispatch():
    routes = launcher.SITE_ROUTES
    assert routes == (('student','/school'),('expert','/grade'),('dev','/grade/dev'))
    assert launcher.API_SMOKE_SCRIPT == 'smoke-read.py'


def test_runtime_snapshot_covers_requirements_and_build_recipe(tmp_path):
    (tmp_path/'scripts/deploy').mkdir(parents=True)
    (tmp_path/'api').mkdir()
    (tmp_path/'api/main.py').write_text('application')
    (tmp_path/'requirements.txt').write_text('runtime dependency')
    (tmp_path/'scripts/Dockerfile.runtime').write_text('build recipe')
    (tmp_path/'scripts/deploy/docker-compose.prod.yml').write_text('compose config')
    names = ['api/main.py', 'requirements.txt', 'Dockerfile', 'deploy/docker-compose.prod.yml']
    before = launcher.runtime_snapshot(tmp_path, names)
    assert set(before) == set(names)
    (tmp_path/'requirements.txt').write_text('changed dependency')
    assert launcher.runtime_snapshot(tmp_path, names) != before
    with pytest.raises(launcher.LaunchError):
        launcher.runtime_snapshot(tmp_path, ['../private'])


def controls(monkeypatch):
    import sys
    folder = ROOT/'testing/app/backend/scripts/b2b-local'
    monkeypatch.syspath_prepend(str(folder))
    for name in ('common', 'provenance'):
        monkeypatch.delitem(sys.modules, name, raising=False)
    return launcher.load_module(folder/'provenance.py', 'provenance')


def test_working_tree_proof_requires_no_git_approval_and_binds_export(tmp_path, monkeypatch):
    provenance = controls(monkeypatch)
    monkeypatch.setattr(provenance, 'RUNTIME', tmp_path)
    monkeypatch.setattr(provenance, 'SOURCE', ROOT)
    monkeypatch.setattr(provenance, 'OWNER', ROOT/'testing/app/backend')
    snapshot = {'ai': {'api/main.py': 'saved'}, 'backend': 'b', 'frontend': 'f', 'controls': 'c'}
    monkeypatch.setattr(provenance, 'source_snapshot', lambda: snapshot)
    monkeypatch.setattr(provenance, 'verify_export', lambda path: 'export-digest')
    monkeypatch.setattr(provenance.subprocess, 'check_output', lambda cmd, **kw: cmd[-1]+'\n')
    images = {name: 'sha256:'+str(i)*64 for i, name in enumerate(provenance.SERVICES, 1)}
    proof = provenance.make_proof(snapshot, images, tmp_path/'ai')
    provenance.write_state(tmp_path/'build-proof.json', proof)
    assert provenance.current_build()['images'] == images
    assert not (tmp_path/'ai-approval.json').exists()
    snapshot['ai']['api/main.py'] = 'changed saved file'
    with pytest.raises(RuntimeError, match='sources differ'):
        provenance.current_build()
    assert provenance.current_build(current_source=False)['images'] == images


def test_disable_live_never_selects_old_accepted_images(tmp_path, monkeypatch):
    provenance = controls(monkeypatch)
    module = launcher.load_module(ROOT/'testing/app/backend/scripts/b2b-local/provider-mode.py', 'mode_under_test')
    monkeypatch.setattr(module, 'RUNTIME', tmp_path)
    for attribute, filename in [('MODE', 'provider-mode.json'), ('SWITCH', 'provider-switch.json'), ('OVERRIDE', 'live.compose.json')]:
        monkeypatch.setattr(module, attribute, tmp_path/filename)
    current = {'buildId': 'new-build', 'images': {name:'sha256:current-'+name for name in provenance.SERVICES}}
    (tmp_path/'accepted-build.json').write_text(json.dumps({'buildId':'old-build', 'images':{'ai':'sha256:old'}}))
    monkeypatch.setattr(module, 'current_build', lambda **kw: current)
    monkeypatch.setattr(module, 'assert_local_docker', lambda: None)
    monkeypatch.setattr(module, 'assert_project_owner', lambda: None)
    monkeypatch.setattr(module, 'idle', lambda mode: None)
    monkeypatch.setattr(module, 'running_ids', lambda **kw: current['images'])
    monkeypatch.setattr(module, 'write_state', lambda path, value: path.write_text(json.dumps(value)))
    chosen = []
    monkeypatch.setattr(module, 'image_override', lambda proof, path: chosen.append(proof['images']) or path)
    monkeypatch.setattr(module.subprocess, 'run', lambda *args, **kw: None)
    module.apply('mock', None)
    assert chosen == [current['images']]
    assert json.loads(module.MODE.read_text())['buildId'] == 'new-build'


def test_live_rejects_acceptance_for_previous_build(tmp_path, monkeypatch):
    controls(monkeypatch)
    module = launcher.load_module(ROOT/'testing/app/backend/scripts/b2b-local/provider-mode.py', 'mode_under_test')
    monkeypatch.setattr(module, 'RUNTIME', tmp_path)
    monkeypatch.setattr(module, 'current_build', lambda **kw: {'buildId':'new', 'images':{}})
    monkeypatch.setattr(module, 'assert_local_docker', lambda: None)
    monkeypatch.setattr(module, 'assert_project_owner', lambda: None)
    monkeypatch.setattr(module, 'running_ids', lambda **kw: {})
    (tmp_path/'accepted-build.json').write_text('{"buildId":"old", "securityReviewed":true}')
    with pytest.raises(RuntimeError, match='current build'):
        module.apply('live', 'new')


def test_app_up_is_the_same_saved_file_launcher(monkeypatch):
    from types import SimpleNamespace
    app = launcher.load_module(ROOT/'testing/app/run.py', 'app_launcher')
    monkeypatch.setattr(app, 'ARGS', SimpleNamespace(instance='partner-check'), raising=False)
    calls = []
    monkeypatch.setattr(app, 'run', lambda args, **kw: calls.append(args))
    app.up()
    assert len(calls) == 1
    assert calls[0][1:] == [ROOT/'run_testing.py', '--instance', 'partner-check']


@pytest.mark.parametrize('instance,runtime_name,ports', [
    ('default', 'b2b-local', (13004, 18086)),
    ('partner-check', 'b2b-local-partner-check', (13014, 18096)),
])
def test_sibling_owner_keeps_current_control_scripts(tmp_path, monkeypatch, instance, runtime_name, ports):
    from types import SimpleNamespace
    app = launcher.load_module(ROOT/'testing/app/run.py', 'app_launcher')
    root = tmp_path/'botai-ai/project'
    owner = tmp_path/'botai-back'
    monkeypatch.setattr(app, 'AI', root)
    monkeypatch.setattr(app, 'APP', root/'testing/app')
    monkeypatch.setattr(app, 'ARGS', SimpleNamespace(instance=instance), raising=False)
    monkeypatch.setenv('B2B_RUNTIME_OWNER', str(ROOT/'testing/app/backend'))
    monkeypatch.setattr(app.shutil, 'which', lambda name: name)
    commands = []

    def output(args, **kw):
        commands.append(args)
        return 'container' if args[1] == 'ps' else str(owner)

    monkeypatch.setattr(app.launcher, 'output', output)
    monkeypatch.setattr(app, 'run', lambda args, **kw: commands.append(args))
    app.configure_runtime()
    assert commands[0][-1] == f'label=com.docker.compose.project=botai-{runtime_name}'
    assert app.BACK == root/'testing/app/backend'
    assert app.RUNTIME == owner/'runtime'/runtime_name
    assert (app.PORT, app.API_PORT) == ports
    app.backend_script('check.py')
    assert commands[-1][1] == root/'testing/app/backend/scripts/b2b-local/check.py'
    assert app.os.environ['B2B_RUNTIME_OWNER'] == str(owner)


def test_renderer_sources_are_bound_but_generated_builds_are_not(tmp_path):
    renderer = tmp_path/'renderer/pdf'
    renderer.mkdir(parents=True)
    source = renderer/'Dockerfile'
    source.write_text('source-v1')
    before = launcher.fingerprint(tmp_path)
    (renderer/'build').mkdir()
    (renderer/'build/output.jar').write_bytes(b'generated')
    assert launcher.fingerprint(tmp_path) == before
    source.write_text('source-v2')
    assert launcher.fingerprint(tmp_path) != before


@pytest.mark.parametrize('mode,sibling,seeded,active,stopped,pull_fails', [
    ('mock', False, False, False, False, False), ('live', True, True, False, False, False),
    ('live', True, True, True, False, False), ('live', True, True, False, True, False),
    ('live', True, True, True, True, False), ('live', True, True, False, False, True)])
def test_saved_file_build_publishes_the_proof_used_by_followup_commands(tmp_path, monkeypatch, mode, sibling, seeded, active, stopped, pull_fails):
    """Exercise the whole launcher with fake processes; no Docker/network/model access."""
    from types import SimpleNamespace
    provenance = controls(monkeypatch)
    root = tmp_path/'botai-ai/project'
    app = root/'testing/app'
    front = app/'frontend'
    (front/'public').mkdir(parents=True)
    (front/'public/icon.svg').write_text('icon')
    (front/'package.json').write_text('{}')
    (app/'backend').mkdir()
    recipe = root/launcher.COMPOSE_SOURCE
    recipe.write_text('services: {}')
    owner = tmp_path/'botai-back' if sibling else app/'backend'
    runtime = owner/'runtime/b2b-local'
    runtime.mkdir(parents=True)
    credentials = runtime/'credentials.json'
    credentials.write_text('{"private":"preserved"}')
    old_accepted = runtime/'accepted-build.json'
    old_accepted.write_text('{"buildId":"old", "images":{"ai":"old"}}')
    (runtime/'provider-mode.json').write_text(json.dumps({'mode':mode}))
    (runtime/'provider-switch.json').write_text('{"state":"succeeded"}')
    if mode == 'live':
        (runtime/'live.compose.json').write_text('{"private":"preserved"}')
    if seeded:
        (runtime/'fixtures.json').write_text('{}')
    for key, value in [('ROOT',root), ('APP',app), ('FRONT',front)]:
        monkeypatch.setattr(launcher, key, value)
    monkeypatch.setenv('B2B_RUNTIME_OWNER', str(ROOT/'testing/app/backend'))
    monkeypatch.setenv('B2B_LOCAL_INSTANCE', 'default')
    images = {name:'sha256:'+str(i)*64 for i,name in enumerate(provenance.SERVICES,1)}
    payload = {'Dockerfile':'saved recipe', 'requirements.txt':'saved requirements', 'api/main.py':'saved code'}
    hashes = {name:hashlib.sha256(value.encode()).hexdigest() for name,value in payload.items()}
    def export(target, source):
        assert not target.is_relative_to(source)
        for name, value in payload.items():
            path = target/name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value)
        (target/'manifest.json').write_text(json.dumps({'schema_version':1,'algorithm':'sha256','files':hashes}))
        return hashes
    def snapshot(*args):
        return {'ai':hashes, 'backend':launcher.fingerprint(app/'backend'),
                'frontend':launcher.fingerprint(front),
                'controls':{launcher.COMPOSE_SOURCE:hashlib.sha256(recipe.read_bytes()).hexdigest()}}
    from contextlib import contextmanager
    events = []
    @contextmanager
    def pause_admission():
        assert not any('up' in c or 'pull' in c for c in commands)
        events.append('admission_paused')
        try:
            yield
        finally:
            events.append('admission_released')
    def db(sql, **kwargs):
        if sibling:
            assert not any('up' in c or 'pull' in c for c in commands)
            assert events[-1] in ('admission_paused', 'idle', 'backend_stopped')
            if 'to_regclass' in sql:
                return 't'
            events.append('active' if active else 'idle')
            return '1' if active else '0'
        return 'f'
    common = SimpleNamespace(assert_local_docker=lambda:None, assert_isolated=lambda:None,
                             assert_project_owner=lambda:None, runtime_lock=lambda:None,
                             pause_admission=pause_admission, db=db)
    fixture_calls = []
    helper = SimpleNamespace(fixtures=lambda **kw:fixture_calls.append(kw))
    modules = {'common.py':common, 'provenance.py':provenance, 'build_runtime.py':SimpleNamespace(export_runtime=export), 'run.py':helper}
    monkeypatch.setattr(launcher, 'load_module', lambda path, name:modules[path.name])
    monkeypatch.setattr(launcher, 'source_snapshot', snapshot)
    for key,value in [('SOURCE',root), ('OWNER',owner), ('RUNTIME',runtime)]:
        monkeypatch.setattr(provenance,key,value)
    monkeypatch.setattr(provenance, 'source_snapshot', snapshot)
    monkeypatch.setattr(provenance.subprocess,'check_output',lambda command, **kw:command[-1]+'\n')
    monkeypatch.setattr(launcher.shutil,'which',lambda binary:binary)
    monkeypatch.setattr(launcher,'frontend_owner',lambda port:None)
    monkeypatch.setattr(launcher,'stop_frontend',lambda port:None)
    monkeypatch.setattr(launcher,'check_sites',lambda port:None)
    monkeypatch.setattr(launcher.subprocess,'Popen',lambda *args,**kw:SimpleNamespace(pid=123,poll=lambda:None))
    class Socket:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def connect_ex(self, *args): return 1
    monkeypatch.setattr(launcher.socket,'socket',Socket)
    def output(command, **kwargs):
        command = [str(part) for part in command]
        if command[:2] == ['node','--version']: return 'v22.1.0'
        if command[:3] == ['docker','context','inspect']: return 'unix:///fake'
        if command[:3] == ['docker','ps','-aq']: return 'existing' if sibling else ''
        if any('{{.State.Status}}' in part for part in command):
            status = 'exited' if stopped and 'database_started' not in events else 'running'
            return '\n'.join(['botai-b2b-local', 'postgres', str(owner), status, 'healthy', 'sha256:existing-db'])
        if 'com.docker.compose.project.working_dir' in ' '.join(command): return str(owner)
        if '{{json .NetworkSettings.Ports}}' in command: return '{}'
        if command[:3] == ['docker','image','inspect']: return images[command[-1].removeprefix('botai-b2b-local-')]
        if command[-3:] == ['ps','-aq','postgres']: return 'existing-postgres'
        if '--status' in command: return 'existing-backend' if sibling and not stopped else ''
        if 'ps' in command and '-q' in command: return command[-1]
        if '{{.Image}}' in command: return images[command[-1]]
        return 'ok'
    monkeypatch.setattr(launcher,'output',output)
    commands = []
    def run(command, **kwargs):
        commands.append([str(part) for part in command])
        if list(command) == ['docker','start','existing-postgres']:
            assert not events
            events.append('database_started')
        if 'stop' in command:
            assert events[-1] == 'idle'
            events.append('backend_stopped')
        if 'pull' in command and pull_fails:
            raise launcher.LaunchError('Registry unavailable')
        if 'up' in command and sibling:
            assert events[-1] == 'admission_released'
            assert stopped or 'backend_stopped' in events
        if Path(command[0]).name == 'next':
            dist = kwargs['cwd']/'.next'
            (dist/'standalone').mkdir(parents=True)
            (dist/'static').mkdir()
            (dist/'standalone/server.js').write_text('built')
    monkeypatch.setattr(launcher,'run',run)
    if active:
        with pytest.raises(launcher.LaunchError, match='провер'):
            launcher.main([])
        assert not any('up' in c or 'pull' in c or 'stop' in c for c in commands)
        assert events == (['database_started'] if stopped else []) + ['admission_paused', 'active', 'admission_released']
        assert not (runtime/'build-proof.json').exists()
        return
    if pull_fails:
        with pytest.raises(launcher.LaunchError, match='Registry unavailable'):
            launcher.main([])
        assert commands[-1] == ['docker', 'start', 'existing-backend']
        assert not (runtime/'build-proof.json').exists()
        return
    launcher.main([])
    if sibling:
        expected = ['database_started'] if stopped else []
        expected += ['admission_paused', 'idle'] + ([] if stopped else ['backend_stopped'])
        assert events == expected + ['idle', 'admission_released']
    else:
        assert events == []
    proof = provenance.current_build()
    assert proof['images'] == images
    assert proof['providerMode'] == mode
    assert proof['runtimeOwner'] == str(owner)
    assert not (root/'.testing-local/default/last-build.json').exists()
    assert not (runtime/'ai-approval.json').exists()
    assert credentials.read_text() == '{"private":"preserved"}'
    assert json.loads(old_accepted.read_text())['buildId'] == 'old'
    assert json.loads((runtime/'provider-mode.json').read_text()) == {'mode':mode}
    assert all(str(owner/'scripts') not in ' '.join(command) for command in commands) if sibling else True
    assert fixture_calls == ([] if seeded else [{'ai_image':images['ai']}])
    pull = next(i for i,c in enumerate(commands) if 'pull' in c and 'postgres' in c)
    start = next(i for i,c in enumerate(commands) if 'up' in c)
    assert pull < start
    assert all('--no-build' in c and 'never' in c and '--saved-recipe' in c for c in commands if 'up' in c)
    assert any(Path(c[1]).name == 'check.py' and c[-1] == mode for c in commands if len(c)>1)

    if not sibling:
        current = Path(proof['aiExport']).parent
        monkeypatch.setattr(launcher, 'frontend_owner', lambda port: 123)
        monkeypatch.setattr(provenance, 'running_ids', lambda: images)
        commands.clear()
        launcher.main([])
        assert not any('build' in c or 'up' in c or 'npm' in c for c in commands)
        assert provenance.current_build()['buildId'] == proof['buildId']

        (front/'package.json').write_text('{"name": "changed"}')
        def interrupted_build(*args):
            raise KeyboardInterrupt()
        with monkeypatch.context() as interrupted:
            interrupted.setattr(launcher, 'build_saved_files', interrupted_build)
            with pytest.raises(KeyboardInterrupt):
                launcher.main([])
        assert provenance.current_build(current_source=False)['buildId'] == proof['buildId']
        assert [p for p in current.parent.iterdir() if p.is_dir()] == [current]

        launcher.main([])
        replacement = provenance.current_build()
        assert replacement['buildId'] != proof['buildId']
        assert not current.exists()
        assert Path(replacement['frontendBuild']).joinpath('server.js').is_file()
        assert credentials.read_text() == '{"private":"preserved"}'



def test_reuse_requires_current_sources_images_and_standalone(tmp_path):
    from types import SimpleNamespace

    state = tmp_path/'builds'
    build = state/'20261204-110000-012abc'
    server = build/'frontend/.next/standalone'
    server.mkdir(parents=True)
    (server/'server.js').touch()
    recipe = build/launcher.BUILD_RECIPE
    recipe.write_text('services: {}')
    snapshot = {'frontend': 'same', 'controls':{
        launcher.COMPOSE_SOURCE: hashlib.sha256(recipe.read_bytes()).hexdigest()}}
    proof = {'aiExport': str(build/'ai'), 'frontendBuild': str(server),
             'composeOverride': str(build/'images.compose.json'), 'sourceSnapshot': snapshot}
    provenance = SimpleNamespace(current_build=lambda **kw: proof)
    assert launcher.reusable_build(state, provenance, proof['sourceSnapshot']) == (build, proof)
    assert launcher.reusable_build(state, provenance, {'frontend': 'changed'}) is None
    proof['frontendBuild'] = str(tmp_path/'other')
    assert launcher.reusable_build(state, provenance, proof['sourceSnapshot']) is None
    proof['frontendBuild'] = str(server)
    recipe.write_text('services: changed')
    assert launcher.reusable_build(state, provenance, proof['sourceSnapshot']) is None
    recipe.write_text('services: {}')
    (server/'server.js').unlink()
    assert launcher.reusable_build(state, provenance, proof['sourceSnapshot']) is None


def test_running_build_matches_provider_frontend_and_container_images(monkeypatch):
    from types import SimpleNamespace

    images = {'ai': 'new'}
    proof = {'frontendPid': 12, 'providerMode': 'mock', 'images': images}
    provenance = SimpleNamespace(running_ids=lambda: images)
    checked = []
    monkeypatch.setattr(launcher, 'check_sites', checked.append)
    assert launcher.build_is_running(proof, provenance, 'mock', 12, 13004)
    assert not launcher.build_is_running(proof, provenance, 'live', 12, 13004)
    assert not launcher.build_is_running(proof, provenance, 'mock', 34, 13004)
    provenance.running_ids = lambda: {'ai': 'old'}
    assert not launcher.build_is_running(proof, provenance, 'mock', 12, 13004)
    assert checked == [13004]


def test_cleanup_removes_only_other_managed_builds(tmp_path):
    current = tmp_path/'20261204-110000-012abc'
    old = tmp_path/'20261204-100000-012abc'
    legacy = tmp_path/'notes'
    for directory in (current, old, legacy):
        directory.mkdir()
        (directory/'build.log').touch()
    (tmp_path/'20261204-090000-012abc').symlink_to(legacy, target_is_directory=True)
    launcher.clean_builds(tmp_path, current)
    assert not old.exists()
    assert current.is_dir() and legacy.is_dir()
    assert (tmp_path/'20261204-090000-012abc').is_symlink()


@pytest.mark.parametrize('interrupted', [False, True])
def test_admission_session_releases_existing_backend_lock_on_exit(tmp_path, monkeypatch, interrupted):
    import subprocess
    import sys
    common = launcher.load_module(ROOT/'testing/app/backend/scripts/b2b-local/common.py', 'admission_common')
    monkeypatch.setattr(common, 'assert_isolated', lambda: None)
    record = tmp_path/'session-input.txt'
    real_popen = subprocess.Popen
    processes = []
    # Stand in for psql's interactive protocol, keeping a real pipe/session alive.
    program = '''import sys
from pathlib import Path
with Path(sys.argv[1]).open('w') as saved:
    for line in sys.stdin:
        saved.write(line)
        saved.flush()
        if line.startswith('\\\\echo '):
            print(line.split(' ', 1)[1].strip(), flush=True)
        if line.strip() == '\\\\q':
            break
'''
    def popen(command, **kwargs):
        assert command[1:4] == ['exec', '-T', 'postgres']
        assert command[-2:] == ['-d', 'botai_b2b_local']
        process = real_popen([sys.executable, '-u', '-c', program, str(record)], **kwargs)
        processes.append(process)
        return process
    monkeypatch.setattr(common.subprocess, 'Popen', popen)
    def operation():
        with common.pause_admission():
            assert processes[0].poll() is None
            assert 'SELECT pg_advisory_lock(726118013);' in record.read_text()
            if interrupted:
                raise KeyboardInterrupt()
    if interrupted:
        with pytest.raises(KeyboardInterrupt):
            operation()
    else:
        operation()
    assert processes[0].poll() == 0
    assert record.read_text().endswith('\\q\n')


def test_failed_admission_lock_never_enters_restart_scope(monkeypatch):
    import subprocess
    import sys
    common = launcher.load_module(ROOT/'testing/app/backend/scripts/b2b-local/common.py', 'admission_common')
    monkeypatch.setattr(common, 'assert_isolated', lambda: None)
    real_popen = subprocess.Popen
    processes = []
    def popen(command, **kwargs):
        process = real_popen([sys.executable, '-c', 'import sys; sys.stdin.readline(); sys.exit(1)'], **kwargs)
        processes.append(process)
        return process
    monkeypatch.setattr(common.subprocess, 'Popen', popen)
    with pytest.raises(RuntimeError, match='database unavailable'):
        with common.pause_admission():
            pytest.fail('Restart scope must not run without the admission lock')
    assert processes[0].poll() == 1


@pytest.mark.parametrize('status', ['running', 'exited'])
def test_existing_database_resumes_exact_container_before_admission_check(tmp_path, monkeypatch, status):
    owner = tmp_path/'botai-ai/project/testing/app/backend'
    monkeypatch.setattr(launcher, 'ROOT', tmp_path/'botai-ai/project')
    base = [owner/'scripts/b2b-local/compose.sh']
    commands = []
    states = iter([status, 'running', 'running'])
    current_status = status
    def output(command, **kwargs):
        nonlocal current_status
        if 'ps' in command:
            return 'owned-postgres-id'
        assert command[-1] == 'owned-postgres-id'
        current_status = next(states, 'running')
        return '\n'.join(['botai-b2b-local', 'postgres', str(owner), current_status, 'healthy', 'sha256:old-image'])
    monkeypatch.setattr(launcher, 'output', output)
    monkeypatch.setattr(launcher, 'run', lambda command, **kw:commands.append(command))
    launcher.ensure_database_running(base, 'botai-b2b-local', owner, {}, tmp_path/'build.log')
    assert commands == ([['docker', 'start', 'owned-postgres-id']] if status == 'exited' else [])


@pytest.mark.parametrize('failure', ['wrong_project', 'wrong_owner', 'wrong_service', 'unhealthy', 'multiple'])
def test_database_resume_refuses_unknown_or_unhealthy_container(tmp_path, monkeypatch, failure):
    root = tmp_path/'botai-ai/project'
    owner = root/'testing/app/backend'
    monkeypatch.setattr(launcher, 'ROOT', root)
    base = [owner/'scripts/b2b-local/compose.sh']
    def output(command, **kwargs):
        if 'ps' in command:
            return 'first second' if failure == 'multiple' else 'owned-postgres-id'
        return '\n'.join([
            'foreign-project' if failure == 'wrong_project' else 'botai-b2b-local',
            'backend' if failure == 'wrong_service' else 'postgres',
            str(tmp_path/'foreign') if failure == 'wrong_owner' else str(owner),
            'exited', 'unhealthy' if failure == 'unhealthy' else 'healthy', 'sha256:old-image'])
    monkeypatch.setattr(launcher, 'output', output)
    commands = []
    monkeypatch.setattr(launcher, 'run', lambda command, **kw:commands.append(command))
    with pytest.raises(launcher.LaunchError):
        launcher.ensure_database_running(base, 'botai-b2b-local', owner, {}, tmp_path/'build.log')
    assert commands == []


def test_resumed_database_must_be_healthy_before_any_queue_check(tmp_path, monkeypatch):
    root = tmp_path/'botai-ai/project'
    owner = root/'testing/app/backend'
    monkeypatch.setattr(launcher, 'ROOT', root)
    base = [owner/'scripts/b2b-local/compose.sh']
    states = iter([('exited', 'healthy'), ('running', 'unhealthy')])
    def output(command, **kwargs):
        if 'ps' in command:
            return 'owned-postgres-id'
        status, health = next(states)
        return '\n'.join(['botai-b2b-local', 'postgres', str(owner), status, health, 'sha256:old-image'])
    monkeypatch.setattr(launcher, 'output', output)
    commands = []
    monkeypatch.setattr(launcher, 'run', lambda command, **kw:commands.append(command))
    with pytest.raises(launcher.LaunchError, match='PostgreSQL'):
        launcher.ensure_database_running(base, 'botai-b2b-local', owner, {}, tmp_path/'build.log')
    assert commands == [['docker', 'start', 'owned-postgres-id']]
