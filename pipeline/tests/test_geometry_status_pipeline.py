"""Geometry facts are a mandatory, task-bound analysis read, never OCR input."""
import json
import shutil

import pytest

from pipeline.files import ROOT, AccessDenied, RepositoryFiles
from pipeline.state import Pipeline
from pipeline import runner as v3_service
from pipeline.tests.test_contract_pipeline import READS, analysis, ocr, task, write
from pipeline.tests.test_v3_strip_reading import photo

STATUS = 'pipeline/{task_number}/prompts/ege_status.md'
GEOMETRY_READS = [*READS[:8], STATUS, *READS[8:]]


@pytest.fixture
def repository(tmp_path):
    # Synthetic facts isolate access-control tests from editorial content.
    shutil.copytree(ROOT/'pipeline', tmp_path/'pipeline', ignore=shutil.ignore_patterns('evals', 'hypotheses', 'node_modules', '__pycache__', 'tests'))
    for number in (15, 18):
        (tmp_path/f'pipeline/{number}/prompts/ege_status.md').write_text(f'Facts for task {number}')
    return tmp_path


@pytest.mark.parametrize('number', [15, 18])
async def test_status_is_required_between_specialties_and_analysis_contract(number, repository):
    p = Pipeline(task(number), ['image-1'], root=repository)
    packet = p.prepare_stage()
    assert STATUS not in [item['path'] for item in packet['instructions']]
    assert not (await p.accept_response('{}'))['accepted']
    assert p.prepare_stage()['stage'] == 'ocr'
    assert (await write(p,'ocr_result.json',ocr()))['accepted']
    packet = p.prepare_stage()
    paths = [item['path'] for item in packet['instructions']]
    assert paths.index(READS[7]) < paths.index(STATUS) < paths.index(READS[8])
    assert next(item['content'] for item in packet['instructions'] if item['path'] == STATUS) == f'Facts for task {number}'
    for wrong in ('ege_status.md', 'pipeline/15/prompts/ege_status.md',
                  'pipeline/18/prompts/ege_status.md', 'pipeline/16/prompts/ege_status.md'):
        with pytest.raises(AccessDenied):p._repository.read(wrong)
    with pytest.raises(AccessDenied):await p.execute('read_file', {'path': STATUS})
    assert (await write(p, 'analysis_result.json', analysis(ocr())))['accepted']


@pytest.mark.parametrize('number', range(14, 21))
async def test_task_specific_full_flow_and_unchanged_non_geometry_order(number, repository):
    p = Pipeline(task(number), ['image-1'], root=repository)
    provider = v3_service.MockProvider()
    raw = await v3_service.run_pipeline(p, [photo()], provider)
    expected = GEOMETRY_READS if number in (15, 18) else READS
    assert list(p.read_order) == expected
    assert provider.calls == 7
    assert p._cursor == len(expected)
    assert json.loads(raw)['task'] == task(number)
    assert p.accepted_results['analysis_result.json'] == json.loads(raw)['solution']
    if number not in (15, 18):
        assert STATUS not in p._repository.hashes
        with pytest.raises(AccessDenied):
            p._repository.read(STATUS)


@pytest.mark.parametrize('number', [15, 18])
def test_missing_status_fails_before_model_calls(number, repository):
    (repository/f'pipeline/{number}/prompts/ege_status.md').unlink()
    with pytest.raises(AccessDenied):
        Pipeline(task(number), ['image-1'], root=repository)


@pytest.mark.parametrize('number', [15, 18])
async def test_status_cannot_change_after_run_started(number, repository):
    p = Pipeline(task(number), ['image-1'], root=repository)
    p.prepare_stage()
    (repository/f'pipeline/{number}/prompts/ege_status.md').write_text('Changed rules')
    with pytest.raises(AccessDenied):
        await write(p, 'ocr_result.json', ocr())


@pytest.mark.parametrize('number', [15, 18])
def test_status_symlink_cannot_grant_filesystem_access(number, repository):
    path = repository/f'pipeline/{number}/prompts/ege_status.md'
    path.unlink()
    path.symlink_to(repository/'pipeline/common/prompts/analysis.md')
    with pytest.raises(AccessDenied):
        RepositoryFiles(number, repository)


def test_runtime_contains_both_geometry_status_files(tmp_path):
    from scripts.build_runtime import export_runtime
    runtime = tmp_path/'runtime'
    hashes = export_runtime(runtime)
    for number in (15, 18):
        path = f'pipeline/{number}/prompts/ege_status.md'
        assert path in hashes
        assert RepositoryFiles(number, runtime).read(STATUS) == (ROOT/path).read_text()
    assert 'pipeline/16/prompts/ege_status.md' not in hashes
