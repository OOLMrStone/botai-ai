"""The runtime is independently deployable without archive or test application."""
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('runtime_builder', ROOT / 'scripts/build_runtime.py')
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


def source_tree(tmp_path):
    source = tmp_path / 'source'
    files = {
        'api/main.py': '# HTTP app',
        'api/tests/test_private.py': 'excluded',
        'pipeline/runner.py': '# runner',
        'pipeline/common/helpers/system/provider.py': '# provider',
        'pipeline/common/prompts/main.md': 'shared',
        'pipeline/common/prompts/analysis.md': 'analysis',
        'pipeline/common/contracts/analysis_contract.py': '# contract',
        'pipeline/common/helpers/validation/katex_runtime/node_modules/katex/private.js': 'excluded',
        'pipeline/__pycache__/runner.pyc': 'excluded',
        'pipeline/tests/test_private.py': 'excluded',
        'pipeline/16/prompts/README.md': 'documentation',
        'pipeline/16/evals/student.jpg': 'private',
        'pipeline/16/research/hypothesis.md': 'private',
        'legacy/pipeline/common/prompts/old.md': 'old prompt',
        'testing/app/secrets/provider-key.json': 'private',
        'testing/evals/16/student.jpg': 'private',
        '.env': 'private',
        'requirements.txt': 'fastapi',
        'scripts/Dockerfile.runtime': 'FROM python:3.14-slim',
        'scripts/deploy/docker-compose.prod.yml': 'services: {}',
    }
    for name, content in files.items():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    for number in range(14, 21):
        for kind in ('prompts', 'contracts'):
            (source / 'pipeline' / str(number) / kind).mkdir(parents=True, exist_ok=True)
    return source


def test_export_only_active_runtime_and_hashes(tmp_path):
    source = source_tree(tmp_path)
    output = tmp_path / 'runtime'
    hashes = builder.export_runtime(output, source)
    assert set(hashes) == {
        'api/main.py', 'pipeline/runner.py',
        'pipeline/common/helpers/system/provider.py',
        'pipeline/common/prompts/main.md', 'pipeline/common/prompts/analysis.md',
        'pipeline/common/contracts/analysis_contract.py',
        'requirements.txt', 'Dockerfile', 'deploy/docker-compose.prod.yml',
    }
    assert not (output / 'legacy').exists()
    assert not (output / 'testing').exists()
    assert not (output / 'app').exists()
    assert not (output / 'tasks').exists()
    assert not (output / 'prompts').exists()
    for number in range(14, 21):
        for kind in ('prompts', 'contracts'):
            assert (output / 'pipeline' / str(number) / kind).is_dir()
    assert json.loads((output / 'manifest.json').read_text())['files'] == hashes
    assert all(hashlib.sha256((output / name).read_bytes()).hexdigest() == digest
               for name, digest in hashes.items())
    with pytest.raises(ValueError, match='empty'):
        builder.export_runtime(output, source)
    with pytest.raises(ValueError, match='outside'):
        builder.export_runtime(source / 'export', source)


def test_runtime_export_refuses_output_at_checkout_level():
    with pytest.raises(ValueError, match='outside'):
        builder.export_runtime(ROOT.parent / 'runtime-export')


@pytest.mark.parametrize('path', ['api/secret.py', 'pipeline/secret.py',
    'pipeline/common/prompts/secret.md', 'pipeline/common/contracts/secret.py',
    'pipeline/common/helpers/secret.py', 'pipeline/14/prompts/secret.md'])
def test_rejects_input_symlinks_before_writing(tmp_path, path):
    source = source_tree(tmp_path)
    (source / path).symlink_to(source / '.env')
    output = tmp_path / 'runtime'
    with pytest.raises(ValueError, match='Symlinks'):
        builder.export_runtime(output, source)
    assert not output.exists()


def test_rejects_symlink_directory_before_writing(tmp_path):
    source = source_tree(tmp_path)
    folder = source / 'pipeline/14/prompts'
    folder.rmdir()
    folder.symlink_to(source / 'pipeline/common/prompts', target_is_directory=True)
    with pytest.raises(ValueError, match='Symlinks'):
        builder.export_runtime(tmp_path / 'runtime', source)
    assert not (tmp_path / 'runtime').exists()


def test_export_has_no_legacy_dependency(tmp_path):
    source = source_tree(tmp_path)
    # Even an unreadable/unsafe archive is irrelevant to the active export.
    (source / 'legacy/private.md').symlink_to(source / '.env')
    hashes = builder.export_runtime(tmp_path / 'runtime', source)
    assert not any('legacy' in name for name in hashes)


@pytest.mark.parametrize('missing', ['api', 'pipeline/common/prompts',
    'pipeline/common/contracts', 'pipeline/common/helpers', 'pipeline/14/prompts',
    'pipeline/20/contracts'])
def test_missing_runtime_directory_is_not_silently_replaced(tmp_path, missing):
    import shutil
    source = source_tree(tmp_path)
    shutil.rmtree(source / missing)
    with pytest.raises(ValueError, match='Missing runtime directory'):
        builder.export_runtime(tmp_path / 'runtime', source)
    assert not (tmp_path / 'runtime').exists()


def test_tex_script_lock_and_license_are_preserved(tmp_path):
    source = source_tree(tmp_path)
    folder = source / 'pipeline/common/helpers/validation/katex_runtime'
    files = ('package.json', 'package-lock.json', 'validate.cjs', 'KATEX-LICENSE')
    for name in files:
        (folder / name).write_text('synthetic runtime input')
    hashes = builder.export_runtime(tmp_path / 'runtime', source)
    assert all(f'pipeline/common/helpers/validation/katex_runtime/{name}' in hashes for name in files)
    assert not any('node_modules' in name for name in hashes)


def test_runtime_image_uses_only_new_source_roots():
    dockerfile = (ROOT / 'scripts/Dockerfile.runtime').read_text()
    assert 'COPY api ./api' in dockerfile
    assert 'COPY pipeline ./pipeline' in dockerfile
    assert '"api.main:app"' in dockerfile
    assert 'COPY app ' not in dockerfile
    assert 'COPY tasks ' not in dockerfile
    assert 'COPY prompts ' not in dockerfile


def test_exported_service_runs_mock_without_repository_archive_or_stand(tmp_path):
    """Run from an isolated payload, not from an import of the working checkout."""
    import os
    import shutil
    import subprocess
    import sys
    output = tmp_path / 'runtime'
    builder.export_runtime(output)
    assert not (output / 'legacy').exists()
    assert not (output / 'testing').exists()
    runtime=Path('pipeline/common/helpers/validation/katex_runtime')
    assert not (output/runtime/'node_modules').exists()
    # Docker installs this pinned dependency in a separate build stage. Reuse
    # the installed local package for the same runtime assembly without network.
    shutil.copytree(ROOT/runtime/'node_modules',output/runtime/'node_modules')
    code = r'''
from pathlib import Path
import io, json, socket, sys
from uuid import uuid4
sys.path.insert(0, str(Path.cwd()))
# Any accidental network provider call fails this offline test immediately.
def no_network(*args, **kwargs):
    raise AssertionError('Network is forbidden in exported mock smoke')
socket.socket.connect = no_network
from fastapi.testclient import TestClient
from PIL import Image
from api.main import app
from pipeline.common.helpers.system import provider
provider.Provider = no_network
assert Path(sys.modules['api.main'].__file__).resolve().is_relative_to(Path.cwd())
photo = io.BytesIO()
Image.new('RGB', (160, 200), 'white').save(photo, format='PNG')
headers = {'Authorization': 'Bearer exported-runtime-test-token', 'X-Request-ID': str(uuid4())}
metadata = {'contract_version': 'photo-grade.v3', 'task_version_id': str(uuid4()),
    'task': {'id': str(uuid4()), 'task_number': 14, 'max_score': 2,
             'statement': 'Решите x = 1.', 'reference_answer': '1', 'reference_solution': None},
    'solution_image_ids': [str(uuid4())]}
with TestClient(app) as client:
    assert client.get('/health').status_code == 200
    assert client.get('/health/ready').status_code == 200
    for old in ('/ui/', '/api/v1/grade', '/internal/v1/grading/capabilities', '/internal/v2/grading/capabilities'):
        assert client.get(old, headers=headers).status_code == 404, old
    response = client.post('/internal/v3/grading', headers=headers, files=[
        ('metadata', (None, json.dumps(metadata), 'application/json')),
        ('solution_images', ('solution.png', photo.getvalue(), 'image/png'))])
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['is_graded'] is True
    assert result['task'] == metadata['task']
    assert result['solution_image_ids'] == metadata['solution_image_ids']
    assert result['solution']['steps'][0]['analysis']['status'] == 'ok'
    assert response.headers['X-Grading-Provider-Mode'] == 'mock'
assert not any(name == 'app' or name.startswith('app.') or name == 'legacy' or name.startswith('legacy.')
               or name == 'testing' or name.startswith('testing.') for name in sys.modules)
print('isolated runtime mock flow passed')
'''
    env = {key: value for key, value in os.environ.items() if key in {'PATH', 'SYSTEMROOT', 'LANG'}}
    env.update(LLM_PROVIDER='mock', LLM_VISION_PROVIDER='mock', APP_ENV='local',
               INTERNAL_GRADING_ENABLED='false', INTERNAL_GRADING_TOKEN='exported-runtime-test-token',
               LOCAL_DEMO_AI_ENABLED='true', LOCAL_DEMO_AI_ALLOW_LIVE='false')
    completed = subprocess.run([sys.executable, '-I', '-c', code], cwd=output, env=env,
                               capture_output=True, text=True, timeout=60)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert 'isolated runtime mock flow passed' in completed.stdout
