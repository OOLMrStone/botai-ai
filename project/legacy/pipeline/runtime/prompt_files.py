"""Explicit active prompt paths and separate legacy compatibility loading."""
from pathlib import Path
from app.grading.package import ROOT


def preparation_prompt(*, root=ROOT):
    return (root/'tasks/common/prompts/preparation.md').read_text(encoding='utf-8')


def legacy_prompt(name):
    for folder in (ROOT/'tasks/common/legacy_prompts', ROOT/'prompts/compatibility', ROOT/'compatibility'):
        path=folder/name
        if path.is_file():return path.read_text(encoding='utf-8')
    raise FileNotFoundError(name)
