"""Миграция v3 → v4: пользователи, владельцы старых данных, пересборка ключей.

Проверяем не «колонка появилась», а что после миграции живой человек входит
старым паролем и видит свои лайки и историю. Фикстура — настоящая схема v3
(`fixtures/schema_v3.sql`), а не два CREATE TABLE из головы.
"""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import SCHEMA_VERSION, connect, init_db
from app.main import create_app
from app.security import load_key
from app.users import OWNER_ID, create_user

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "schema_v3.sql"

USER = "demer"
OWNER_PASSWORD = "owner-pass"
BLOB_A = "a" * 64
BLOB_B = "b" * 64
PEER_SECRET_HASH = hashlib.sha256(b"peer-secret").hexdigest()

# Что «было в базе»: артист, альбом, два трека, два лайка, две прослушки,
# плейлист, устройство, задание и два узла сети с расшаренными файлами.
V3_DATA = f"""
INSERT INTO artists(id, name) VALUES('ar_1', 'Сплин');
INSERT INTO albums(id, artist_id, name, year) VALUES('al_1', 'ar_1', 'Гранатовый альбом', 1998);
INSERT INTO tracks(id, album_id, artist_id, title, track_no, duration, suffix, path)
VALUES('tr_1', 'al_1', 'ar_1', 'Романс', 1, 240, 'mp3', 'C:/Music/splin/01.mp3'),
      ('tr_2', 'al_1', 'ar_1', 'Выхода нет', 2, 200, 'mp3', 'C:/Music/splin/02.mp3');
INSERT INTO likes(track_id, created_at) VALUES
    ('tr_1', '2026-11-01 10:00:00'),
    ('tr_2', '2026-11-02 11:00:00');
INSERT INTO plays(track_id, seconds, completed) VALUES('tr_1', 240, 1), ('tr_2', 12, 0);
INSERT INTO playlists(id, name) VALUES('pl_1', 'Дорога');
INSERT INTO playlist_items(playlist_id, track_id, position) VALUES
    ('pl_1', 'tr_1', 1),
    ('pl_1', 'tr_2', 2);
INSERT INTO devices(id, name, free_bytes) VALUES('dev_1', 'Pixel', 5000000);
INSERT INTO jobs(kind, payload, state) VALUES('download', '{{"track_id": "tr_2"}}', 'pending');
INSERT INTO blobs(hash, size, suffix) VALUES('{BLOB_A}', 1000, 'mp3'), ('{BLOB_B}', 2000, 'flac');
INSERT INTO peers(id, name, endpoint, secret_hash, last_seen) VALUES
    ('pr_0000000000000001', 'pc', 'https://pc.example:9100', '{PEER_SECRET_HASH}', '2026-11-15 10:00:00'),
    ('pr_0000000000000002', 'phone', NULL, NULL, '2026-11-15 09:00:00');
INSERT INTO peer_blobs(peer_id, hash, last_seen) VALUES
    ('pr_0000000000000001', '{BLOB_A}', '2026-11-15 10:00:00'),
    ('pr_0000000000000002', '{BLOB_B}', NULL);
INSERT INTO track_blobs(track_id, hash, is_verified) VALUES('tr_1', '{BLOB_A}', 1);
"""


def build_v3(path: Path, extra: str = "") -> Path:
    """Создаёт базу версии 3 со старыми данными."""
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(FIXTURE.read_text(encoding="utf-8"))
        conn.executescript(V3_DATA)
        if extra:
            conn.executescript(extra)
        conn.commit()
    finally:
        conn.close()
    return path


def settings_for(path: Path, secret_key: str, password: str = OWNER_PASSWORD) -> Settings:
    return Settings(
        db_path=path,
        user=USER,
        password=password,
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )


def auth(**extra) -> dict:
    base = {"u": USER, "p": OWNER_PASSWORD, "v": "1.15.0", "c": "test", "f": "json"}
    base.update(extra)
    return base


@pytest.fixture()
def v3_db(tmp_path) -> Path:
    return build_v3(tmp_path / "dmu.db")


# --- схема ----------------------------------------------------------------


def test_v3_database_upgrades_to_current_without_data_loss(v3_db):
    init_db(v3_db)

    with connect(v3_db) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        likes = conn.execute("SELECT COUNT(*) AS n FROM likes").fetchone()["n"]
        plays = conn.execute("SELECT COUNT(*) AS n FROM plays").fetchone()["n"]
        tracks = conn.execute("SELECT COUNT(*) AS n FROM tracks").fetchone()["n"]

    assert version == SCHEMA_VERSION
    assert (likes, plays, tracks) == (2, 2, 2)


def test_new_tables_and_columns_appear(v3_db):
    init_db(v3_db)

    with connect(v3_db) as conn:
        tables = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert {"users", "sessions"} <= tables

        for table in ("likes", "plays", "playlists", "devices", "jobs", "peers"):
            assert "user_id" in _columns(conn, table), table
        assert {"share_scope", "tunnel_url", "tunnel_port"} <= _columns(conn, "peers")
        assert "path" in _columns(conn, "peer_blobs")

        # Колонку tracks.path в этом этапе не удаляем: её уберут отдельно.
        assert "path" in _columns(conn, "tracks")


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def test_owner_shell_has_no_secrets_until_bootstrap(v3_db):
    init_db(v3_db)

    with connect(v3_db) as conn:
        rows = conn.execute("SELECT * FROM users").fetchall()

    assert len(rows) == 1
    assert rows[0]["id"] == OWNER_ID
    assert rows[0]["role"] == "owner"
    # Пароля в базе ещё нет: у миграции нет доступа к DMU_PASSWORD.
    assert rows[0]["password_hash"] is None
    assert rows[0]["subsonic_password_enc"] is None


def test_old_rows_belong_to_owner(v3_db):
    init_db(v3_db)

    with connect(v3_db) as conn:
        owners = {
            row["user_id"]
            for table in ("likes", "plays", "playlists", "devices", "jobs", "peers")
            for row in conn.execute(f"SELECT user_id FROM {table}")
        }
        like_times = [
            row["created_at"]
            for row in conn.execute("SELECT created_at FROM likes ORDER BY track_id")
        ]
        share_scope = conn.execute("SELECT share_scope FROM peers").fetchone()["share_scope"]

    assert owners == {OWNER_ID}, "все старые строки должны достаться владельцу"
    assert like_times == ["2026-11-01 10:00:00", "2026-11-02 11:00:00"], "даты лайков сохранились"
    # Новый узел раздаёт файлы пользователям сервиса, а не всему интернету.
    assert share_scope == "users"


def test_likes_key_is_user_and_track(v3_db):
    init_db(v3_db)

    with connect(v3_db) as conn:
        pk = [
            (row[1], row[5])
            for row in conn.execute("PRAGMA table_info(likes)")
            if row[5]
        ]

    assert [name for name, _ in pk] == ["user_id", "track_id"]


def test_two_users_can_like_the_same_track(v3_db, secret_key):
    """Главная причина пересборки likes: раньше второй лайк молча съедался."""
    init_db(v3_db)

    with connect(v3_db) as conn:
        bob = create_user(conn, load_key(secret_key), "bob", "bob-pass")
        conn.execute(
            "INSERT INTO likes(user_id, track_id) VALUES(?, 'tr_1')", (bob.user_id,)
        )
        rows = conn.execute("SELECT user_id FROM likes WHERE track_id = 'tr_1'").fetchall()

    assert {row["user_id"] for row in rows} == {OWNER_ID, bob.user_id}


def test_playlist_items_get_primary_key(v3_db):
    init_db(v3_db)

    with connect(v3_db) as conn:
        pk = [row[1] for row in conn.execute("PRAGMA table_info(playlist_items)") if row[5]]
        items = conn.execute(
            "SELECT track_id, position FROM playlist_items ORDER BY position"
        ).fetchall()

    assert pk == ["playlist_id", "position"]
    assert [(row["track_id"], row["position"]) for row in items] == [("tr_1", 1), ("tr_2", 2)]


def test_duplicate_positions_are_collapsed(tmp_path):
    """Старая таблица не мешала двум трекам стоять на одной позиции."""
    path = build_v3(
        tmp_path / "dup.db",
        extra="INSERT INTO playlist_items(playlist_id, track_id, position) VALUES('pl_1', 'tr_1', 1);",
    )

    init_db(path)

    with connect(path) as conn:
        items = conn.execute("SELECT track_id, position FROM playlist_items").fetchall()

    assert len(items) == 2, "дубль позиции схлопнут, а не превратился в ошибку"


def test_migration_is_idempotent(v3_db):
    init_db(v3_db)
    init_db(v3_db)

    with connect(v3_db) as conn:
        users = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
        likes = conn.execute("SELECT COUNT(*) AS n FROM likes").fetchone()["n"]

    assert (users, likes) == (1, 2)


def test_v4_reruns_after_manual_version_rollback(v3_db):
    """`user_version` мог слететь: бэкап, ручная правка, старый дамп.

    Повторный прогон v4 не должен ни падать, ни заводить второго владельца,
    ни терять лайки: миграция обязана быть идемпотентной, а не одноразовой.
    """
    init_db(v3_db)
    with connect(v3_db) as conn:
        conn.execute("PRAGMA user_version = 3")

    init_db(v3_db)  # не должно бросить

    with connect(v3_db) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        users = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
        like_owners = {row["user_id"] for row in conn.execute("SELECT user_id FROM likes")}
        like_count = conn.execute("SELECT COUNT(*) AS n FROM likes").fetchone()["n"]
        likes_pk = [row[1] for row in conn.execute("PRAGMA table_info(likes)") if row[5]]

    assert version == SCHEMA_VERSION
    assert users == 1, "второго владельца повторный прогон не создаёт"
    assert like_count == 2, "лайки на месте"
    assert like_owners == {OWNER_ID}
    assert likes_pk == ["user_id", "track_id"], "likes остались в форме v4"


def test_no_broken_foreign_keys_after_rebuild(v3_db):
    init_db(v3_db)

    with connect(v3_db) as conn:
        broken = conn.execute("PRAGMA foreign_key_check").fetchall()

    assert broken == []


# --- вход после миграции --------------------------------------------------


def test_owner_logs_in_with_env_password_after_migration(v3_db, secret_key):
    """Для одного пользователя поведение не меняется: тот же пароль, тот же вход."""
    client = TestClient(create_app(settings_for(v3_db, secret_key)))

    assert client.get("/rest/ping.view", params=auth()).json()["subsonic-response"]["status"] == "ok"

    salt = "salt1"
    token = hashlib.md5((OWNER_PASSWORD + salt).encode()).hexdigest()
    body = client.get(
        "/rest/ping.view", params=auth(p=None, t=token, s=salt)
    ).json()["subsonic-response"]
    assert body["status"] == "ok"


def test_migrated_likes_are_visible_to_owner(v3_db, secret_key):
    client = TestClient(create_app(settings_for(v3_db, secret_key)))

    likes = client.get("/api/likes", params=auth()).json()["tracks"]
    starred = client.get("/rest/getStarred2.view", params=auth()).json()["subsonic-response"]

    assert {track["id"] for track in likes} == {"tr_1", "tr_2"}
    assert len(starred["starred2"]["song"]) == 2


def test_migration_shell_is_not_filled_with_placeholder_password(v3_db, secret_key):
    """Строка владельца из миграции тоже не должна получить `changeme`."""
    with pytest.raises(RuntimeError, match="DMU_PASSWORD"):
        create_app(settings_for(v3_db, secret_key, password="changeme"))

    with connect(v3_db) as conn:
        row = conn.execute("SELECT password_hash FROM users").fetchone()

    assert row is not None
    assert row["password_hash"] is None, "пароля в базе так и нет"


def test_bootstrap_takes_password_from_env_once(v3_db, secret_key):
    """Смена DMU_PASSWORD на сервере не переписывает пароль живого пользователя."""
    TestClient(create_app(settings_for(v3_db, secret_key)))

    second = TestClient(
        create_app(settings_for(v3_db, secret_key, password="другой-пароль"))
    )

    assert (
        second.get("/rest/ping.view", params=auth()).json()["subsonic-response"]["status"]
        == "ok"
    )
    assert (
        second.get("/rest/ping.view", params=auth(p="другой-пароль")).json()["subsonic-response"][
            "error"
        ]["code"]
        == 40
    )
