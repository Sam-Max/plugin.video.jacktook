"""Translate Kodi settings and opt in to updating the active TorrServer daemon."""

import os
from pathlib import Path
from time import monotonic
from typing import Dict, Optional, Tuple

from xbmcvfs import translatePath

from lib.api.torrserver.client import TorrServer, TorrServerError, notify_if_torrserver_unavailable
from lib.torrserver_builtin import BuiltinTorrServer, platform_key
from lib.utils.kodi.utils import ADDON, kodilog, notification, translation
from lib.utils.torrent.torrserver_init import get_torrserver_api

_PREFIX = "torrserver_daemon_"
_AUTO_SYNC = _PREFIX + "auto_sync"
_INTEGER_FIELDS = (
    "ReaderReadAHead",
    "PreloadCache",
    "RetrackersMode",
    "DownloadRateLimit",
    "UploadRateLimit",
    "ConnectionsLimit",
    "PeersListenPort",
    "DhtConnectionLimit",
    "TorrentDisconnectTimeout",
)
_BOOLEAN_FIELDS = (
    "EnableIPv6",
    "DisableTCP",
    "DisableUTP",
    "DisablePEX",
    "DisableUPNP",
    "DisableDHT",
    "DisableUpload",
    "ForceEncrypt",
    "UseDisk",
    "RemoveCacheOnDrop",
    "EnableDebug",
    "EnableDLNA",
    "EnableRutorSearch",
    "EnableTorznabSearch",
)


def get_daemon_settings() -> Dict[str, object]:
    """Map all Kodi daemon options to their typed TorrServer fields."""
    settings: Dict[str, object] = {
        field: ADDON.getSettingInt(_PREFIX + field) for field in _INTEGER_FIELDS
    }
    settings.update({field: ADDON.getSettingBool(_PREFIX + field) for field in _BOOLEAN_FIELDS})
    settings["CacheSize"] = int(ADDON.getSettingInt(_PREFIX + "CacheSize")) * 1024 * 1024
    path = ADDON.getSettingString(_PREFIX + "TorrentsSavePath")
    settings["TorrentsSavePath"] = translatePath(path)
    return settings


def _apply(api: TorrServer, desired: Dict[str, object]) -> None:
    current = api.get_settings()
    # /settings set replaces the entire configuration, including Torznab indexers.
    merged = {**current, **desired}
    if merged != current:
        api.set_settings(merged)


def apply_settings(params: dict) -> None:
    """Apply Kodi's daemon settings once, independently of automatic sync."""
    try:
        _apply(get_torrserver_api(), get_daemon_settings())
    except (TorrServerError, RuntimeError, ValueError) as error:
        kodilog(f"TorrServer settings apply failed: {error}")
        if not notify_if_torrserver_unavailable(error):
            notification(translation(91121))
    else:
        notification(translation(91122))


def _settings_for_owned_server(settings: Dict[str, object], data_dir: Path) -> None:
    if platform_key() == "android_arm":
        # The Rutor database consumes too much address space in 32-bit Kodi.
        settings["EnableRutorSearch"] = False
    path = str(settings["TorrentsSavePath"])
    if not (os.path.isdir(path) and os.access(path, os.W_OK | os.X_OK)):
        fallback = data_dir / "torrents"
        fallback.mkdir(parents=True, exist_ok=True)
        settings["TorrentsSavePath"] = str(fallback)


class DaemonSettingsSync:
    """Apply on initial reconciliation and settings or managed server changes."""

    def __init__(self) -> None:
        self._last: Optional[
            Tuple[TorrServer, Dict[str, object], Optional[BuiltinTorrServer]]
        ] = None
        self._retry_after = 0.0

    def __call__(self, server: Optional[BuiltinTorrServer] = None) -> None:
        if not ADDON.getSettingBool(_AUTO_SYNC):
            self._last = None
            self._retry_after = 0.0
            return

        try:
            api = get_torrserver_api()
            desired = get_daemon_settings()
            signature = (api, desired, server)
            if signature == self._last and (
                not self._retry_after or monotonic() < self._retry_after
            ):
                return
            self._last = signature
            applied = dict(desired)
            if server is not None and server.started_by_us:
                _settings_for_owned_server(applied, server.data_dir)
            _apply(api, applied)
            self._retry_after = 0.0
        except (TorrServerError, OSError, RuntimeError, ValueError) as error:
            self._retry_after = monotonic() + 30
            kodilog(f"TorrServer settings sync failed: {error}")


sync_daemon_settings = DaemonSettingsSync()
