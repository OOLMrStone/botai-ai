"""Geometry facts are a mandatory, task-bound analysis read, never OCR input."""
import json
import shutil

import pytest

from app.grading.file_access import ROOT, AccessDenied, RepositoryFiles
from app.grading.pipeline import Pipeline
from app.grading import v3_service
from tests.test_contract_pipeline import READS, analysis, ocr, task, write

STATUS = 'tasks/{task_number}/prompts/ege_status.md'
GEOMETRY_READS = [*READS[:8], STATUS, *READS[8:]]


@pytest.fixture
def repository(tmp_path):
    # Synthetic facts isolate access-control tests from editorial content.
    shutil.copytree(ROOT/'tasks', tmp_path/'tasks', ignore=shutil.ignore_patterns('evals', 'hypotheses'))
    for number in (15, 18):
        (tmp_path/f'tasks/{number}/prompts/ege_status.md').write_text(f'Facts for task {number}')
    return tmp_path


@pytest.mark.parametrize('number', [15, 18])
async def test_status_is_required_between_specialties_and_analysis_contract(number, repository):
    p = Pipeline(task(number), ['image-1'], root=repository)
    for path in READS[:4]:
        with pytest.raises(AccessDenied):
            await p.execute('read_file', {'path':STATUS})
        await p.execute('read_file', {'path':path})
    assert not (await write(p, 'ocr_result.json', {}))['accepted']
    with pytest.raises(AccessDenied):
        await p.execute('read_file', {'path':STATUS})
    assert (await write(p, 'ocr_result.json', ocr()))['accepted']
    for path in READS[4:8]:
        with pytest.raises(AccessDenied):
            await p.execute('read_file', {'path':STATUS})
        await p.execute('read_file', {'path':path})
    for later in READS[8:]:
        with pytest.raises(AccessDenied):
            await p.execute('read_file', {'path':later})
    with pytest.raises(AccessDenied):
        await write(p, 'analysis_result.json', analysis(ocr()))
    for wrong in ('ege_status.md', 'tasks/15/prompts/ege_status.md',
                  'tasks/18/prompts/ege_status.md', 'tasks/16/prompts/ege_status.md'):
        with pytest.raises(AccessDenied):
            await p.execute('read_file', {'path':wrong})
    result = await p.execute('read_file', {'path':STATUS})
    assert result['content'] == f'Facts for task {number}'
    assert result['data_only'] is False
    await p.execute('read_file', {'path':STATUS})
    with pytest.raises(AccessDenied):
        await write(p, 'analysis_result.json', analysis(ocr()))
    for path in READS[8:10]:
        await p.execute('read_file', {'path':path})
    assert (await write(p, 'analysis_result.json', analysis(ocr())))['accepted']


@pytest.mark.parametrize('number', range(14, 21))
async def test_task_specific_full_flow_and_unchanged_non_geometry_order(number, repository):
    p = Pipeline(task(number), ['image-1'], root=repository)
    provider = v3_service.MockProvider()
    raw = await v3_service.run_pipeline(p, [], provider)
    expected = GEOMETRY_READS if number in (15, 18) else READS
    assert list(p.read_order) == expected
    assert provider.calls == 3
    assert p._cursor == len(expected)
    assert json.loads(raw)['task'] == task(number)
    assert p.accepted_results['analysis_result.json'] == json.loads(raw)['solution']
    if number not in (15, 18):
        assert STATUS not in p._repository.hashes
        with pytest.raises(AccessDenied):
            p._repository.read(STATUS)


@pytest.mark.parametrize('number', [15, 18])
def test_missing_status_fails_before_model_calls(number, repository):
    (repository/f'tasks/{number}/prompts/ege_status.md').unlink()
    with pytest.raises(AccessDenied):
        Pipeline(task(number), ['image-1'], root=repository)


@pytest.mark.parametrize('number', [15, 18])
async def test_status_cannot_change_after_run_started(number, repository):
    p = Pipeline(task(number), ['image-1'], root=repository)
    for path in READS[:4]:
        await p.execute('read_file', {'path':path})
    (repository/f'tasks/{number}/prompts/ege_status.md').write_text('Changed rules')
    with pytest.raises(AccessDenied):
        await write(p, 'ocr_result.json', ocr())


@pytest.mark.parametrize('number', [15, 18])
def test_status_symlink_cannot_grant_filesystem_access(number, repository):
    path = repository/f'tasks/{number}/prompts/ege_status.md'
    path.unlink()
    path.symlink_to(repository/'tasks/common/prompts/analysis.md')
    with pytest.raises(AccessDenied):
        RepositoryFiles(number, repository)


def test_runtime_contains_both_geometry_status_files(tmp_path):
    from deploy.build_runtime import export_runtime
    runtime = tmp_path/'runtime'
    hashes = export_runtime(runtime)
    for number in (15, 18):
        path = f'tasks/{number}/prompts/ege_status.md'
        assert path in hashes
        assert RepositoryFiles(number, runtime).read(STATUS) == (ROOT/path).read_text()
    assert 'tasks/16/prompts/ege_status.md' not in hashes
