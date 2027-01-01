"""Run from core with python frontend/tests/server.py. Local, disposable DB and silent media."""
import asyncio
import os
from pathlib import Path
import secrets
import sys
import tempfile
import wave

import uvicorn
from starlette.responses import FileResponse, JSONResponse

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
temp = tempfile.TemporaryDirectory()
os.environ.update(DMU_DOTENV="0", DMU_DB_PATH=temp.name + "/test.db",
                  DMU_SECRET_KEY=secrets.token_hex(32), DMU_USER="listener",
                  DMU_PASSWORD="listen-test", DMU_PUBLIC_URL="http://localhost:8877")
from app.main import app

audio = temp.name + "/silent.wav"
with wave.open(audio, "wb") as file:
    file.setparams((1, 1, 8000, 0, "NONE", ""))
    file.writeframes(b"\x80" * 8000 * 30)
tracks = [dict(id=str(330+i), title=f"Запись {i+1}", artist="Студия",
               artist_id="7", duration=30) for i in range(6)]


# Playwright cannot intercept all requests controlled by a service worker.
catalog_ready = asyncio.Event()
catalog_ready.set()


@app.middleware("http")
async def fixtures(request, call_next):
    path = request.url.path
    if path in ("/test/hold", "/test/resume"):
        if path == "/test/hold":
            catalog_ready.clear()
        else:
            catalog_ready.set()
        return JSONResponse({})
    if path == "/api/home":
        return JSONResponse({"shelves": [
            {"key": title, "title": title, "songs": tracks}
            for title in ("Новые релизы", "Сейчас слушают")
        ]})
    if path in ("/api/search", "/api/wave"):
        await asyncio.wait_for(catalog_ready.wait(), timeout=12)
        if path == "/api/wave" and request.query_params.get("station") == "work":
            return JSONResponse({"tracks": [
                dict(t, artist_id="8", artist="Студия DMU", cover="/api/sample-cover")
                for t in tracks
            ]})
        return JSONResponse({"tracks": tracks})
    if path == "/api/artist/8/picture":
        return JSONResponse({"picture": "/ghost/dance_01.png"})
    if path == "/api/artist/7/picture":
        return JSONResponse({"picture": None})
    if path == "/api/sample-cover":
        return FileResponse(Path(__file__).parents[1] / "out/icons/icon-192.png")
    if path == "/api/podcasts/continue":
        return JSONResponse({"episodes": [
            dict(id="ep1", show_id="show1", title="Выпуск 1",
                 show_title="Подкаст студии", duration=30, cover_url="/api/sample-cover")
        ]})
    if path == "/api/podcasts/home":
        return JSONResponse({"shelves": []})
    if path == "/api/podcasts/favorites":
        return JSONResponse({"shows": [], "new_episodes": []})
    if path.startswith(("/api/stream/", "/api/podcasts/episodes/ep1/stream")):
        return FileResponse(audio, media_type="audio/wav")
    if path in ("/api/warm", "/api/preview", "/api/podcasts/progress"):
        return JSONResponse({})
    if path.startswith("/api/") and not path.startswith((
        "/api/auth/", "/api/playlists", "/api/likes", "/api/reaction", "/api/listens", "/api/me",
        "/api/play", "/api/artist-pref", "/api/admin/", "/api/stats/"
    )):
        return JSONResponse({}, status_code=404)
    return await call_next(request)


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8877, lifespan="off", log_level="warning")
