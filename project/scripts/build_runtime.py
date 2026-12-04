#!/usr/bin/env python3
"""Export a runtime-only deployment tree without credentials or research data."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]
EXCLUDED = {'__pycache__', '.pytest_cache', '.ruff_cache', '.DS_Store', 'node_modules',
            'tests', 'research', 'evals', 'legacy', 'legacy_prompts'}


def export_runtime(destination: Path, source: Path = ROOT) -> dict[str, str]:
    source = source.resolve()
    destination = destination.resolve()
    workspace = source.parent if source == ROOT else source
    if destination == workspace or workspace in destination.parents:
        raise ValueError('Output must be outside the repository')
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise ValueError('Output must be a new or empty directory')
    planned: dict[Path, Path] = {}

    def reject_symlinks(path: Path) -> None:
        current = source
        for part in path.relative_to(source).parts:
            current = current / part
            if current.is_symlink():
                raise ValueError(f'Symlinks are not allowed in runtime inputs: {current}')

    def collect(folder: Path, target: Path, *, markdown_only: bool = False, recursive: bool = True) -> None:
        reject_symlinks(folder)
        if not folder.is_dir():
            raise ValueError(f'Missing runtime directory: {folder.relative_to(source)}')
        for path in sorted(folder.rglob('*') if recursive else folder.iterdir()):
            relative = path.relative_to(folder)
            if any(part in EXCLUDED or part.startswith('.') for part in relative.parts):
                continue
            if path.is_symlink():
                raise ValueError(f'Symlinks are not allowed in runtime inputs: {path}')
            if not path.is_file() or path.suffix in {'.pyc', '.pyo'}:
                continue
            if markdown_only and (path.suffix != '.md' or path.name in {'README.md', 'AGENTS.md'}):
                continue
            if not markdown_only and path.suffix != '.py' and path.name not in {
                'package.json', 'package-lock.json', 'validate.cjs', 'KATEX-LICENSE'
            }:
                continue
            planned[target / relative] = path

    # Keep the repository's literal paths. Never assemble compatibility prompts
    # or inspect the archive/testing tree: neither belongs to the service.
    collect(source / 'api', Path('api'))
    collect(source / 'pipeline', Path('pipeline'), recursive=False)
    collect(source / 'pipeline/common', Path('pipeline/common'), recursive=False)
    collect(source / 'pipeline/common/prompts', Path('pipeline/common/prompts'), markdown_only=True)
    collect(source / 'pipeline/common/contracts', Path('pipeline/common/contracts'))
    collect(source / 'pipeline/common/helpers', Path('pipeline/common/helpers'))
    for number in range(14, 21):
        for kind in ('prompts', 'contracts'):
            relative = Path('pipeline') / str(number) / kind
            collect(source / relative, relative, markdown_only=kind == 'prompts')
        relative = Path('pipeline') / str(number) / 'helpers'
        if (source / relative).exists() or (source / relative).is_symlink():
            collect(source / relative, relative)
    for target, original in {
        'requirements.txt': 'requirements.txt',
        'Dockerfile': 'scripts/Dockerfile.runtime',
        'deploy/docker-compose.prod.yml': 'scripts/deploy/docker-compose.prod.yml',
    }.items():
        path = source / original
        if not path.is_file() or path.is_symlink():
            raise ValueError(f'Missing or unsafe runtime input: {original}')
        planned[Path(target)] = path
    for original in planned.values():
        reject_symlinks(original)
    destination.mkdir(parents=True, exist_ok=True)
    for number in range(14, 21):
        for kind in ('prompts', 'contracts'):
            (destination / 'pipeline' / str(number) / kind).mkdir(parents=True, exist_ok=True)
    hashes = {}
    for relative, original in sorted(planned.items()):
        output = destination / relative
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(original, output)
        output.chmod(0o644)
        hashes[relative.as_posix()] = hashlib.sha256(output.read_bytes()).hexdigest()
    # The manifest describes every payload file; it cannot include its own hash.
    (destination / 'manifest.json').write_text(json.dumps(
        {'schema_version': 1, 'algorithm': 'sha256', 'files': hashes},
        indent=2, sort_keys=True) + '\n', encoding='utf-8')
    return hashes


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='New or empty output directory outside the repository')
    args = parser.parse_args()
    try:
        hashes = export_runtime(args.output)
    except ValueError as exc:
        parser.error(str(exc))
    print(f'Exported {len(hashes)} runtime files to {args.output.resolve()}')


if __name__ == '__main__':
    main()
