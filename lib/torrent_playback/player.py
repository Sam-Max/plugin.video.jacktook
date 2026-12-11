"""Observe resolved playback to show live TorrServer status when paused."""

from time import monotonic

import requests
import xbmc

from lib.api.jacktorr.jacktorr import TorrServerError
from lib.torrent_playback.overlay import TorrentStatusOverlay
from lib.utils.kodi.utils import kodilog


def _playing_url(player):
    try:
        return player.getPlayingFile() if player.isPlaying() else ""
    except RuntimeError:
        # Kodi can stop playback between the two calls.
        return ""


def monitor_playback(api, info_hash, url, name):
    """Never show status on a different video or during an unrelated pause."""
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
