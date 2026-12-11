"""Observe resolved TorrServer playback, from startup through stop."""

from time import monotonic
from urllib.parse import parse_qs, urlsplit

import requests
import xbmc
from xbmcgui import Dialog

from lib.api.jacktorr.jacktorr import (
    TorrServer,
    TorrServerError,
    notify_if_torrserver_unavailable,
)
from lib.torrent_playback.overlay import TorrentStatusOverlay
from lib.utils.kodi import utils as kodi
from lib.utils.kodi.utils import kodilog
from lib.utils.torrent import display_metadata

_BUSY_DIALOG_ACTIVE = "Window.IsActive(busydialog) | Window.IsActive(busydialognocancel)"
_BUSY_POLL_SECONDS = 0.1
_BUSY_POLL_LIMIT = 100


def _playing_url(player):
    try:
        return player.getPlayingFile() if player.isPlaying() else ""
    except RuntimeError:
        # Kodi can stop playback between the two calls.
        return ""


def _update_torrent_folder(info_hash: str) -> None:
    folder = urlsplit(xbmc.getInfoLabel("Container.FolderPath"))
    library = urlsplit(kodi.build_url("torrents"))
    if folder[:3] != library[:3]:
        return
    params = parse_qs(folder.query)
    action = params.get("action")
    if action == ["torrent_files"] and params.get("info_hash") == [info_hash]:
        kodi.execute_builtin("Action(Back)")
    elif action == ["torrserver_all"] or (
        action == ["torrents"]
        and any(key in params for key in ("list", "category", "uncategorized"))
    ):
        kodi.refresh()


def _ask_to_remove_torrent(api: TorrServer, info_hash: str, monitor: xbmc.Monitor) -> None:
    if not kodi.get_setting("ask_to_delete_torrent", True) or monitor.waitForAbort(0.5):
        return

    for _ in range(_BUSY_POLL_LIMIT):
        if not xbmc.getCondVisibility(_BUSY_DIALOG_ACTIVE):
            break
        if monitor.waitForAbort(_BUSY_POLL_SECONDS):
            return

    if not Dialog().yesno(kodi.translation(91168), kodi.translation(91167)):
        return

    try:
        # Check the same endpoint playback used, before sending a destructive request.
        _ = api.torr_version
        response = api.remove_torrent(info_hash)
    except TorrServerError as error:
        notify_if_torrserver_unavailable(error)
        return
    if response.status_code == 200:
        display_metadata.delete_display_metadata(api._base_url, info_hash)
        _update_torrent_folder(info_hash)


def monitor_playback(api, info_hash, url, name):
    """Monitor only the resolved stream and offer removal after it stops."""
    monitor, player = xbmc.Monitor(), xbmc.Player()
    deadline = monotonic() + 60
    while _playing_url(player) != url:
        if monotonic() >= deadline or monitor.waitForAbort(0.5):
            return

    overlay = None
    next_refresh = 0.0
    try:
        while _playing_url(player) == url:
            if xbmc.getCondVisibility("Player.Paused + Window.IsActive(fullscreenvideo)"):
                if overlay is None:
                    overlay = TorrentStatusOverlay()
                    next_refresh = 0.0
                now = monotonic()
                if now >= next_refresh:
                    next_refresh = now + 1
                    try:
                        info = api.get_torrent_info(info_hash, timeout=5)
                    except (TorrServerError, requests.RequestException):
                        kodilog("[TORRSERVER] Could not refresh pause overlay")
                    else:
                        overlay.update(info, name)
            elif overlay is not None:
                overlay.close()
                overlay = None
            if monitor.waitForAbort(0.2):
                return
    finally:
        if overlay is not None:
            overlay.close()

    _ask_to_remove_torrent(api, info_hash, monitor)
