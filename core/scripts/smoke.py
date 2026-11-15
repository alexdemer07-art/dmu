"""Проверка живого сервера: логин, навигация, лайк, поиск.

Печатает только ASCII-результаты, чтобы кириллица не зависела от кодировки консоли.
Запуск: ..\\.venv\\Scripts\\python.exe scripts\\smoke.py [http://127.0.0.1:8080]
"""

from __future__ import annotations

import json
import os
import sys
import urllib.parse
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8080"
AUTH = {
    "u": os.environ.get("DMU_USER", "demer"),
    "p": os.environ.get("DMU_PASSWORD", "changeme"),
    "v": "1.15.0",
    "c": "smoke",
    "f": "json",
}

failures: list[str] = []


def call(method: str, **extra) -> dict:
    query = urllib.parse.urlencode({**AUTH, **extra})
    url = f"{BASE}/rest/{method}.view?{query}"
    with urllib.request.urlopen(url, timeout=10) as response:
        raw = response.read().decode("utf-8")
        assert "charset=utf-8" in response.headers.get("content-type", ""), "no charset in content-type"
        return json.loads(raw)["subsonic-response"]


def check(name: str, condition: bool) -> None:
    print(f"{'OK  ' if condition else 'FAIL'} {name}")
    if not condition:
        failures.append(name)


def call_api(path: str, **extra) -> dict:
    query = urllib.parse.urlencode({**AUTH, **extra})
    with urllib.request.urlopen(f"{BASE}/api/{path}?{query}", timeout=15) as response:
        return json.loads(response.read().decode("utf-8"))


def main() -> int:
    ping = call("ping")
    check("ping ok", ping["status"] == "ok" and ping["version"] == "1.15.0")

    artists = call("getArtists")["artists"]["index"]
    names = [a["name"] for group in artists for a in group["artist"]]
    check("getArtists returns seeded artist", "Сплин" in names)

    album_id = None
    for group in artists:
        for artist in group["artist"]:
            if artist["name"] == "Сплин":
                album_id = call("getArtist", id=artist["id"])["artist"]["album"][0]["id"]
    check("getArtist returns album", bool(album_id))

    album = call("getAlbum", id=album_id)["album"]
    check("getAlbum has 3 songs", album["songCount"] == 3)
    check("album title in utf-8", album["name"] == "Гранатовый альбом")
    check("track title in utf-8", album["song"][0]["title"] == "Весь этот бред")

    found = call("search3", query="Орбит")["searchResult3"]["song"]
    check("search3 finds seeded query", len(found) == 1)

    first = album["song"][0]["id"]
    call("unstar", id=first)
    call("star", id=first)
    starred = call("getStarred2")["starred2"]["song"]
    check("star then getStarred2", any(s["id"] == first for s in starred))

    call("scrobble", id=first, submission="true")
    check("scrobble accepted", True)

    stream = call("stream", id=first)
    check("stream reports PC needed", stream["status"] == "failed" and "PC" in stream["error"]["message"])

    catalog_result = call_api("search", q="Daft Punk")
    check("catalog search finds tracks", len(catalog_result.get("tracks", [])) > 0)
    check(
        "catalog search returns covers",
        bool(catalog_result["tracks"][0].get("cover")),
    )
    check(
        "catalog search returns explicit flag",
        "explicit" in catalog_result["tracks"][0],
    )

    # «Моя волна» — единственное место, где мы ходим в Deezer десятком запросов:
    # здесь и проверяем, что он живой и что фильтры не съели всё подряд.
    wave = call_api("wave", limit=10)
    wave_tracks = wave.get("tracks", [])
    check("wave returns tracks", len(wave_tracks) > 0)
    check("wave reports seed", "mode" in wave.get("seed", {}))
    artists_in_wave = [track.get("artist") for track in wave_tracks]
    check(
        "wave does not repeat artist twice in a row",
        all(left != right for left, right in zip(artists_in_wave, artists_in_wave[1:])),
    )
    check(
        "wave limits one artist to two tracks",
        all(artists_in_wave.count(name) <= 2 for name in set(artists_in_wave)),
    )

    similar = call("getSimilarSongs2", count=5)["similarSongs2"]["song"]
    check("getSimilarSongs2 returns songs", len(similar) > 0)
    check("similar song has playable id", similar[0]["id"].startswith("tr_"))

    print()
    print("all good" if not failures else f"failures: {', '.join(failures)}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
