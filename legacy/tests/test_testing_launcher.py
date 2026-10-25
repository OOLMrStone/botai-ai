"""Working-tree startup preserves local data and never dispatches model checks."""
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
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
    root = tmp_path/'botai-ai'
    current = root/'Testing/App/backend'
    legacy = root.parent/'botai-back'
    assert launcher.choose_owner(root, []) == current
    assert launcher.choose_owner(root, [str(current)]) == current
    assert launcher.choose_owner(root, [str(legacy)]) == legacy
    for paths in ([str(tmp_path/'unrelated')], [str(current),str(legacy)], ['']):
        with pytest.raises(launcher.LaunchError):
            launcher.choose_owner(root, paths)


def test_frontend_ownership_rejects_another_project(tmp_path):
    front = tmp_path/'Testing/App/frontend'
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
