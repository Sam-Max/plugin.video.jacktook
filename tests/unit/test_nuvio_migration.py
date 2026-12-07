import sqlite3
from contextlib import closing

import pytest

from lib.api.nuvio_store import NuvioStore, setup_nuvio_database

LEGACY_ROWS = (
    (1, "movie:one", "movie", "one", "First"),
    (2, "movie:one", "movie", "one", "Second"),
)


@pytest.mark.parametrize("version", [1, 2], ids=["v1", "stale-v2-header"])
def test_nuvio_migrates_all_rows_and_second_setup_is_a_noop(tmp_path, version):
    path = tmp_path / "nuvio.db"
    with closing(sqlite3.dbapi2.connect(path, isolation_level=None)) as connection:
        connection.execute(
            "CREATE TABLE nuvio_library (profile_id INTEGER NOT NULL, item_key TEXT NOT NULL, "
            "content_type TEXT NOT NULL, content_id TEXT NOT NULL, title TEXT, "
            "PRIMARY KEY (profile_id, item_key))"
        )
        connection.executemany("INSERT INTO nuvio_library VALUES (?, ?, ?, ?, ?)", LEGACY_ROWS)
        connection.execute(
            "CREATE TABLE nuvio_client_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        connection.execute("INSERT INTO nuvio_client_meta VALUES ('origin_client_id', 'original')")
        connection.execute(f"PRAGMA user_version = {version}")

    with closing(sqlite3.dbapi2.connect(path, isolation_level=None)) as connection:
        store = NuvioStore(connection)
        assert store.setup_nuvio_database()
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 2
        rows = connection.execute(
            "SELECT profile_id, item_key, content_type, content_id, title, "
            "tmdb_id, poster, background, description, release_info, imdb_rating, genres, "
            "addon_base_url, added_at_ms, last_event_id, updated_at_ms "
            "FROM nuvio_library ORDER BY profile_id"
        )
        assert [tuple(row) for row in rows] == [
            row + (None,) * 9 + (0, None) for row in LEGACY_ROWS
        ]
        assert [item["title"] for item in store.list_items(1, "movie")] == ["First"]
        assert store.get_or_create_origin_client_id() == "original"
        schema_cookie = connection.execute("PRAGMA schema_version").fetchone()[0]
        trace = []
        connection.set_trace_callback(trace.append)
        assert store.setup_nuvio_database()
        assert not any(sql.startswith(("ALTER TABLE", "PRAGMA user_version =")) for sql in trace)
        assert connection.execute("PRAGMA schema_version").fetchone()[0] == schema_cookie


def test_failed_owned_migration_leaves_existing_db_byte_identical(tmp_path, monkeypatch):
    monkeypatch.setattr(sqlite3, "connect", sqlite3.dbapi2.connect)
    monkeypatch.setattr("lib.api.nuvio_store.databases_path", str(tmp_path))
    path = tmp_path / "nuvio.db"
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "CREATE TABLE nuvio_library (profile_id INTEGER NOT NULL, item_key TEXT NOT NULL, "
            "content_type TEXT NOT NULL, content_id TEXT NOT NULL, title TEXT, "
            "PRIMARY KEY (profile_id, item_key))"
        )
        connection.execute("INSERT INTO nuvio_library VALUES (?, ?, ?, ?, ?)", LEGACY_ROWS[0])
        connection.execute("CREATE TABLE idx_nuvio_library_profile_type (x)")
        connection.execute("PRAGMA user_version = 1")
    before = path.read_bytes()
    assert not setup_nuvio_database()
    assert path.read_bytes() == before


def test_normal_nuvio_connection_restores_baseline_pragmas_after_setup(tmp_path, monkeypatch):
    monkeypatch.setattr(sqlite3, "connect", sqlite3.dbapi2.connect)
    monkeypatch.setattr("lib.api.nuvio_store.databases_path", str(tmp_path))
    with closing(NuvioStore()) as store:
        assert store.setup_nuvio_database()
        assert store.connection.execute("PRAGMA journal_mode").fetchone()[0] == "off"
        assert store.connection.execute("PRAGMA synchronous").fetchone()[0] == 0
    with closing(NuvioStore()) as store:
        assert store.connection.execute("PRAGMA journal_mode").fetchone()[0] == "off"
        assert store.connection.execute("PRAGMA synchronous").fetchone()[0] == 0


def test_setup_schema_non_sqlite_failure_keeps_baseline_error_contract(tmp_path, monkeypatch):
    from lib.api import nuvio_store

    def fail(_connection):
        raise RuntimeError("unexpected schema error")

    logs = []
    monkeypatch.setattr(nuvio_store, "_create_schema", fail)
    monkeypatch.setattr(nuvio_store, "kodilog", logs.append)
    with closing(sqlite3.dbapi2.connect(tmp_path / "nuvio.db")) as connection:
        assert setup_nuvio_database(connection) is False
        assert not connection.in_transaction
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 0
    assert logs == ["[NUVIO] mirror schema setup failed (RuntimeError)"]


def test_current_nuvio_schema_setup_does_not_switch_journal_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(sqlite3, "connect", sqlite3.dbapi2.connect)
    monkeypatch.setattr("lib.api.nuvio_store.databases_path", str(tmp_path))
    with closing(NuvioStore()) as store:
        assert store.setup_nuvio_database()
        trace = []
        store.connection.set_trace_callback(trace.append)
        assert store.setup_nuvio_database()
        assert not any(
            "JOURNAL_MODE" in statement.upper() and "=" in statement for statement in trace
        )


def test_fresh_nuvio_setup_still_creates_empty_usable_store(tmp_path):
    with closing(sqlite3.dbapi2.connect(tmp_path / "nuvio.db")) as connection:
        assert setup_nuvio_database(connection)
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 2
        store = NuvioStore(connection)
        assert store.count(1) == 0
        assert store.get_cursor_event_id(1) == 0


def test_owned_open_failure_propagates(tmp_path, monkeypatch):
    from lib.api import nuvio_store

    monkeypatch.setattr(sqlite3, "connect", sqlite3.dbapi2.connect)
    monkeypatch.setattr(nuvio_store, "nuvio_database_path", lambda: str(tmp_path))
    with pytest.raises(sqlite3.OperationalError, match=r"^unable to open database file$"):
        setup_nuvio_database()
