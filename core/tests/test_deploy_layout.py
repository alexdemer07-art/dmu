"""Раскладка деплоя: что должно приехать на VPS, чтобы HitMo работал.

На сервере нет каталога `worker/` целиком — копируется только `worker/hitmo.py`.
Раньше его не копировали вообще, `from worker import hitmo` падал, и кириллица
молча уезжала на YouTube. Здесь проверяется не список строк, а собранная
раскладка: копируем её во временный каталог и импортируем ровно так, как это
сделает процесс на VPS.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from deploy import layout

PYTHON = sys.executable

# Проба ровно на то, что ломалось: серверный модуль + разбор HitMo рядом.
IMPORT_PROBE = """
import importlib

from app import sources

hitmo = importlib.import_module("worker.hitmo")
assert hitmo.parse_search("<html></html>") == []
assert callable(hitmo.search)
print("hitmo-ok")
"""


def build(root: Path, skip: tuple[str, ...] = ()) -> Path:
    """Собирает серверную раскладку по манифесту."""
    for relative, target_rel in layout.SERVER_LAYOUT:
        if relative in skip:
            continue
        source = layout.source_path(relative)
        assert source.exists(), f"в манифесте деплоя путь, которого нет: {relative}"
        target = root / target_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, target)
        else:
            shutil.copy2(source, target)
    return root


def run_probe(root: Path) -> subprocess.CompletedProcess:
    """Запускает серверный код из собранной раскладки, без доступа к репозиторию."""
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [PYTHON, "-c", IMPORT_PROBE],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_layout_ships_hitmo(tmp_path):
    """Собранная раскладка поднимает `app.sources` и `worker.hitmo` вместе."""
    root = build(tmp_path / "server")

    result = run_probe(root)

    assert result.returncode == 0, result.stderr
    assert "hitmo-ok" in result.stdout


def test_without_hitmo_the_probe_fails(tmp_path):
    """Без `worker/hitmo.py` проба обязана падать — иначе тест ничего не доказывает."""
    root = build(tmp_path / "server", skip=("worker/hitmo.py",))

    result = run_probe(root)

    assert result.returncode != 0
    assert "worker" in (result.stderr or "")


def test_layout_covers_every_server_import(tmp_path):
    """`app` и `web` на сервере есть — это не только «файлы рядом», но и запуск."""
    root = build(tmp_path / "server")

    assert (root / "app" / "main.py").is_file()
    assert (root / "web" / "index.html").is_file()
    assert (root / "requirements.txt").is_file()
