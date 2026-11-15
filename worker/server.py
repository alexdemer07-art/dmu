"""HTTP-сервер воркера: отдаёт файлы из библиотеки по туннелю.

Слушает только localhost. Наружу его выставляет обратный SSH-туннель до VPS.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse

from .index import Index


def build_app(index: Index, library_root: Path, peer_id: str | None = None) -> FastAPI:
    app = FastAPI(title="DMU worker", version="0.1.0", docs_url=None, redoc_url=None)

    def _serve(path: Path | None, filename: str | None = None) -> FileResponse:
        if path is None or not path.is_file():
            raise HTTPException(status_code=404, detail="file not found")
        return FileResponse(
            path,
            filename=filename,
            headers={"Accept-Ranges": "bytes"},
        )

    @app.get("/healthz")
    def healthz() -> dict:
        return {
            "status": "ok",
            "peer_id": peer_id,
            "tracks": len(index),
            "library": str(library_root),
        }

    @app.get("/stream/{track_id}")
    def stream(track_id: str) -> FileResponse:
        return _serve(index.path_for_track(track_id))

    @app.get("/download/{track_id}")
    def download(track_id: str) -> FileResponse:
        path = index.path_for_track(track_id)
        return _serve(path, filename=path.name if path else None)

    @app.get("/blob/{sha256}")
    def blob(sha256: str) -> FileResponse:
        return _serve(index.path_for_hash(sha256))

    return app
