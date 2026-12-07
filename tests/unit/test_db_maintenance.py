import sqlite3
from contextlib import closing

import pytest

from lib.api.trakt import base_cache
from lib.db.cached import SQLiteCache
from lib.utils.torrent import display_metadata as display


@pytest.fixture
def local_db(tmp_path, monkeypatch):
    path = tmp_path / "maincache.db"
    monkeypatch.setattr(sqlite3, "connect", sqlite3.dbapi2.connect)
    monkeypatch.setattr(base_cache, "databases_path", str(tmp_path))
    monkeypatch.setattr(base_cache, "database_locations", {"maincache_db": str(path)})
    monkeypatch.setattr(base_cache, "INTEGRITY_CHECK_DATABASES", ("maincache_db",))
    base_cache.make_database("maincache_db")
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("INSERT INTO maincache VALUES ('keep', 'payload', 9999999999)")
    return path


def test_setup_databases_propagates_first_failure(tmp_path, monkeypatch):
    visits = []

    def fail(name):
        visits.append(name)
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(base_cache, "databases_path", str(tmp_path))
    monkeypatch.setattr(base_cache, "make_database", fail)
    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        base_cache.setup_databases()
    assert visits == [next(iter(base_cache.database_locations))]


def test_integrity_lock_does_not_replace_database(local_db):
    before = local_db.stat().st_ino
    with closing(sqlite3.connect(local_db)) as connection:
        connection.execute("BEGIN EXCLUSIVE")
        base_cache.check_databases_integrity()
        assert local_db.exists()
        assert local_db.stat().st_ino == before
    with closing(sqlite3.connect(local_db)) as connection:
        assert connection.execute("SELECT id, data FROM maincache").fetchall() == [
            ("keep", "payload")
        ]


def _damage_cache_index(path):
    # Change an index declaration without rebuilding the b-tree: SQLite can still
    # read the table, but integrity_check detects the mismatched index entries.
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("CREATE INDEX broken ON maincache (id)")
        connection.execute("PRAGMA writable_schema = ON")
        connection.execute(
            "UPDATE sqlite_master SET sql = 'CREATE INDEX broken ON maincache (data)' "
            "WHERE name = 'broken'"
        )
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
        assert connection.execute("SELECT * FROM maincache NOT INDEXED").fetchone()[0] == "keep"


def _damage_cache_freelist(path):
    _damage_cache_index(path)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("CREATE INDEX orphan ON maincache (id)")
        connection.execute("PRAGMA writable_schema = ON")
        connection.execute("DELETE FROM sqlite_master WHERE name = 'orphan'")
    with closing(sqlite3.connect(path)) as connection:
        errors = connection.execute("PRAGMA integrity_check").fetchall()
        assert any("never used" in error for (error,) in errors)


def test_recovery_does_not_strand_idle_app_connection(local_db):
    _damage_cache_index(local_db)
    with closing(base_cache.connect_database("maincache_db")) as writer:
        assert not writer.in_transaction
        base_cache.check_databases_integrity()
        writer.execute("INSERT INTO maincache VALUES ('recent','new',9999999999)")
        writer.commit()
    with closing(sqlite3.dbapi2.connect(local_db)) as connection:
        assert connection.execute(
            "SELECT id FROM maincache NOT INDEXED WHERE id='recent'"
        ).fetchall() == [("recent",)]


def test_rebuild_keeps_file_identity_rows_and_preopened_writer(local_db, monkeypatch):
    with closing(sqlite3.connect(local_db)) as connection, connection:
        connection.execute("INSERT INTO maincache VALUES ('also', 'stored', 9999999998)")
    _damage_cache_freelist(local_db)
    before = local_db.stat().st_ino
    connect = sqlite3.connect
    lock_probes = []
    with closing(base_cache.connect_database("maincache_db")) as writer:
        assert not writer.in_transaction
        writer.execute("PRAGMA busy_timeout = 0")

        def assert_writer_locked_out(stage):
            with pytest.raises(sqlite3.OperationalError, match="database is locked"):
                writer.execute("BEGIN IMMEDIATE")
            lock_probes.append(stage)

        class LockProbe(sqlite3.Connection):
            def backup(self, target, **kwargs):
                assert_writer_locked_out("before-backup")

                def progress(status, remaining, total):
                    if remaining:
                        assert_writer_locked_out("during-backup")

                return super().backup(target, pages=1, progress=progress)

        def connect_with_lock_probe(path, *args, **kwargs):
            if path == "":
                assert_writer_locked_out("snapshot")
                return connect(path, *args, factory=LockProbe, **kwargs)
            return connect(path, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(sqlite3, "connect", connect_with_lock_probe)
            base_cache.check_databases_integrity()
        assert lock_probes[:2] == ["snapshot", "before-backup"]
        assert "during-backup" in lock_probes[2:]
        assert local_db.stat().st_ino == before
        with closing(sqlite3.connect(local_db)) as connection:
            assert connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            assert connection.execute(
                "SELECT id, data, expires FROM maincache NOT INDEXED ORDER BY id"
            ).fetchall() == [("also", "stored", 9999999998), ("keep", "payload", 9999999999)]
        writer.execute("INSERT INTO maincache VALUES ('recent','new',9999999999)")
        writer.commit()
    with closing(sqlite3.connect(local_db)) as connection:
        assert connection.execute(
            "SELECT id FROM maincache NOT INDEXED ORDER BY id"
        ).fetchall() == [("also",), ("keep",), ("recent",)]


def test_interrupted_rebuild_keeps_original_bytes(local_db, monkeypatch):
    _damage_cache_freelist(local_db)
    before = local_db.read_bytes()
    copied = []

    class InterruptBackup(sqlite3.Connection):
        def backup(self, target, **kwargs):
            def interrupt(status, remaining, total):
                copied.append((remaining, total))
                raise sqlite3.OperationalError("interrupted backup")

            super().backup(target, pages=1, progress=interrupt)

    def connect(path, *args, **kwargs):
        return sqlite3.dbapi2.connect(path, *args, factory=InterruptBackup, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connect)
    base_cache.check_databases_integrity()
    assert local_db.read_bytes() == before
    assert len(copied) == 1
    remaining, total = copied[0]
    assert 0 < remaining < total


def test_recovery_keeps_db_if_replacement_cannot_open(local_db, monkeypatch):
    _damage_cache_freelist(local_db)
    before = local_db.read_bytes()
    connect = sqlite3.connect
    rejected = []

    def reject_replacement(path, *args, **kwargs):
        if "?mode=ro" not in str(path) and "?mode=rw" not in str(path):
            rejected.append(path)
            raise sqlite3.OperationalError("unable to open database file")
        return connect(path, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", reject_replacement)
    base_cache.check_databases_integrity()
    assert local_db.exists()
    assert local_db.read_bytes() == before
    assert len(rejected) == 1
    assert list(local_db.parent.iterdir()) == [local_db]


def test_recovery_never_unlinks_live_writer(local_db):
    _damage_cache_index(local_db)
    with closing(base_cache.connect_database("maincache_db")) as writer:
        writer.execute("BEGIN IMMEDIATE")
        base_cache.check_databases_integrity()
        writer.execute("INSERT INTO maincache VALUES ('recent', 'new', 9999999999)")
        writer.execute("COMMIT")
    with closing(sqlite3.connect(local_db)) as connection:
        assert connection.execute(
            "SELECT id FROM maincache NOT INDEXED ORDER BY id"
        ).fetchall() == [("keep",), ("recent",)]


def test_integrity_non_ok_result_repairs_cache_without_rebuild(local_db, monkeypatch):
    _damage_cache_index(local_db)
    connect = sqlite3.connect

    def no_rebuild(path, *args, **kwargs):
        assert "?mode=ro" in str(path) or "?mode=rw" in str(path)
        return connect(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", no_rebuild)
        base_cache.check_databases_integrity()
    with closing(sqlite3.connect(local_db)) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert connection.execute("SELECT * FROM maincache").fetchall() == [
            ("keep", "payload", 9999999999)
        ]


def test_integrity_healthy_file_preserves_existing_rows(local_db):
    before = local_db.stat().st_ino
    base_cache.check_databases_integrity()
    assert local_db.stat().st_ino == before
    with closing(sqlite3.connect(local_db)) as connection:
        assert connection.execute("SELECT id, data FROM maincache").fetchall() == [
            ("keep", "payload")
        ]


def test_daily_maintenance_prunes_all_namespaces_and_purges_only_expired(
    local_db, tmp_path, monkeypatch
):
    from lib.services import maintenance

    display_path = str(tmp_path / "display.sqlite")
    monkeypatch.setattr(display, "translatePath", lambda _: display_path)
    monkeypatch.setattr(display, "MAX_ROWS_PER_NAMESPACE", 2)
    monkeypatch.setattr(display.time, "time", lambda: 100)
    namespaces = ("http://test:8090", "http://test:8091")
    for url, hashes in zip(namespaces, ("abcd", "ef")):
        for char in hashes:
            assert display.save_display_metadata(url, char * 40, char)
    with closing(sqlite3.connect(display_path)) as connection, connection:
        connection.execute("UPDATE torrent_display SET expires_at = 100 WHERE title IN ('a', 'e')")
    with closing(sqlite3.connect(local_db)) as connection, connection:
        connection.execute("INSERT INTO maincache VALUES ('expired', 'value', 100)")
    with closing(SQLiteCache(database=str(tmp_path / "hybrid.sqlite"))) as hybrid:
        with closing(sqlite3.connect(tmp_path / "hybrid.sqlite")) as connection, connection:
            connection.executemany(
                "INSERT INTO cached VALUES (?, ?, ?)",
                [("expired", b"old", "2000-01-01"), ("keep", b"new", "2999-01-01")],
            )
        monkeypatch.setattr(maintenance.cache, "db", hybrid)
        maintenance.maintain_databases()
        with closing(sqlite3.connect(tmp_path / "hybrid.sqlite")) as connection:
            assert connection.execute("SELECT key FROM cached").fetchall() == [("keep",)]
    with closing(sqlite3.connect(local_db)) as connection:
        assert connection.execute("SELECT id FROM maincache").fetchall() == [("keep",)]
    with closing(sqlite3.connect(display_path)) as connection:
        assert connection.execute(
            "SELECT title FROM torrent_display ORDER BY title"
        ).fetchall() == [("c",), ("d",), ("f",)]


def test_scheduled_prune_bounds_each_write_transaction(tmp_path, monkeypatch):
    path = str(tmp_path / "display.sqlite")
    monkeypatch.setattr(sqlite3, "connect", sqlite3.dbapi2.connect)
    monkeypatch.setattr(display, "MAX_ROWS_PER_NAMESPACE", 2)
    monkeypatch.setattr(display, "MAX_CLEANUP_ROWS", 2)
    url = "http://test:8090"
    for index in range(11):
        assert display.save_display_metadata(url, f"{index:040x}", str(index), database_path=path)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("UPDATE torrent_display SET updated_at = CAST(title AS INTEGER)")
        connection.execute("UPDATE torrent_display SET expires_at = 0 WHERE updated_at < 5")

    batches = []

    def trace_connect(*args, **kwargs):
        connection = sqlite3.dbapi2.connect(*args, **kwargs)
        changes = 0

        def trace(sql):
            nonlocal changes
            command = sql.strip().upper()
            if command.startswith("BEGIN"):
                changes = connection.total_changes
            elif command == "COMMIT":
                batches.append(connection.total_changes - changes)

        connection.set_trace_callback(trace)
        return connection

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", trace_connect)
        assert display.prune_all_display_metadata(path)
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute(
            "SELECT title FROM torrent_display ORDER BY updated_at"
        ).fetchall() == [("9",), ("10",)]
    assert sum(batches) == 9
    assert all(0 <= count <= 2 for count in batches)
    assert sum(count > 0 for count in batches) >= 5


@pytest.mark.parametrize("expired", [False, True])
@pytest.mark.parametrize("stop_reason", ["pause", "abort"])
def test_scheduled_prune_stops_between_batches_on_pause_or_abort(
    tmp_path, monkeypatch, stop_reason, expired
):
    from lib.services import maintenance

    path = str(tmp_path / "display.sqlite")
    monkeypatch.setattr(sqlite3, "connect", sqlite3.dbapi2.connect)
    monkeypatch.setattr(display, "MAX_ROWS_PER_NAMESPACE", 6)
    monkeypatch.setattr(display, "MAX_CLEANUP_ROWS", 2)
    url = "http://test:8090"
    for index in range(20):
        assert display.save_display_metadata(url, f"{index:040x}", str(index), database_path=path)
    if expired:
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(
                "UPDATE torrent_display SET expires_at = 0 WHERE title IN ('0', '1')"
            )

    batches = []

    class Monitor:
        def abortRequested(self):
            return bool(batches) and stop_reason == "abort"

    def get_property(name):
        assert name == "jacktook.pause_services"
        return "true" if batches and stop_reason == "pause" else ""

    def trace_connect(*args, **kwargs):
        connection = sqlite3.dbapi2.connect(*args, **kwargs)
        changes = 0

        def trace(sql):
            nonlocal changes
            if sql.strip().upper() == "COMMIT" and connection.total_changes > changes:
                changes = connection.total_changes
                batches.append(20 - changes)

        connection.set_trace_callback(trace)
        return connection

    monkeypatch.setattr(maintenance.xbmc, "Monitor", Monitor)
    monkeypatch.setattr(maintenance, "get_property_no_fallback", get_property)
    monkeypatch.setattr(maintenance.base_cache, "check_databases_integrity", lambda: None)
    monkeypatch.setattr(maintenance.cache.db, "clean_up", lambda: None)
    monkeypatch.setattr(maintenance.cache.db, "optimize", lambda: None)
    monkeypatch.setattr(maintenance, "display_metadata_database_path", lambda: path)
    monkeypatch.setattr(maintenance, "_database_paths", lambda: iter(()))
    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", trace_connect)
        maintenance.maintain_databases()

    with closing(sqlite3.connect(path, timeout=0)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        actual = connection.execute("SELECT title FROM torrent_display").fetchall()
    assert len(actual) == 18 and batches == [18]


def test_navigation_prune_still_only_affects_requested_namespace(tmp_path, monkeypatch):
    monkeypatch.setattr(sqlite3, "connect", sqlite3.dbapi2.connect)
    path = str(tmp_path / "display.sqlite")
    first, second = "http://test:8090", "http://test:8091"
    for url in (first, second):
        assert display.save_display_metadata(url, "a" * 40, url, database_path=path)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("UPDATE torrent_display SET expires_at = 0")
    assert display.prune_display_metadata(first, path)
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("SELECT title FROM torrent_display").fetchall() == [(second,)]


def test_navigation_prune_preserves_legacy_overflow_batch(tmp_path, monkeypatch):
    monkeypatch.setattr(sqlite3, "connect", sqlite3.dbapi2.connect)
    monkeypatch.setattr(display, "MAX_ROWS_PER_NAMESPACE", 3)
    monkeypatch.setattr(display, "MAX_CLEANUP_ROWS", 3)
    path = str(tmp_path / "display.sqlite")
    url = "http://test:8090"
    for index in range(4):
        assert display.save_display_metadata(url, f"{index:040x}", str(index), database_path=path)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("UPDATE torrent_display SET updated_at = CAST(title AS INTEGER)")
    assert display.prune_display_metadata(url, path)
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("SELECT title FROM torrent_display").fetchall() == [("3",)]


def test_abort_during_maintenance_does_not_start_vacuum(monkeypatch):
    from lib.services import maintenance

    class Monitor:
        stopped = False

        def abortRequested(self):
            return self.stopped

        def waitForAbort(self, seconds):
            return self.stopped

    monitor = Monitor()

    def stop():
        monitor.stopped = True

    monkeypatch.setattr(maintenance, "get_property_no_fallback", lambda _: "")
    monkeypatch.setattr(maintenance, "maintain_databases", stop)
    monkeypatch.setattr(maintenance, "is_idle", lambda: True)
    monkeypatch.setattr(
        maintenance, "vacuum_databases", lambda _: pytest.fail("VACUUM started after abort")
    )
    maintenance.MaintenanceService(monitor).run()
    assert monitor.stopped


def test_maintenance_tick_logs_error_and_keeps_daily_cadence(monkeypatch):
    from lib.services import maintenance

    now = 0
    ticks = iter([5, maintenance.INTERVAL_SECONDS, maintenance.INTERVAL_SECONDS + 5])
    calls = []
    logs = []

    class Monitor:
        def abortRequested(self):
            return False

        def waitForAbort(self, seconds):
            nonlocal now
            tick = next(ticks, None)
            if tick is None:
                return True
            now = tick
            return False

    def maintain():
        calls.append(now)
        if now == 0:
            raise AttributeError("maintenance dependency unavailable")

    monkeypatch.setattr(maintenance, "get_property_no_fallback", lambda _: "")
    monkeypatch.setattr(maintenance, "monotonic", lambda: now)
    monkeypatch.setattr(maintenance, "maintain_databases", maintain)
    monkeypatch.setattr(maintenance, "is_idle", lambda: False)
    monkeypatch.setattr(maintenance, "kodilog", logs.append)
    maintenance.MaintenanceService(Monitor()).run()

    assert calls == [0, maintenance.INTERVAL_SECONDS]
    assert len(logs) == 1
    assert "maintenance dependency unavailable" in logs[0]


def test_maintenance_continues_if_hybrid_cache_lacks_optimize(monkeypatch):
    from lib.services import maintenance

    calls = []

    class CacheWithoutOptimize:
        def clean_up(self):
            calls.append("clean")

    def prune(path, should_stop):
        calls.append("prune")
        return True

    monkeypatch.setattr(maintenance, "get_property_no_fallback", lambda _: "")
    monkeypatch.setattr(maintenance.base_cache, "check_databases_integrity", lambda: None)
    monkeypatch.setattr(maintenance.cache, "db", CacheWithoutOptimize())
    monkeypatch.setattr(maintenance, "prune_all_display_metadata", prune)
    monkeypatch.setattr(maintenance, "_database_paths", lambda: iter(()))
    maintenance.maintain_databases()

    assert calls == ["clean", "prune"]


def test_interrupted_vacuum_stays_pending_until_next_idle_tick(monkeypatch):
    from lib.services import maintenance

    now = 0
    ticks = iter([5, 10, 15, maintenance.INTERVAL_SECONDS, maintenance.INTERVAL_SECONDS + 10])
    passes = []

    class Monitor:
        def abortRequested(self):
            return False

        def waitForAbort(self, seconds):
            nonlocal now
            tick = next(ticks, None)
            if tick is None:
                return True
            now = tick
            return False

    def vacuum(_processed):
        passes.append(now)
        return now != 0

    monkeypatch.setattr(maintenance, "get_property_no_fallback", lambda _: "")
    monkeypatch.setattr(maintenance, "monotonic", lambda: now)
    monkeypatch.setattr(maintenance, "maintain_databases", lambda: None)
    monkeypatch.setattr(maintenance, "is_idle", lambda: now != 5)
    monkeypatch.setattr(maintenance, "vacuum_databases", vacuum)
    maintenance.MaintenanceService(Monitor()).run()

    assert passes == [0, 10, maintenance.INTERVAL_SECONDS + 10]


def test_resumed_vacuum_pass_skips_completed_databases(tmp_path, monkeypatch):
    from lib.services import maintenance

    ticks = [0, 5, 10, 15, 86400, 86414, 86415]
    upcoming = iter(ticks[1:])
    now = ticks[0]
    calls = []
    waits = []
    paths = []
    for name in ("first", "second"):
        path = tmp_path / name
        path.touch()
        paths.append((name, str(path)))

    class Monitor:
        def abortRequested(self):
            return False

        def waitForAbort(self, seconds):
            nonlocal now
            waits.append(seconds)
            tick = next(upcoming, None)
            if tick is None:
                return True
            now = tick
            return False

    class Connection:
        def __init__(self, path):
            self.name = next(name for name, value in paths if value == path)

        def execute(self, sql):
            if sql == "VACUUM":
                calls.append((now, self.name))
            else:
                assert sql == "PRAGMA freelist_count"
            return self

        def fetchone(self):
            return (1,)

        def close(self):
            pass

    def is_idle():
        if now in (0, 86415):
            return not any(tick == now for tick, _ in calls)
        return now >= 15

    monkeypatch.setattr(maintenance, "get_property_no_fallback", lambda _: "")
    monkeypatch.setattr(maintenance, "monotonic", lambda: now)
    monkeypatch.setattr(maintenance, "maintain_databases", lambda: None)
    monkeypatch.setattr(maintenance, "is_idle", is_idle)
    monkeypatch.setattr(maintenance, "_database_paths", lambda: iter(paths))
    monkeypatch.setattr(maintenance, "_open_existing", Connection)
    maintenance.MaintenanceService(Monitor()).run()

    assert calls == [(0, "first"), (15, "second"), (86415, "first")] and waits == [5] * len(ticks)


def test_loop_defers_vacuum_honors_pause_and_runs_daily(local_db, tmp_path, monkeypatch):
    from lib.services import maintenance

    monkeypatch.setattr(display, "translatePath", lambda _: str(tmp_path / "absent.sqlite"))
    with closing(sqlite3.connect(local_db)) as connection, connection:
        connection.execute("INSERT INTO maincache VALUES ('large', zeroblob(64000), 0)")
        connection.execute("DELETE FROM maincache WHERE id = 'large'")
        assert connection.execute("PRAGMA freelist_count").fetchone()[0] > 0

    # Playback, recent input, and pause each independently defer VACUUM.
    ticks = iter(
        [
            (0, True, False, 60),
            (5, False, True, 60),
            (10, True, False, 60),
            (15, False, False, 59),
            (20, False, False, 60),
            (25, False, False, 60),
            (86404, False, False, 60),
            (86405, False, False, 60),
            (86419, False, False, 60),
            (86420, False, False, 60),
            (86425, False, False, 60),
        ]
    )
    now, paused, playing, idle_time = next(ticks)
    calls = []

    class Monitor:
        def abortRequested(self):
            return False

        def waitForAbort(self, seconds):
            nonlocal now, paused, playing, idle_time
            assert seconds > 0
            tick = next(ticks, None)
            if tick is None:
                return True
            now, paused, playing, idle_time = tick
            return False

    def get_property(name):
        assert name == "jacktook.pause_services"
        return "true" if paused else ""

    vacuum = maintenance.vacuum_databases

    def trace_vacuum(processed):
        calls.append(("vacuum", now))
        return vacuum(processed)

    class Player:
        def isPlaying(self):
            return playing

    monkeypatch.setattr(maintenance, "get_property_no_fallback", get_property)
    monkeypatch.setattr(maintenance, "monotonic", lambda: now)
    monkeypatch.setattr(maintenance.xbmc, "getGlobalIdleTime", lambda: idle_time)
    monkeypatch.setattr(maintenance.xbmc, "Player", Player)
    monkeypatch.setattr(maintenance, "maintain_databases", lambda: calls.append(("maintain", now)))
    monkeypatch.setattr(maintenance, "vacuum_databases", trace_vacuum)
    maintenance.MaintenanceService(Monitor()).run()

    with closing(sqlite3.connect(local_db)) as connection:
        assert connection.execute("PRAGMA freelist_count").fetchone()[0] == 0
        assert connection.execute("SELECT id FROM maincache").fetchall() == [("keep",)]
    assert calls == [
        ("maintain", 5),
        ("vacuum", 20),
        ("maintain", 86405),
        ("vacuum", 86420),
    ]


def test_locked_vacuum_does_not_block_pass_or_future_retry(tmp_path, monkeypatch):
    from lib.services import maintenance

    monkeypatch.setattr(sqlite3, "connect", sqlite3.dbapi2.connect)
    paths = [(name, str(tmp_path / name)) for name in ("locked", "later")]
    for _, path in paths:
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("CREATE TABLE t(data BLOB)")
            conn.execute("INSERT INTO t VALUES ('keep'), (zeroblob(90000))")
            conn.execute("DELETE FROM t WHERE length(data) > 5")
    logs = []
    monkeypatch.setattr(maintenance, "_database_paths", lambda: iter(paths))
    monkeypatch.setattr(maintenance, "_work_stopped", lambda _: False)
    monkeypatch.setattr(maintenance, "is_idle", lambda: True)
    monkeypatch.setattr(maintenance, "kodilog", logs.append)
    _, locked = paths[0]
    _, later = paths[1]
    before = (tmp_path / "locked").read_bytes()
    handled = set()
    with closing(sqlite3.connect(locked)) as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        assert maintenance.vacuum_databases(handled)
        assert (tmp_path / "locked").read_bytes() == before
    with closing(sqlite3.connect(later)) as conn:
        assert conn.execute("PRAGMA freelist_count").fetchone() == (0,)
    assert logs == ["[DB] Vacuum skipped for locked: database is locked"]
    assert handled == {locked, later}
    assert maintenance.vacuum_databases(set())
    with closing(sqlite3.connect(locked)) as conn:
        assert conn.execute("PRAGMA freelist_count").fetchone() == (0,)
        assert conn.execute("SELECT data FROM t").fetchall() == [("keep",)]
