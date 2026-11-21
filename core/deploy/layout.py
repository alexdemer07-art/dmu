"""Что именно приезжает на VPS. Один манифест — один источник правды.

Раньше деплой копировал только `core/app`, поэтому на сервере не было
`worker/hitmo.py`: `from worker import hitmo` падал, и кириллица молча уезжала
на YouTube вместо HitMo. Список ниже — это и есть раскладка; её проверяет
`core/tests/test_deploy_layout.py`, собирая временный «сервер» и импортируя код
оттуда.

Пути — относительно корня проекта (`02_Projects/Dmu`), второй элемент пары —
куда положить на сервере. Сам этот файл на сервер не копируется: он нужен
только на машине, откуда идёт `scp`.
"""

from __future__ import annotations

from pathlib import Path

# 02_Projects/Dmu: deploy → core → Dmu.
DMU_ROOT = Path(__file__).resolve().parents[2]

# (путь в репозитории, путь на сервере относительно /home/demer/dmu)
SERVER_LAYOUT: tuple[tuple[str, str], ...] = (
    ("core/app", "app"),
    ("core/web", "web"),
    # Серверный добытчик импортирует `worker.hitmo`: это единственный файл
    # воркера, который нужен VPS. Весь каталог `worker/` не копируем — там
    # aiortc, туннель и очередь, которых на сервере нет.
    ("worker/__init__.py", "worker/__init__.py"),
    ("worker/hitmo.py", "worker/hitmo.py"),
    ("core/requirements.txt", "requirements.txt"),
)


def source_path(relative: str) -> Path:
    """Путь в репозитории по записи манифеста."""
    return DMU_ROOT / relative


__all__ = ["DMU_ROOT", "SERVER_LAYOUT", "source_path"]
