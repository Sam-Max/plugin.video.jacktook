"""Resolve Jacktook plugin requests to buffered TorrServer streams."""

import json
from io import BytesIO
from urllib.parse import parse_qs, urlsplit

import requests
import xbmcgui
import xbmcplugin

from lib.api.jacktorr.jacktorr import notify_if_torrserver_unavailable
from lib.torrent_playback.buffering import (
    PlaybackCancelledError,
    PlaybackError,
    buffer_file,
    drop_after_failure,
    wait_for_metadata,
)
from lib.torrent_playback.episode_matching import match_episode_file
from lib.torrent_playback.player import monitor_playback
from lib.torrent_playback.routes import RESOLUTION_STATUS_PREFIX
from lib.utils.general.utils import split_url_headers
from lib.utils.kodi.kodi_formats import is_video, strip_common_folder_prefix
from lib.utils.kodi.utils import (
    close_busy_dialog,
    get_addon_handle,
    kodilog,
    notification,
    set_property_no_fallback,
)
from lib.utils.torrent import display_metadata, torrserver_init

MIN_CANDIDATE_BYTES = 100 * 1024**2
# These can load from one URL. Paired subtitle formats such as VobSub cannot.
SUBTITLE_EXTENSIONS = (".srt", ".ass", ".ssa", ".smi", ".vtt")


def _required(params, name):
    value = params.get(name)
    if not value:
        raise PlaybackError(f"Missing torrent playback parameter: {name}")
    return value


def _select_file(info, season, episode):
    candidates = [
        file for file in info.get("file_stats") or []
        if is_video(file.get("path") or "") and (file.get("length") or 0) >= MIN_CANDIDATE_BYTES
    ]
    if not candidates:
        raise PlaybackError("No candidate video files found in torrent")
    if len(candidates) == 1 and (season in (None, "") or episode in (None, "")):
        return candidates[0]

    torrent_title = " ".join(str(info.get(key) or "") for key in ("title", "name"))
    match = match_episode_file(candidates, season, episode, torrent_title)
    if match is not None:
        return match

    close_busy_dialog()
    choice = xbmcgui.Dialog().select("Select file", strip_common_folder_prefix(candidates))
    if choice < 0:
        raise PlaybackCancelledError("Torrent file selection cancelled")
    return candidates[choice]


def _add_torrent(api, action, params):
    title, poster = params.get("title", ""), params.get("poster", "")
    category = params.get("category")
    if action == "play_magnet":
        info_hash = api.add_magnet(
            _required(params, "magnet"), title=title, poster=poster, category=category
        )
    else:
        url, headers = split_url_headers(_required(params, "url"))
        if urlsplit(url).scheme not in ("http", "https"):
            raise PlaybackError("Torrent download must use HTTP or HTTPS")
        try:
            with requests.get(url, headers=headers, stream=True, timeout=30) as response:
                response.raise_for_status()
                torrent = BytesIO(response.content)
                torrent.name = "torrent.torrent"
                info_hash = api.add_torrent_obj(
                    torrent, title=title, poster=poster, category=category,
                )
        except requests.RequestException as exc:
            raise PlaybackError("Failed to download torrent file") from exc
    if title or params.get("description") or poster:
        try:
            display_metadata.save_display_metadata(
                api._base_url, info_hash, title=title, plot=params.get("description", ""),
                poster=poster,
            )
        except (OSError, ValueError) as exc:
            kodilog(f"[TORRSERVER] Could not save display metadata: {type(exc).__name__}")
    return info_hash


def _playlist_subtitles(playlist, file_id):
    subtitles = []
    prefix = "#EXTVLCOPT:input-slave="
    for raw in playlist.splitlines():
        line = raw.strip()
        if line.startswith(prefix):
            subtitles.extend(
                url for url in line[len(prefix):].split("#")
                if url and urlsplit(url).path.lower().endswith(SUBTITLE_EXTENSIONS)
            )
        elif line and not line.startswith("#"):
            if str(file_id) in parse_qs(urlsplit(line).query).get("index", []):
                return subtitles
            subtitles = []
    return []


def _subtitles(api, info_hash, file_id, params):
    downloaded = []
    try:
        paths = json.loads(params.get("subtitles", "[]"))
        if isinstance(paths, list):
            downloaded = [path for path in paths if isinstance(path, str) and path]
    except (ValueError, TypeError):
        kodilog("[TORRSERVER] Ignored invalid downloaded subtitle list")
    try:
        external = _playlist_subtitles(api.get_playlist(info_hash, file_id), file_id)
    except Exception as exc:
        # Optional subtitle discovery must never block an otherwise playable stream.
        kodilog(f"[TORRSERVER] Could not read playlist subtitles: {type(exc).__name__}")
        external = []
    return list(dict.fromkeys(downloaded + external))


def _torrent_hashes(api):
    try:
        return {entry["hash"].lower() for entry in api.torrents(timeout=5)}
    except Exception as exc:
        # Without a snapshot we cannot tell a new torrent from a pre-existing one.
        kodilog(f"[TORRSERVER] Could not check existing torrents: {type(exc).__name__}")
        return None


def _resolve(api, action, params):
    added = False
    if action in ("buffer_and_play", "play_info_hash"):
        info_hash = _required(params, "info_hash")
        if action == "buffer_and_play":
            path = _required(params, "path")
            file_id = _required(params, "file_id")
    else:
        existing = _torrent_hashes(api)
        info_hash = _add_torrent(api, action, params)
        added = existing is not None and info_hash.lower() not in existing

    try:
        info = wait_for_metadata(api, info_hash)
        if action != "buffer_and_play":
            selected = _select_file(info, params.get("season"), params.get("episode"))
            path = _required(selected, "path")
            file_id = str(_required(selected, "id"))
    except Exception:
        if added:
            drop_after_failure(api, info_hash)
        raise
    buffer_file(api, info_hash, file_id)

    url = api.get_stream_url(link=info_hash, file_id=file_id, path=path)
    filename = path.replace("\\", "/").rsplit("/", 1)[-1]
    title = params.get("title") or filename
    item = xbmcgui.ListItem(label=title, path=url, offscreen=True)
    poster = params.get("poster") or info.get("poster")
    if poster:
        item.setArt({"poster": poster})
    tag = item.getVideoInfoTag()
    tag.setTitle(title)
    tag.setPlot(params.get("description", ""))
    # Kodi's default directory scan opens the media URL itself on recent Kodi
    # versions, blocking startup. Use the TorrServer M3U subtitles instead.
    item.setProperty("no-ext-subs-scan", "true")
    subtitles = _subtitles(api, info_hash, file_id, params)
    if subtitles:
        item.setSubtitles(subtitles)
    return item, url, info_hash, filename


def resolve_torrent(action, params):
    """Respond to Kodi's plugin handle once; signal failure to the outer player."""
    handle = get_addon_handle()
    try:
        api = torrserver_init.get_torrserver_api()
        item, url, info_hash, filename = _resolve(api, action, params)
    except Exception as exc:
        token = params.get("resolution_token")
        if token:
            try:
                set_property_no_fallback(RESOLUTION_STATUS_PREFIX + token, "failed")
            except Exception:
                kodilog("[TORRSERVER] Could not report failed resolution")
        xbmcplugin.setResolvedUrl(handle, False, xbmcgui.ListItem(offscreen=True))
        if not isinstance(exc, PlaybackCancelledError):
            kodilog(f"[TORRSERVER] Resolution failed: {type(exc).__name__}")
            if not notify_if_torrserver_unavailable(exc):
                message = (
                    str(exc) if isinstance(exc, PlaybackError) else "TorrServer playback failed"
                )
                notification(message)
        return

    xbmcplugin.setResolvedUrl(handle, True, item)
    try:
        monitor_playback(api, info_hash, url, filename)
    except Exception as exc:
        # The plugin handle is already resolved; overlay failures are non-fatal.
        kodilog(f"[TORRSERVER] Could not monitor playback: {type(exc).__name__}")
