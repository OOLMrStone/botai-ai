"""Compatibility prompts; instruction bodies live in versioned files, not orchestration."""
from pathlib import Path
from app.grading.package import ROOT


def legacy_prompt(name):
    for folder in (ROOT/'tasks/common/legacy_prompts', ROOT/'prompts/compatibility', ROOT/'compatibility'):
        path=folder/name
        if path.is_file():return path.read_text(encoding='utf-8')
    raise FileNotFoundError(name)
