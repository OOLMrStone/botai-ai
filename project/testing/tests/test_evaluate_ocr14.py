"""OCR scores stay bound to the evaluated photos, references and snapshot."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

import pytest


TOOL = Path(__file__).resolve().parents[1] / 'tools/evaluate_ocr14.py'
ROOT = TOOL.parents[1]
SAVED = ROOT / 'evals/14/fipi/ocr-review.json'
CASE = '13.3.2'


@pytest.fixture
def candidate(tmp_path):
    reference = json.loads(SAVED.read_text())['cases'][CASE]
    snapshot = tmp_path / 'candidate.json'
    snapshot.write_text(json.dumps({'cases': {CASE: {
        'status': 'ok',
        'lines': [{'text': 'Candidate OCR'}],
        'image_sha256': reference['photo_sha256'],
    }}}))
    return snapshot


def cli(candidate, *args):
    return subprocess.run([sys.executable, str(TOOL), str(candidate), *args],
                          capture_output=True, text=True)


def test_candidate_requires_its_own_judgment(candidate, tmp_path):
    prepared = cli(candidate)
    assert prepared.returncode == 0, prepared.stderr
    packet = json.loads(prepared.stdout)
    assert packet['cases'][CASE]['candidate_lines'] == ['Candidate OCR']
    assert 'historical_human_comment' not in packet['cases'][CASE]
    assert 'historical_astra_notes' not in packet['cases'][CASE]
    assert 'historical comments' not in packet['instructions']
    assert 'verdict' not in packet['cases'][CASE]
    assert 'summary' not in packet
    assert 'only apply' in cli(candidate, '--baseline').stderr

    judgments = tmp_path / 'judgments.json'
    judgments.write_text(json.dumps({
        'ocr_snapshot_sha256': sha256(candidate.read_bytes()).hexdigest(),
        'reference_sha256': packet['reference_sha256'],
        'cases': {CASE: {'verdict': 'yes', 'comment': 'Correct in this run'}},
    }))
    scored = cli(candidate, '--judgments', str(judgments))
    assert scored.returncode == 0, scored.stderr
    assert json.loads(scored.stdout)['summary']['strict_accuracy'] == 1

    candidate.write_text(candidate.read_text() + '\n')
    assert 'different snapshot' in cli(candidate, '--judgments', str(judgments)).stderr


def test_different_photo_cannot_be_scored(candidate):
    snapshot = json.loads(candidate.read_text())
    snapshot['cases'][CASE]['image_sha256'] = ['0' * 64]
    candidate.write_text(json.dumps(snapshot))
    assert 'Photo mismatch' in cli(candidate).stderr
