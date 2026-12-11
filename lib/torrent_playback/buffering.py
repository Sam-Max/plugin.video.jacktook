"""Wait for torrent metadata and a playable preload, with Kodi cancellation."""

from queue import Empty, Queue
from threading import Thread
from time import monotonic

import xbmc
import xbmcgui

from lib.api.jacktorr.jacktorr import TorrServerError
from lib.utils.kodi.utils import ADDON_NAME, bytes_to_human_readable, close_busy_dialog, kodilog

METADATA_TIMEOUT = 30
BUFFER_TIMEOUT = 60
MAX_RETRIES = 3


class PlaybackError(Exception):
    """Playback could not be resolved."""


class PlaybackCancelledError(PlaybackError):
    """Kodi or the user cancelled the request."""


def _wait(progress, monitor, seconds):
    if progress.iscanceled():
        raise PlaybackCancelledError("Torrent playback cancelled")
    if monitor.waitForAbort(seconds):
        raise PlaybackCancelledError("Kodi aborted torrent playback")


def wait_for_metadata(api, info_hash, info):
    """Return the refreshed payload, including the newly available file list."""
    if info.get("stat") != 1:
        return info
    close_busy_dialog()
    monitor, progress = xbmc.Monitor(), xbmcgui.DialogProgress()
    deadline = monotonic() + METADATA_TIMEOUT
    progress.create(ADDON_NAME, "Resolving torrent metadata…")
    try:
        while info.get("stat") == 1:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise PlaybackError("Timed out waiting for torrent metadata")
            progress.update(int(100 * (1 - remaining / METADATA_TIMEOUT)))
            _wait(progress, monitor, min(0.5, remaining))
            info = api.get_torrent_info(info_hash, timeout=5)
        return info
    finally:
        progress.close()


def _run_preload(api, info_hash, file_id, errors):
    try:
        api.preload_torrent(info_hash, file_id)
    except TorrServerError as exc:
        errors.put(exc)


def _format_status(status, percent, downloaded, total):
    name = status.get("name") or ""
    seeds = status.get("connected_seeders") or 0
    peers = status.get("active_peers") or 0
    total_peers = status.get("total_peers") or 0
    speed = bytes_to_human_readable(status.get("download_speed") or 0)
    state = status.get("stat_string") or "Buffering"
    if not total:
        state = "Resolving torrent metadata…"
    return (
        f"{state} - {percent}%\n"
        f"{bytes_to_human_readable(downloaded)} / {bytes_to_human_readable(total)}"
        f" - {speed}/s  S:{seeds} P:{peers}/{total_peers}\n{name}"
    )


def buffer_file(api, info_hash, file_id):
    """Preload in the background while polling the selected file on this thread."""
    close_busy_dialog()
    monitor, progress = xbmc.Monitor(), xbmcgui.DialogProgress()
    errors = Queue()
    ready = False
    progress.create(ADDON_NAME, "Buffering torrent…")
    deadline = monotonic() + BUFFER_TIMEOUT
    retries = 0
    try:
        Thread(target=_run_preload, args=(api, info_hash, file_id, errors), daemon=True).start()
        while monotonic() < deadline:
            if progress.iscanceled():
                raise PlaybackCancelledError("Torrent buffering cancelled")
            try:
                error = errors.get_nowait()
            except Empty:
                pass
            else:
                raise error

            try:
                status = api.get_torrent_file_info(info_hash, file_id)
            except TorrServerError as exc:
                code = exc.status_code
                if retries >= MAX_RETRIES or (code not in (None, 429) and not 500 <= code < 600):
                    raise
                delay = min(2**retries, max(0, deadline - monotonic()))
                retries += 1
                progress.update(0, f"Retrying TorrServer ({retries}/{MAX_RETRIES})…")
                _wait(progress, monitor, delay)
                continue

            retries = 0
            downloaded = max(0, status.get("preloaded_bytes") or 0)
            total = max(0, status.get("preload_size") or 0)
            if total > 0 and downloaded >= total:
                ready = True
                return status
            percent = int(downloaded * 100 / total) if total else 0
            progress.update(percent, _format_status(status, percent, downloaded, total))
            _wait(progress, monitor, min(1, max(0, deadline - monotonic())))
        raise PlaybackError("Timed out buffering torrent")
    finally:
        progress.close()
        if not ready:
            try:
                api.drop_torrent(info_hash)
            except TorrServerError:
                kodilog("[TORRSERVER] Could not drop torrent after failed preload")
