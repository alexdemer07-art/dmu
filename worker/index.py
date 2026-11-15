"""Локальный индекс воркера: что где лежит.

VPS хранит метаданные и хеши, но каталог файлов знает только ПК. Индекс — простой JSON
рядом с библиотекой: при потере пересобирается сканированием, поэтому сложная БД не нужна.
"""

from __future__ import annotations

import json
from pathlib import Path


class Index:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: dict = {"peer_id": None, "peer_secret": None, "tracks": {}, "hashes": {}}
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self.data = {"peer_id": None, "peer_secret": None, "tracks": {}, "hashes": {}}
        self.data.setdefault("peer_id", None)
        self.data.setdefault("peer_secret", None)
        self.data.setdefault("tracks", {})
        self.data.setdefault("hashes", {})

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    @property
    def peer_id(self) -> str | None:
        return self.data.get("peer_id")

    @property
    def peer_secret(self) -> str | None:
        return self.data.get("peer_secret")

    def set_peer(self, peer_id: str, secret: str | None) -> None:
        self.data["peer_id"] = peer_id
        self.data["peer_secret"] = secret
        self.save()

    def set_peer_id(self, peer_id: str) -> None:
        self.data["peer_id"] = peer_id
        self.save()

    def add(self, track_id: str, path: Path, sha256: str, size: int, suffix: str, duration: int | None) -> None:
        record = {
            "path": str(path),
            "sha256": sha256,
            "size": size,
            "suffix": suffix,
            "duration": duration,
        }
        self.data["tracks"][track_id] = record
        self.data["hashes"][sha256] = record
        self.save()

    def remove(self, track_id: str) -> None:
        record = self.data["tracks"].pop(track_id, None)
        if record:
            self.data["hashes"].pop(record["sha256"], None)
            self.save()

    def path_for_track(self, track_id: str) -> Path | None:
        record = self.data["tracks"].get(track_id)
        return Path(record["path"]) if record else None

    def path_for_hash(self, sha256: str) -> Path | None:
        record = self.data["hashes"].get(sha256)
        return Path(record["path"]) if record else None

    def hashes(self) -> list[str]:
        return list(self.data["hashes"].keys())

    def shares(self) -> list[dict]:
        return [
            {
                "hash": record["sha256"],
                "size": record["size"],
                "suffix": record["suffix"],
                "duration": record["duration"],
                "track_id": track_id,
            }
            for track_id, record in self.data["tracks"].items()
        ]

    def __len__(self) -> int:
        return len(self.data["tracks"])
