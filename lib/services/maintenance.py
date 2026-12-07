"""Periodic, best-effort maintenance for local caches."""

import sqlite3
from contextlib import closing
from pathlib import Path
from time import monotonic
from typing import Iterator, Optional, Set, Tuple

import xbmc

from lib.api.trakt import base_cache
from lib.db.cached import cache
from lib.utils.kodi.utils import get_property_no_fallback, kodilog
from lib.utils.torrent.display_metadata import (
    display_metadata_database_path,
    prune_all_display_metadata,
)

PAUSE_SERVICES_PROP = "jacktook.pause_services"
INTERVAL_SECONDS = 24 * 60 * 60
WAIT_SECONDS = 5
MIN_IDLE_SECONDS = 60


def _database_paths() -> Iterator[Tuple[str, str]]:
    yield from base_cache.database_locations.items()
    yield "display metadata", display_metadata_database_path()


def _open_existing(path: str) -> sqlite3.Connection:
    uri = Path(path).resolve().as_uri() + "?mode=rw"
    return sqlite3.connect(uri, uri=True, timeout=1, isolation_level=None)


def _work_stopped(monitor: xbmc.Monitor) -> bool:
    if monitor.abortRequested() is True:
        return True
    return bool(get_property_no_fallback(PAUSE_SERVICES_PROP) == "true")


def maintain_databases() -> None:
    monitor = xbmc.Monitor()
    if _work_stopped(monitor):
        return
    base_cache.check_databases_integrity()
    if _work_stopped(monitor):
        return
    try:
        # The hybrid cache already uses auto_vacuum; reuse its cleanup and lock.
        cache.db.clean_up()
        if _work_stopped(monitor):
            return
        optimize = getattr(cache.db, "optimize", None)
        if callable(optimize):
            optimize()
    except sqlite3.Error as error:
        kodilog(f"[DB] Hybrid cache maintenance skipped: {error}")

    if _work_stopped(monitor):
        return
    display_path = display_metadata_database_path()
    if not prune_all_display_metadata(display_path, lambda: _work_stopped(monitor)):
        kodilog("[DB] Display metadata prune skipped")

    for name, path in _database_paths():
        if _work_stopped(monitor):
            return
        if not Path(path).is_file():
            continue
        try:
            with closing(_open_existing(path)) as connection:
                base_cache.purge_expired_cache_rows(connection, name)
                if _work_stopped(monitor):
                    return
                connection.execute("PRAGMA optimize").fetchall()
        except (sqlite3.Error, OSError) as error:
            kodilog(f"[DB] Maintenance skipped for {name}: {error}")


def is_idle() -> bool:
    return xbmc.getGlobalIdleTime() >= MIN_IDLE_SECONDS and not xbmc.Player().isPlaying()


def vacuum_databases(processed: Set[str]) -> bool:
    """Resume a pass, recording handled paths until the pass reaches the end."""
    monitor = xbmc.Monitor()
    for name, path in _database_paths():
        if path in processed:
            continue
        if _work_stopped(monitor) or not is_idle():
            return False
        if not Path(path).is_file():
            processed.add(path)
            continue
        try:
            with closing(_open_existing(path)) as connection:
                pages = connection.execute("PRAGMA freelist_count").fetchone()[0]
                if _work_stopped(monitor) or not is_idle():
                    return False
                if pages > 0:
                    connection.execute("VACUUM")
        except (sqlite3.Error, OSError) as error:
            kodilog(f"[DB] Vacuum skipped for {name}: {error}")
        processed.add(path)
    return True


class MaintenanceService:
    def __init__(self, monitor: Optional[xbmc.Monitor] = None) -> None:
        self.monitor = monitor if monitor is not None else xbmc.Monitor()

    def run(self) -> None:
        next_maintenance = monotonic()
        next_vacuum = next_maintenance
        vacuum_pending = False
        vacuum_processed: Set[str] = set()
        while not self.monitor.abortRequested():
            try:
                if not _work_stopped(self.monitor):
                    now = monotonic()
                    if now >= next_maintenance:
                        next_maintenance = now + INTERVAL_SECONDS
                        maintain_databases()
                        if _work_stopped(self.monitor):
                            next_maintenance = now
                        else:
                            vacuum_pending = True
                    if (
                        vacuum_pending
                        and now >= next_vacuum
                        and is_idle()
                        and not _work_stopped(self.monitor)
                        and vacuum_databases(vacuum_processed)
                    ):
                        next_vacuum = monotonic() + INTERVAL_SECONDS
                        vacuum_pending = False
                        vacuum_processed.clear()
            except Exception as error:
                kodilog(f"[DB] Maintenance tick failed: {error}")
            if self.monitor.waitForAbort(WAIT_SECONDS):
                return
