"""Lossless approved prompt moves and literal v3 runtime layout."""
import hashlib
import json
from pathlib import Path
from app.grading.file_access import ROOT, RepositoryFiles, READ_ORDER
from app.grading.package import load_package


def test_all_previous_prompt_bytes_are_preserved():
    manifest=json.loads((ROOT/'docs/grading/prompt-migration-20261023.json').read_text())
    for entry in manifest['files']:
        assert hashlib.sha256((ROOT/entry['preserved_at']).read_bytes()).hexdigest()==entry['sha256'],entry


def test_migration_snapshot_keeps_verbatim_table_without_freezing_later_prompt_edits():
    legacy=(ROOT/'tasks/common/legacy_prompts/ocr.md').read_text()
    section=legacy[legacy.index('### Фон, исправления и сокращения'):legacy.index('### Неоднозначности')]
    for number in range(14,21):
        snapshot=ROOT/'docs/grading/archive/v3-before-provider-adaptation-20261023/snapshot'
        assert section in (snapshot/f'tasks/{number}/prompts/ocr_specialties.md').read_text()
        assert '[неразборчиво:' not in (ROOT/f'tasks/{number}/prompts/ocr_specialties.md').read_text()
    assert section not in (ROOT/'tasks/common/prompts/ocr.md').read_text()


def test_runtime_export_preserves_both_versions_without_private_files(tmp_path):
    from deploy.build_runtime import export_runtime
    hashes=export_runtime(tmp_path/'runtime')
    for number in range(14,21):
        files=RepositoryFiles(number,tmp_path/'runtime')
        for logical in files.read_order:
            if logical.startswith('tasks/'):assert files.read(logical)==RepositoryFiles(number).read(logical)
        assert load_package(number,root=tmp_path/'runtime')==load_package(number)
    assert all('/evals/' not in name and 'hypotheses' not in name and 'secrets' not in name for name in hashes)


def test_extracted_python_prompts_remain_verbatim_and_are_loaded_from_files():
    import importlib
    manifest=json.loads((ROOT/'docs/grading/prompt-migration-20261023.json').read_text())
    for entry in manifest['embedded']:
        raw=(ROOT/entry['preserved_at']).read_bytes()
        assert hashlib.sha256(raw).hexdigest()==entry['sha256']
        if (entry['module'],entry['name'])==('app.grading.provider','PREP_PROMPT'):
            # The original is archived; active preparation is tested separately.
            continue
        assert getattr(importlib.import_module(entry['module']),entry['name'])==raw.decode()
