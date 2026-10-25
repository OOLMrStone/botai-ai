#!/usr/bin/env python3
"""Build the native, portable local app without bundling private workspaces."""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
APP_NAME = "BotAI-Local"
STATIC_FILES = ("index.html", "console.html", "local.js", "local.css")
TASK_NUMBERS = range(14, 21)
TASK_PROMPT_NAMES = ("ocr_specialties", "criteria", "popular_mistakes")
PROMPT_FILES = {
    **{f"common/{name}.md": f"tasks/common/prompts/{name}.md"
       for name in ("ocr", "main", "analysis", "grading", "response-format")},
    **{f"16/{name}.md": f"tasks/16/prompts/{name}.md"
       for name in TASK_PROMPT_NAMES},
}
START_COMMAND = '''#!/bin/sh
cd -- "$(dirname -- "$0")" || exit 1
exec ./BotAI-Local "$@"
'''
PORTABLE_README = """BotAI Local — проверка напрямую через DeepSeek API

Положите программу в ту папку, где рядом лежат common, 14, 15, 16 и так далее.
На Windows нужен файл BotAI-Local.exe; запустите его двойным щелчком.
На macOS положите туда BotAI-Local вместе со Start.command и откройте
Start.command двойным щелчком. Окно терминала держите открытым.
Форма откроется в браузере. Закрытие вкладки не выключает сервер;
для остановки нажмите Ctrl+C в окне программы или закройте это окно.

Рабочая папка/
├── BotAI-Local.exe (Windows) или BotAI-Local (macOS)
├── Start.command (только macOS)
├── common/
│   ├── ocr.md
│   ├── main.md
│   ├── analysis.md
│   ├── grading.md
│   └── response-format.md
├── 14/
├── 15/
├── 16/
│   ├── ocr_specialties.md
│   ├── criteria.md
│   └── popular_mistakes.md
├── 17/
├── 18/
├── 19/
└── 20/

Пять общих файлов лежат в common. Для каждого выбранного номера нужны
собственные ocr_specialties.md, criteria.md и popular_mistakes.md в папке этого номера.
В дереве выше показан пакет 16. Для другого номера положите его три файла
в соответствующую папку 14, 15, 17, 18, 19 или 20.
Они читаются с вашего компьютера; меняйте их без пересборки программы.
Не кладите исполняемый файл внутрь 16 или common: он должен быть рядом с ними.
Если в вашей структуре файлы уже лежат в common/prompts и 16/prompts,
положите программу рядом с common и 16 — это расположение тоже поддержано.
Совместимы также прежние prompts/common + prompts/16 и структура репозитория
tasks/common/prompts + tasks/16/prompts; программа лежит рядом с prompts
или tasks соответственно. Файлы разных структур не смешиваются.

В форме можно выбрать номер проекта от 14 до 20. Максимальные баллы:
14 — 2; 15 — 3; 16 — 2; 17 — 2; 18 — 3; 19 — 4; 20 — 4.
Интерфейс показывает недостающие файлы и не запускает проверку неполного пакета.
В исходном репозитории подготовлены пакеты 14–20 (ФИПИ-2026 №13–19).
Общие правила OCR лежат в common/ocr.md; сущности и типичные ошибки номера — в ocr_specialties.md.
Все номера используют отдельное чтение фото, анализ и выставление оценки.
Копирование промптов 16 в другие номера не делает их готовыми.
Наличие файлов означает готовность запуска, а не подтверждённое качество
математической проверки нового номера.
Выберите номер и прикрепите одно фото условия и правильного ответа, затем отдельно
от одного до четырёх фото решения ученика и нажмите «Проверить».

В персональной сборке ключ уже встроен в исполняемый файл: вводить его
при запуске не нужно. Если получена сборка без ключа, доступно только демо.
Не сохраняйте ключ в конфигурации, .env, исходниках или текстовых файлах.
Для проверки интерфейса без API запустите программу с аргументом --mock.
Проверка с настоящим ключом расходует средства вашего DeepSeek API.
Встроенный в executable ключ можно извлечь; распространяйте такой файл
только среди тех, кому доверяете пользоваться этим ключом.

Подробная инструкция: docs/LOCAL_APP.md в исходном репозитории.
"""


def safe_file(source: Path, relative: str) -> Path:
    """Reject both file links and parent-directory links before copying data."""
    path = source
    for part in Path(relative).parts:
        path = path / part
        if path.is_symlink():
            raise ValueError(f"Symlinks are not allowed in build inputs: {relative}")
    if not path.is_file():
        raise ValueError(f"Missing build input: {relative}")
    return path


def prompt_inputs(source: Path) -> dict[str, Path]:
    def compatible(original):
        old = original.replace('/prompts/', '/legacy_prompts/')
        if (source / old).is_file(): return old
        renamed = original.replace('popular_mistakes.md', 'analysis_specialties.md')
        return renamed if (source / renamed).is_file() else original
    planned = {target: safe_file(source, compatible(original)) for target, original in PROMPT_FILES.items()
               if target.startswith("common/")}
    for number in TASK_NUMBERS:
        originals = {f"{number}/{name}.md": compatible(f"tasks/{number}/prompts/{name}.md")
                     for name in TASK_PROMPT_NAMES}
        present = {target: original for target, original in originals.items()
                   if (source / original).exists() or (source / original).is_symlink()}
        if not present:
            continue
        checked = {target: safe_file(source, original) for target, original in present.items()}
        if len(checked) != len(originals):
            missing = ", ".join(Path(path).name for target, path in originals.items() if target not in checked)
            raise ValueError(f"Incomplete task package {number}; missing build inputs: {missing}")
        planned.update(checked)
    for path in (source / 'tasks/common/legacy_prompts').glob('*.md'):
        planned['compatibility/' + path.name] = safe_file(source, str(path.relative_to(source)))
    return planned


def static_inputs(source: Path) -> list[Path]:
    return [safe_file(source, f"app/static/{name}") for name in STATIC_FILES]


def validate_output(destination: Path, source: Path) -> None:
    if destination == source or destination in source.parents:
        raise ValueError("Output must not replace the repository or a parent directory")
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise ValueError("Output must be a new or empty directory")
    if destination.with_suffix(".zip").exists():
        raise ValueError("Output ZIP already exists; select a new output directory")


def pyinstaller_command(source: Path, stage: Path) -> list[str]:
    """Only explicitly allowed browser assets are additional application data."""
    assets = static_inputs(source)
    entrypoint = safe_file(source, "scripts/run_local.py")
    command = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile",
        "--name", APP_NAME, "--distpath", str(stage / "dist"),
        "--workpath", str(stage / "build"), "--specpath", str(stage),
        "--paths", str(source), "--collect-submodules", "uvicorn",
        "--copy-metadata", "openai", "--copy-metadata", "pydantic",
    ]
    for asset in assets:
        command.extend(["--add-data", f"{asset}:app/static"])
    for prompt in (source / 'tasks/common/legacy_prompts').glob('*.md'):
        checked = safe_file(source, str(prompt.relative_to(source)))
        command.extend(["--add-data", f"{checked}:tasks/common/legacy_prompts"])
    command.append(str(entrypoint))
    return command


def export_workspace(destination: Path, executable: Path, *, source: Path = ROOT,
                     system: str | None = None) -> dict[str, str]:
    source, destination = source.resolve(), destination.resolve()
    validate_output(destination, source)
    prompts = prompt_inputs(source)
    if not executable.is_file() or executable.is_symlink():
        raise ValueError("Expected a native executable from PyInstaller")
    system = system or platform.system()
    if system not in ("Windows", "Darwin", "Linux"):
        raise ValueError(f"Unsupported build platform: {system}")
    name = APP_NAME + (".exe" if system == "Windows" else "")
    destination.mkdir(parents=True, exist_ok=True)
    for number in ("common", *(str(n) for n in TASK_NUMBERS)):
        (destination / number).mkdir(parents=True)
    for target, original in prompts.items():
        shutil.copyfile(original, destination / target)
    shutil.copyfile(executable, destination / name)
    (destination / name).chmod(0o755)
    if system == "Darwin":
        (destination / "Start.command").write_text(START_COMMAND, encoding="utf-8")
        (destination / "Start.command").chmod(0o755)
    (destination / "README.txt").write_text(PORTABLE_README, encoding="utf-8")
    hashes = {
        path.relative_to(destination).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(destination.rglob("*")) if path.is_file()
    }
    (destination / "manifest.json").write_text(json.dumps({
        "schema_version": 1, "platform": system, "architecture": platform.machine(),
        "algorithm": "sha256", "files": hashes,
    }, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return hashes


def archive_workspace(destination: Path) -> Path:
    archive = destination.with_suffix(".zip")
    with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED) as output:
        # Include empty task directories and preserve executable permission bits.
        for path in sorted(destination.rglob("*")):
            output.write(path, Path(destination.name) / path.relative_to(destination))
    return archive


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist" /
                        f"{APP_NAME}-{platform.system().lower()}-{platform.machine().lower()}",
                        help="New or empty portable output directory")
    args = parser.parse_args(argv)
    try:
        destination = args.output.resolve()
        validate_output(destination, ROOT)
        prompt_inputs(ROOT)
        with tempfile.TemporaryDirectory(prefix="botai-local-build-") as temporary:
            stage = Path(temporary)
            command = pyinstaller_command(ROOT, stage)
            subprocess.run(command, check=True, cwd=ROOT)
            filename = APP_NAME + (".exe" if platform.system() == "Windows" else "")
            hashes = export_workspace(destination, stage / "dist" / filename)
        archive = archive_workspace(destination)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Build failed: {exc}\n")
    print(f"Built {len(hashes)} portable files: {destination}")
    print(f"Archive: {archive}")
    print("Build contains no API key; embed credentials into the final executable separately.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
