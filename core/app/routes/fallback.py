"""Заглушки для методов, которые Tempus и другие клиенты спрашивают, а нам они пока не нужны.

Принцип: лучше пустой, но валидный ответ, чем 404 — иначе клиент считает сервер сломанным.
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from ..subsonic import SubsonicError, method_name_from_path, ok

router = APIRouter()

# Метод → что вернуть. Пустые объекты клиенты переживают.
EMPTY_PAYLOADS: dict[str, dict] = {
    "getPlaylists": {"playlists": {}},
    "getPlayQueue": {"playQueue": {}},
    "getNowPlaying": {"nowPlaying": {}},
    "getIndexes": {"indexes": {"ignoredArticles": "", "index": []}},
    "getSongsByGenre": {"songsByGenre": {}},
    "getArtistInfo2": {"artistInfo2": {}},
    "getArtistInfo": {"artistInfo": {}},
    "getAlbumInfo2": {"albumInfo2": {}},
    "getAlbumInfo": {"albumInfo": {}},
    # getSimilarSongs2 живёт в browsing.py: там настоящая волна, а не пустышка.
    "getSimilarSongs": {"similarSongs": {}},
    "getTopSongs": {"topSongs": {}},
    "getLyrics": {"lyrics": {}},
    "getLyricsBySongId": {"lyricsList": {}},
    "getBookmarks": {"bookmarks": {}},
    "getInternetRadioStations": {"internetRadioStations": {}},
    "getShares": {"shares": {}},
    "getPodcasts": {"podcasts": {}},
    "getNewestPodcasts": {"newestPodcasts": {}},
    "getVideos": {"videos": {}},
    "getChatMessages": {"chatMessages": {}},
    "getUsers": {"users": {"user": []}},
    "search2": {"searchResult2": {}},
    "getAlbumList": {"albumList": {}},
    "getStarred": {"starred": {}},
}

# Методы-действия: ответ пустой, но успешный.
NO_CONTENT_METHODS = {
    "createPlaylist",
    "updatePlaylist",
    "deletePlaylist",
    "savePlayQueue",
    "createBookmark",
    "deleteBookmark",
    "setRating",
    "refreshPodcasts",
    "downloadPodcastEpisode",
}

NOT_FOUND_METHODS = {"getPlaylist", "getMusicDirectory", "getVideoInfo"}


@router.get("/{method}")
def fallback(request: Request, method: str) -> object:
    name = method_name_from_path(method)

    if name in EMPTY_PAYLOADS:
        return ok(EMPTY_PAYLOADS[name])
    if name in NO_CONTENT_METHODS:
        return ok()
    if name in NOT_FOUND_METHODS:
        raise SubsonicError(70, f"{name}: nothing here yet")

    raise SubsonicError(0, f"Unsupported method: {name}")
