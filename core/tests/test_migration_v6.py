"""Миграция v5 → v6: `user_id` становится NOT NULL, схема догоняет свежую.

Главная проверка здесь не «колонка появилась», а «мигрированная база — та же
база, что создаётся с нуля»: `PRAGMA table_info` по всем таблицам, набор
индексов и внешние ключи. Иначе следующая миграция будет опираться на форму,
которой на проде нет.

P2P/воркер удалены в v14: после полной миграции legacy-таблицы `peers`,
`jobs` и `blobs` исчезают, поэтому проверяются только оставшиеся таблицы
(`plays`, `playlists`, `devices`) и чистота внешних ключей на пути v3 → v14.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.db import MIGRATIONS, SCHEMA_VERSION, connect, init_db
from app.users import OWNER_ID
from test_migration_v4 import BLOB_A, BLOB_B, build_v3

REBUILT = ("plays", "playlists", "devices")
LEGACY_TABLES = ("jobs", "peers", "peer_blobs", "blobs", "track_blobs", "rtc_signals")

# Сигнал живёт секунды, но миграция не имеет права его потерять: `rtc_signals`
# ссылается на `peers` ровно так же, как `peer_blobs`.
V5_EXTRA = f"""
INSERT INTO rtc_signals(session_id, from_peer, to_peer, kind, payload)
VALUES('session-1', 'pr_0000000000000001', 'pr_0000000000000002', 'offer', '{{"sdp": "v=0"}}');
"""


def build_v5(path: Path) -> Path:
    """База ровно в том виде, в каком её оставляет v5 на проде.

    Повторяем шаги 4 и 5 руками, а не зовём `init_db`: нужно остановиться на v5,
    чтобы проверить именно переход v5 → v6, а не весь путь с v3.
    """
    build_v3(path, extra=V5_EXTRA)
    with connect(path) as conn:
        for step in MIGRATIONS[4]:
            step(conn)  # type: ignore[operator]
        for step in MIGRATIONS[5]:
            conn.execute(step)  # type: ignore[arg-type]
        conn.execute("PRAGMA user_version = 5")
    return path


def shape(conn: sqlite3.Connection, table: str) -> list[tuple]:
    """Форма таблицы так, как её видит любой клиент: имя, тип, NOT NULL, дефолт, pk."""
    return [
        (row[1], row[2], row[3], row[4], row[5])
        for row in conn.execute(f"PRAGMA table_info({table})")
    ]


def tables(conn: sqlite3.Connection) -> list[str]:
    return sorted(
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    )


def indexes(conn: sqlite3.Connection, table: str) -> list[tuple]:
    return sorted(
        (row[1], tuple(info[2] for info in conn.execute(f"PRAGMA index_info({row[1]})")))
        for row in conn.execute(f"PRAGMA index_list({table})")
    )


def foreign_keys(conn: sqlite3.Connection, table: str) -> list[tuple]:
    return sorted(
        (row[2], row[3], row[4], row[6])
        for row in conn.execute(f"PRAGMA foreign_key_list({table})")
    )


@pytest.fixture()
def fresh_db(tmp_path) -> Path:
    path = tmp_path / "fresh.db"
    init_db(path)
    return path


@pytest.fixture()
def migrated_db(tmp_path) -> Path:
    path = build_v5(tmp_path / "dmu.db")
    init_db(path)
    return path


# --- схема ----------------------------------------------------------------


def test_migrated_schema_matches_fresh_one(migrated_db, fresh_db):
    """Свежая и мигрированная база отличаются только содержимым, не формой."""
    with connect(migrated_db) as old, connect(fresh_db) as new:
        assert tables(old) == tables(new)

        for table in tables(new):
            assert shape(old, table) == shape(new, table), f"форма {table} разошлась"
            assert indexes(old, table) == indexes(new, table), f"индексы {table} разошлись"


def test_user_id_is_not_null_in_rebuilt_tables(migrated_db):
    with connect(migrated_db) as conn:
        for table in REBUILT:
            column = [
                row for row in conn.execute(f"PRAGMA table_info({table})") if row[1] == "user_id"
            ]
            assert column, table
            assert column[0][3] == 1, f"{table}.user_id должен быть NOT NULL"

        # Внешний ключ на users с каскадом: удаление пользователя убирает его данные.
        for table in REBUILT:
            assert ("users", "user_id", "id", "CASCADE") in foreign_keys(conn, table), table


def test_null_user_id_is_rejected(migrated_db):
    with connect(migrated_db) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO playlists(id, user_id, name) VALUES('pl_x', NULL, 'нет')")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO plays(user_id, track_id) VALUES(NULL, 'tr_1')")


def test_rebuild_keeps_indexes(migrated_db, fresh_db):
    with connect(migrated_db) as conn:
        names = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND name NOT LIKE 'sqlite_%'"
            )
        }
    with connect(fresh_db) as conn:
        expected = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND name NOT LIKE 'sqlite_%'"
            )
        }
    assert names == expected
    assert "idx_plays_user" in names
    assert not {"idx_jobs_state", "idx_peer_blobs_hash"} & names


# --- данные ---------------------------------------------------------------


def test_rows_survive_and_still_belong_to_owner(migrated_db):
    with connect(migrated_db) as conn:
        counts = {
            table: conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]
            for table in REBUILT
        }
        owners = {
            row["user_id"]
            for table in REBUILT
            for row in conn.execute(f"SELECT user_id FROM {table}")
        }
        plays = conn.execute("SELECT track_id, seconds, completed FROM plays ORDER BY id").fetchall()

    # plays=2, playlists=1, devices=1 — как в v3; legacy-таблицы удалены.
    assert counts == {"plays": 2, "playlists": 1, "devices": 1}
    assert owners == {OWNER_ID}
    assert [(row["track_id"], row["seconds"], row["completed"]) for row in plays] == [
        ("tr_1", 240, 1),
        ("tr_2", 12, 0),
    ]


def test_legacy_tables_are_dropped_and_foreign_keys_clean(migrated_db):
    """v14 убирает таблицы сети и очереди; битых внешних ключей не остаётся."""
    with connect(migrated_db) as conn:
        names = set(tables(conn))
        assert not (set(LEGACY_TABLES) & names)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_cascade_from_users_now_works(migrated_db):
    """Раньше `user_id` был nullable и каскад молча не срабатывал на NULL."""
    with connect(migrated_db) as conn:
        conn.execute("DELETE FROM users WHERE id = ?", (OWNER_ID,))
        left = {
            table: conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]
            for table in REBUILT
        }

    assert left == {"plays": 0, "playlists": 0, "devices": 0}


def test_migration_is_idempotent(migrated_db):
    with connect(migrated_db) as conn:
        before = conn.execute("SELECT COUNT(*) AS n FROM playlists").fetchone()["n"]

    init_db(migrated_db)
    init_db(migrated_db)

    with connect(migrated_db) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        after = conn.execute("SELECT COUNT(*) AS n FROM playlists").fetchone()["n"]

    assert version == SCHEMA_VERSION
    assert after == before


def test_v6_reruns_after_manual_version_rollback(migrated_db, fresh_db):
    """`user_version` мог слететь: повторный прогон v6 не должен ломать базу."""
    with connect(migrated_db) as conn:
        conn.execute("PRAGMA user_version = 5")

    init_db(migrated_db)

    with connect(migrated_db) as conn, connect(fresh_db) as new:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert tables(conn) == tables(new)
        for table in REBUILT:
            assert shape(conn, table) == shape(new, table), table


def test_v3_database_reaches_current_without_legacy_tables(tmp_path):
    """Полный путь v3 → текущая схема: legacy-таблицы удалены, FK чистые."""
    path = build_v3(tmp_path / "v3.db", extra=V5_EXTRA)

    init_db(path)

    with connect(path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        names = set(tables(conn))
        assert not (set(LEGACY_TABLES) & names)
        assert conn.execute("SELECT COUNT(*) AS n FROM playlists").fetchone()["n"] == 1
        assert conn.execute("SELECT COUNT(*) AS n FROM devices").fetchone()["n"] == 1
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
