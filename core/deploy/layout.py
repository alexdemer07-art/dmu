"""Что приезжает на VPS при деплое сервера.

Единый источник истины — этот манифест: путь в репозитории и путь на сервере
(относительно `/home/demer/dmu`). Разбор HitMo теперь живёт в `core/app/hitmo.py`
и едет вместе с остальным `app/`, отдельный каталог `worker/` удалён.
"""

from __future__ import annotations

from pathlib import Path

# 02_Projects/Dmu: deploy → core → Dmu.
DMU_ROOT = Path(__file__).resolve().parents[2]

# (путь в репозитории, путь на сервере относительно /home/demer/dmu)
SERVER_LAYOUT: tuple[tuple[str, str], ...] = (
    ("core/app", "app"),
    ("core/frontend/out", "web"),
    ("core/requirements.txt", "requirements.txt"),
)


def source_path(relative: str) -> Path:
    """Путь в репозитории до файла из манифеста."""
    return DMU_ROOT / relative


__all__ = ["DMU_ROOT", "SERVER_LAYOUT", "source_path"]
