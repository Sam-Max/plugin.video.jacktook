"""Route names and the session-scoped failure signal used by torrent playback."""

from urllib.parse import parse_qs, parse_qsl, urlsplit

PLAYBACK_ACTIONS = frozenset({
    "buffer_and_play", "play_info_hash", "play_magnet", "torrserver_play_url",
})
RESOLUTION_STATUS_PREFIX = "plugin.video.jacktook.torrserver.resolution_status."
_LEGACY_ACTIONS = {
    "/buffer_and_play": "buffer_and_play",
    "/play_info_hash": "play_info_hash",
    "/play_magnet": "play_magnet",
    "/play_url": "torrserver_play_url",
}


def redirect_cached_playback_url(url: str) -> str:
    """Upgrade an old Jacktook-built locator when replaying a cached source."""
    if not url or not url.startswith("plugin://plugin.video.jacktorr/"):
        return url
    parsed = urlsplit(url)
    action = _LEGACY_ACTIONS.get(parsed.path)
    if action is None:
        return url
    from lib.utils.kodi.utils import build_url

    params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    params.pop("action", None)
    return build_url(action, **params)


def is_playback_url(url: str) -> bool:
    """Distinguish a TorrServer URL from other Jacktook plugin requests."""
    if not url or not url.startswith("plugin://plugin.video.jacktook/"):
        return False
    parsed = urlsplit(url)
    action = parse_qs(parsed.query).get("action", [""])[0]
    return parsed.path == "/" and action in PLAYBACK_ACTIONS
