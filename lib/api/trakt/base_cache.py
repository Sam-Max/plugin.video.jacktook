import ast
import contextlib
import os
import sqlite3 as database
import time
from pathlib import Path

import xbmcaddon
from xbmcvfs import translatePath

from lib.utils.kodi.utils import clear_property, get_property, kodilog, set_property

userdata_path = translatePath(xbmcaddon.Addon().getAddonInfo("profile"))
databases_path = os.path.join(userdata_path, "databases/")
database_path_raw = os.path.join(userdata_path, "databases")
trakt_db = translatePath(os.path.join(database_path_raw, "traktcache.db"))
lists_db = translatePath(os.path.join(database_path_raw, "lists.db"))
maincache_db = translatePath(os.path.join(database_path_raw, "maincache.db"))
paginator_db = translatePath(os.path.join(database_path_raw, "paginator.db"))
database_timeout = 20


database_locations = {
    "trakt_db": trakt_db,
    "lists_db": lists_db,
    "maincache_db": maincache_db,
    "paginator_db": paginator_db,
}

INTEGRITY_CHECK_DATABASES = ("trakt_db", "maincache_db", "lists_db")

table_creators = {
    "trakt_db": (
        "CREATE TABLE IF NOT EXISTS trakt_data (id text unique, data text)",
        "CREATE TABLE IF NOT EXISTS watched "
        "(db_type text not null, media_id text not null, season integer, episode integer, "
        "last_played text, title text, unique (db_type, media_id, season, episode))",
        "CREATE TABLE IF NOT EXISTS progress "
        "(db_type text not null, media_id text not null, season integer, episode integer, "
        "resume_point text, curr_time text, last_played text, resume_id integer, title text, "
        "unique (db_type, media_id, season, episode))",
        "CREATE TABLE IF NOT EXISTS watched_status "
        "(db_type text not null, media_id text not null, status text, unique (db_type, media_id))",
    ),
    "lists_db": ("CREATE TABLE IF NOT EXISTS lists (id text unique, data text, expires integer)",),
    "maincache_db": (
        "CREATE TABLE IF NOT EXISTS maincache (id text unique, data text, expires integer)",
    ),
    "paginator_db": (
        "CREATE TABLE IF NOT EXISTS paginated_data "
        "(id text unique, page_number integer, data text, total_pages integer)",
    ),
}

media_prop = "jacktook.%s"
BASE_GET = "SELECT expires, data FROM %s WHERE id = ?"
BASE_SET = "INSERT OR REPLACE INTO %s(id, data, expires) VALUES (?, ?, ?)"
BASE_DELETE = "DELETE FROM %s WHERE id = ?"


def make_database(database_name: str) -> None:
    with contextlib.closing(database.connect(database_locations[database_name])) as dbcon, dbcon:
        for command in table_creators[database_name]:
            dbcon.execute(command)


def setup_databases():
    if not os.path.exists(databases_path):
        os.makedirs(databases_path)
    for database_name in database_locations:
        make_database(database_name)


def connect_database(database_name):
    dbcon = database.connect(
        database_locations[database_name],
        timeout=database_timeout,
        isolation_level=None,
        check_same_thread=False,
    )
    dbcon.execute("PRAGMA synchronous = OFF")
    dbcon.execute("PRAGMA journal_mode = OFF")
    return dbcon


def get_timestamp(offset=0):
    # Offset is in HOURS multiply by 3600 to get seconds
    return int(time.time()) + (offset * 3600)


def check_databases_integrity() -> None:
    """Repair legacy caches in place only when SQLite explicitly reports corruption."""
    for database_name in INTEGRITY_CHECK_DATABASES:
        path = Path(database_locations[database_name])
        try:
            path = path.resolve()
            uri = path.as_uri()
            with contextlib.closing(
                database.connect(uri + "?mode=ro", uri=True, timeout=1)
            ) as dbcon:
                if not _integrity_failed(dbcon):
                    continue
            _repair_cache(database_name, path)
        except FileNotFoundError:
            continue
        except (database.Error, OSError) as error:
            kodilog(f"[DB] Integrity check/recovery skipped for {database_name}: {error}")


def _integrity_failed(connection: database.Connection) -> bool:
    results = connection.execute("PRAGMA integrity_check").fetchall()
    return bool(results) and results != [("ok",)]


def _repair_cache(database_name: str, path: Path) -> None:
    with contextlib.closing(
        database.connect(path.as_uri() + "?mode=rw", uri=True, timeout=1, isolation_level=None)
    ) as original:
        mode = original.execute("PRAGMA journal_mode").fetchone()[0]
        if mode not in ("delete", "truncate", "persist"):
            kodilog(f"[DB] Integrity recovery skipped for {database_name}: journal mode {mode}")
            return
        original.execute("PRAGMA synchronous = FULL")
        # Retain the file lock after ROLLBACK. The backup API starts its own
        # destination transaction and cannot run inside BEGIN EXCLUSIVE.
        if original.execute("PRAGMA locking_mode = EXCLUSIVE").fetchone()[0] != "exclusive":
            raise database.OperationalError("Could not retain exclusive cache lock")
        original.execute("BEGIN EXCLUSIVE")
        try:
            if not _integrity_failed(original):
                return
            original.execute("REINDEX")
            if not _integrity_failed(original):
                original.execute("COMMIT")
                kodilog(f"[DB] Reindexed {database_name} after failed integrity_check")
                return
        finally:
            if original.in_transaction:
                original.execute("ROLLBACK")

        # Do not publish a partial salvage. If a table is unreadable or cannot
        # be copied losslessly, let the caller log it and leave the file alone.
        # SQLite's unnamed temporary database can spill large caches to disk.
        with contextlib.closing(database.connect("")) as clean:
            _copy_cache_contents(original, clean)
            if _integrity_failed(clean):
                raise database.DatabaseError("Rebuilt cache failed integrity_check")
            clean.backup(original)
        kodilog(f"[DB] Rebuilt {database_name} in place after failed integrity_check")


def _copy_cache_contents(original: database.Connection, clean: database.Connection) -> None:
    page_size = original.execute("PRAGMA page_size").fetchone()[0]
    clean.execute(f"PRAGMA page_size = {page_size}")
    objects = original.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL "
        "AND name NOT GLOB 'sqlite_*' ORDER BY rowid"
    ).fetchall()
    with clean:
        for kind, name, sql in objects:
            if kind != "table":
                continue
            if sql.upper().startswith("CREATE VIRTUAL TABLE"):
                raise database.DatabaseError("Virtual tables are not supported in cache recovery")
            clean.execute(sql)
            table = '"' + name.replace('"', '""') + '"'
            rows = original.execute(f"SELECT * FROM {table} NOT INDEXED")
            placeholders = ", ".join("?" for _ in rows.description)
            clean.executemany(f"INSERT INTO {table} VALUES ({placeholders})", rows)
        for kind, _name, sql in objects:
            if kind != "table":
                clean.execute(sql)
        # Preserve internal sequence counters and database header metadata.
        if original.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'sqlite_sequence'"
        ).fetchone():
            clean.execute("DELETE FROM sqlite_sequence")
            clean.executemany(
                "INSERT INTO sqlite_sequence VALUES (?, ?)",
                original.execute("SELECT name, seq FROM sqlite_sequence NOT INDEXED"),
            )
        version = original.execute("PRAGMA user_version").fetchone()[0]
        app_id = original.execute("PRAGMA application_id").fetchone()[0]
        clean.execute(f"PRAGMA user_version = {version}")
        clean.execute(f"PRAGMA application_id = {app_id}")


def purge_expired_cache_rows(connection: database.Connection, database_name: str) -> None:
    """Purge the legacy caches whose expiration is stored as Unix seconds."""
    if database_name == "lists_db":
        connection.execute("DELETE FROM lists WHERE expires <= ?", (get_timestamp(),))
    elif database_name == "maincache_db":
        connection.execute("DELETE FROM maincache WHERE expires <= ?", (get_timestamp(),))


class BaseCache:
    def __init__(self, dbfile, table):
        self.table = table
        self.dbfile = dbfile

    def get(self, string):
        result = None
        try:
            current_time = get_timestamp()
            result = self.get_memory_cache(string, current_time)
            if result is None:
                dbcon = connect_database(self.dbfile)
                cache_data = dbcon.execute(BASE_GET % self.table, (string,)).fetchone()
                if cache_data:
                    if cache_data[0] > current_time:
                        result = self._deserialize(cache_data[1])
                        self.set_memory_cache(result, string, cache_data[0])
                    else:
                        self.delete(string)
        except Exception:
            pass
        return result

    def set(self, string, data, expiration=720):
        try:
            dbcon = connect_database(self.dbfile)
            expires = get_timestamp(expiration)
            dbcon.execute(BASE_SET % self.table, (string, self._serialize(data), int(expires)))
            self.set_memory_cache(data, string, int(expires))
        except Exception:
            return None

    def get_memory_cache(self, string, current_time):
        result = None
        try:
            cachedata = get_property(media_prop % string)
            if cachedata:
                cachedata = self._deserialize(cachedata)
                if cachedata[0] > current_time:
                    result = cachedata[1]
        except Exception:
            pass
        return result

    def set_memory_cache(self, data, string, expires):
        try:
            cachedata = (expires, data)
            cachedata_repr = self._serialize(cachedata)
            set_property(media_prop % string, cachedata_repr)
        except Exception:
            pass

    @staticmethod
    def _serialize(data):
        return repr(data)

    @staticmethod
    def _deserialize(data):
        return ast.literal_eval(data)

    def delete(self, string):
        try:
            dbcon = connect_database(self.dbfile)
            dbcon.execute(BASE_DELETE % self.table, (string,))
            self.delete_memory_cache(string)
        except Exception:
            pass

    def delete_memory_cache(self, string):
        clear_property(media_prop % string)

    def manual_connect(self, dbfile):
        return connect_database(dbfile)
