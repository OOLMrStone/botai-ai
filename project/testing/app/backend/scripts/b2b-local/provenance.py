"""One current saved-file build; acceptance and flow receipts refer to its buildId."""
import datetime
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import uuid
from pathlib import Path
from common import ROOT, SOURCE, OWNER, RUNTIME, COMPOSE, private_file, verify_export

SERVICES = ('ai', 'backend', 'pdf-renderer')
IDENTITY = ('source', 'runtimeOwner', 'sourceSnapshot', 'images', 'aiExportManifestSha256')


def write_state(path, data):
    if path.is_symlink():
        raise RuntimeError('Private state symlink forbidden')
    temporary = path.parent / ('.state-' + uuid.uuid4().hex)
    private_file(temporary, json.dumps(data, indent=2) + '\n')
    os.replace(temporary, path)


def read_state(path):
    if path.is_symlink() or not path.is_file():
        raise RuntimeError('Current build state missing or unsafe; run python3 run_testing.py')
    return json.loads(path.read_text())


def source_snapshot():
    spec = importlib.util.spec_from_file_location('saved_file_launcher', SOURCE / 'run_testing.py')
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    return launcher.source_snapshot(SOURCE)


def build_id(proof):
    return hashlib.sha256(json.dumps({key: proof.get(key) for key in IDENTITY}, sort_keys=True).encode()).hexdigest()


def make_proof(snapshot, images, export, **details):
    proof = {'schemaVersion': 2, 'source': str(SOURCE), 'runtimeOwner': str(OWNER),
             'sourceSnapshot': json.loads(json.dumps(snapshot)), 'images': dict(images),
             'aiExport': str(export), 'aiExportManifestSha256': verify_export(export),
             'capturedAt': datetime.datetime.now(datetime.timezone.utc).isoformat(), **details}
    proof['buildId'] = build_id(proof)
    return proof


def running_ids(*, healthy=True):
    result = {}
    for service in SERVICES:
        ids = subprocess.check_output([str(COMPOSE), 'ps', '-aq', service], text=True).split()
        if len(ids) != 1:
            raise RuntimeError('Expected exactly one owned service')
        value = subprocess.check_output(['docker', 'inspect', '--format',
            '{{.Image}} {{.State.Running}} {{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}', ids[0]], text=True).strip().split()
        if len(value) != 3 or (healthy and value[1:] != ['true', 'healthy']):
            raise RuntimeError('Owned service is not healthy')
        result[service] = value[0]
    return result


def verify_proof(proof, *, current_source=True):
    if (proof.get('schemaVersion') != 2 or proof.get('source') != str(SOURCE)
            or proof.get('runtimeOwner') != str(OWNER) or proof.get('buildId') != build_id(proof)
            or set(proof.get('images', {})) != set(SERVICES)
            or not isinstance(proof.get('aiExport'), str)
            or proof.get('aiExportManifestSha256') != verify_export(Path(proof['aiExport']))):
        raise RuntimeError('Current saved-file build provenance mismatch; run python3 run_testing.py')
    if current_source and proof.get('sourceSnapshot') != source_snapshot():
        raise RuntimeError('Saved sources differ from current build; run python3 run_testing.py')
    for expected in proof['images'].values():
        if not isinstance(expected, str) or not re.fullmatch(r'sha256:[0-9a-f]{64}', expected):
            raise RuntimeError('Expected immutable local image ID')
        actual = subprocess.check_output(['docker', 'image', 'inspect', '--format', '{{.Id}}', expected], text=True).strip()
        if actual != expected:
            raise RuntimeError('Current immutable image missing')
    return proof


def current_build(*, current_source=True):
    return verify_proof(read_state(RUNTIME / 'build-proof.json'), current_source=current_source)


def image_override(proof, path):
    write_state(path, {'services': {service: {'image': image, 'pull_policy': 'never'}
                                    for service, image in proof['images'].items()}})
    return path
