"""Wait for torrent metadata and a playable preload, with Kodi cancellation."""

from queue import Empty, Queue
from threading import Event, Thread
from time import monotonic

import requests
import xbmc
import xbmcgui

from lib.api.torrserver.client import TorrServerError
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


def _retry(operation, deadline, wait_for_retry):
    for retries in range(MAX_RETRIES + 1):
        try:
            return operation()
        except (TorrServerError, requests.RequestException) as exc:
            if isinstance(exc, TorrServerError):
                code = exc.status_code
            else:
                code = exc.response.status_code if exc.response is not None else None
            remaining = deadline - monotonic()
            transient = code in (None, 429) or 500 <= code < 600
            if not transient or retries == MAX_RETRIES or remaining <= 0:
                raise PlaybackError(str(exc)) from exc
            wait_for_retry(retries + 1, min(2**retries, remaining))
            if monotonic() >= deadline:
                raise PlaybackError(str(exc)) from exc


def wait_for_metadata(api, info_hash):
    """Return the refreshed payload, including the newly available file list."""
    monitor = xbmc.Monitor()
    deadline = monotonic() + METADATA_TIMEOUT

    def poll():
        return api.get_torrent_info(info_hash, timeout=5)

    def wait_for_initial_retry(_attempt, delay):
        if monitor.waitForAbort(delay):
            raise PlaybackCancelledError("Kodi aborted torrent playback")

    info = _retry(poll, deadline, wait_for_initial_retry)
    if info.get("stat") != 1:
        return info
    close_busy_dialog()
    progress = xbmcgui.DialogProgress()
    progress.create(ADDON_NAME, "Resolving torrent metadata…")
    try:
        while info.get("stat") == 1:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise PlaybackError("Timed out waiting for torrent metadata")
            progress.update(int(100 * (1 - remaining / METADATA_TIMEOUT)))
            _wait(progress, monitor, min(0.5, remaining))
            info = _retry(poll, deadline, lambda _attempt, delay: _wait(progress, monitor, delay))
        return info
    finally:
        progress.close()


def _run_preload(api, info_hash, file_id, errors, deadline, stop):
    def wait_for_retry(_attempt, delay):
        if stop.wait(delay):
            raise PlaybackCancelledError("Torrent preload stopped")

    try:
        _retry(lambda: api.preload_torrent(info_hash, file_id), deadline, wait_for_retry)
    except Exception as exc:
        errors.put(exc)


def _check_preload_error(errors):
    try:
        error = errors.get_nowait()
    except Empty:
        return
    if isinstance(error, PlaybackError):
        raise error
    raise PlaybackError(str(error)) from error


def drop_after_failure(api, info_hash):
    """Best-effort cleanup; never replace the failure that triggered it."""
    try:
        api.drop_torrent(info_hash, timeout=5)
    except Exception as exc:
        kodilog(f"[TORRSERVER] Could not drop torrent after failed playback: {type(exc).__name__}")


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
    errors, stop = Queue(), Event()
    ready = False
    progress.create(ADDON_NAME, "Buffering torrent…")
    deadline = monotonic() + BUFFER_TIMEOUT

    def poll():
        _check_preload_error(errors)
        try:
            return api.get_torrent_file_info(info_hash, file_id)
        finally:
            _check_preload_error(errors)

    def wait_for_retry(attempt, delay):
        _check_preload_error(errors)
        progress.update(0, f"Retrying TorrServer ({attempt}/{MAX_RETRIES})…")
        _wait(progress, monitor, delay)

    try:
        Thread(
            target=_run_preload,
            args=(api, info_hash, file_id, errors, deadline, stop),
            daemon=True,
        ).start()
        while monotonic() < deadline:
            if progress.iscanceled():
                raise PlaybackCancelledError("Torrent buffering cancelled")
            status = _retry(poll, deadline, wait_for_retry)
            downloaded = max(0, status.get("preloaded_bytes") or 0)
            total = max(0, status.get("preload_size") or 0)
            if total > 0 and downloaded >= total:
                ready = True
                return status
            percent = int(downloaded * 100 / total) if total else 0
            progress.update(percent, _format_status(status, percent, downloaded, total))
            _wait(progress, monitor, min(1, max(0, deadline - monotonic())))
        _check_preload_error(errors)
        raise PlaybackError("Timed out buffering torrent")
    finally:
        stop.set()
        progress.close()
        if not ready:
            drop_after_failure(api, info_hash)
