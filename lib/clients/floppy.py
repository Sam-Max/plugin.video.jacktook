"""Floppy client.

Floppy is a self-hosted media tracker. Its generic scrobble contract lives at
``POST /api/v1/scrobble/`` and accepts start/pause/stop events from playback
clients that are not Plex, Jellyfin or Emby. This module lets Jacktook report
streaming playback to Floppy without routing anything through TMDbHelper, so
local Kodi library playback is never scrobbled.

The same client reads the endpoints used by the Floppy views: playback
progress, tracked movies and TV shows, and user lists.

The payload follows the fields used by Floppy's own TMDbHelper provider:
``action``, ``media_type``, ``ids.tmdb``, ``position_seconds``,
``duration_seconds``, ``progress_percent``, ``completed`` and
``client_event_id``. Episode events also carry season/episode numbers and the
series title.
"""

from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import requests

from lib.utils.kodi.utils import get_setting, kodilog

WATCHED_THRESHOLD = 80.0
REQUEST_TIMEOUT = 10
PAGE_SIZE = 50
MAX_PAGES = 20
# Only the permissions the addon actually reads are required here. Optional
# permissions such as lists:read (absent on default tracking tokens) and
# sync:read (not used by the addon) must not fail the connection test.
READ_CHECKS = (
    ("watchlist:read", "media/movie", {"limit": 1}),
    ("progress:read", "playback/progress", {"limit": 1}),
)


def _clean_id(value):
    if value is None or isinstance(value, bool):
        return None
    value = str(value).strip()
    return value or None


def _positive_integer(value):
    if isinstance(value, bool):
        return None
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _non_negative_integer(value):
    if isinstance(value, bool):
        return None
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def normalize_base_url(base_url):
    """Return a safe ``scheme://host[:port][/path]`` Floppy base URL."""
    base_url = str(base_url or "").strip()
    if not base_url:
        raise ValueError("Floppy base URL is required")

    parsed = urlsplit(base_url)
    try:
        port = parsed.port
    except ValueError as error:
        raise ValueError("Invalid Floppy base URL") from error

    if (
        parsed.scheme.lower() not in ("http", "https")
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Invalid Floppy base URL")

    netloc = parsed.hostname
    if ":" in netloc and not netloc.startswith("["):
        netloc = f"[{netloc}]"
    if port is not None:
        netloc = f"{netloc}:{port}"

    path = parsed.path.rstrip("/")
    if path.endswith("/api/v1"):
        path = path[: -len("/api/v1")]

    return urlunsplit((parsed.scheme.lower(), netloc, path, "", ""))


def build_scrobble_payload(action, data):
    """Build a Floppy scrobble payload from Jacktook playback data."""
    if action not in ("start", "pause", "stop") or not isinstance(data, dict):
        return None

    ids = data.get("ids")
    tmdb_id = _clean_id(ids.get("tmdb_id")) if isinstance(ids, dict) else None
    if not tmdb_id:
        return None

    mode = data.get("mode")
    if mode == "movies":
        media_type = "movie"
        season = None
        episode = None
    elif mode == "tv":
        tv_data = data.get("tv_data")
        if not isinstance(tv_data, dict):
            return None
        season = _non_negative_integer(tv_data.get("season"))
        episode = _positive_integer(tv_data.get("episode"))
        if season is None or episode is None:
            return None
        media_type = "episode"
    else:
        return None

    try:
        progress = round(min(max(float(data.get("progress") or 0), 0), 100), 2)
    except (TypeError, ValueError):
        progress = 0.0

    try:
        position = max(float(data.get("current_time") or 0), 0)
    except (TypeError, ValueError):
        position = 0.0
    try:
        duration = max(float(data.get("total_time") or 0), 0)
    except (TypeError, ValueError):
        duration = 0.0

    if position <= 0 and duration > 0 and progress > 0:
        position = duration * progress / 100

    payload = {
        "action": action,
        "media_type": media_type,
        "ids": {"tmdb": tmdb_id},
        "position_seconds": int(position),
        "duration_seconds": int(duration),
        "progress_percent": progress,
        "client_event_id": f"jacktook:{uuid4()}",
    }

    if action == "stop":
        payload["completed"] = progress >= WATCHED_THRESHOLD

    if media_type == "episode":
        payload["season_number"] = season
        payload["episode_number"] = episode
        series_title = _clean_id(data.get("query")) or _clean_id(data.get("title"))
        if series_title:
            payload["series_title"] = series_title
    else:
        title = _clean_id(data.get("title"))
        if title:
            payload["title"] = title

    return payload


def _clean_text(value):
    if value is None or isinstance(value, bool):
        return ""
    return str(value).strip()


def _non_negative_number(value):
    if isinstance(value, bool):
        return 0.0
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return 0.0
    return number if number > 0 else 0.0


def _external_ids(entry):
    """Collect the provider ids carried by one Floppy entry.

    Explicit ``ids`` win; ``media_id`` is trusted only from the provider
    named by ``source``, so a foreign id is never mistaken for TMDB.
    """
    ids = {}
    if not isinstance(entry, dict):
        return ids
    raw_ids = entry.get("ids")
    if isinstance(raw_ids, dict):
        pairs = (
            ("tmdb", "tmdb"),
            ("tmdb_id", "tmdb"),
            ("imdb", "imdb"),
            ("imdb_id", "imdb"),
            ("tvdb", "tvdb"),
            ("tvdb_id", "tvdb"),
        )
        for key, provider in pairs:
            value = _clean_id(raw_ids.get(key))
            if value and provider not in ids:
                ids[provider] = value
    source = _clean_text(entry.get("source")).lower()
    if source in ("tmdb", "imdb", "tvdb") and source not in ids:
        value = _clean_id(entry.get("media_id"))
        if value:
            ids[source] = value
    return ids


def complete_ids(item):
    """Build the ``tmdb_id``/``imdb_id``/``tvdb_id`` dict sent in view URLs."""
    ids = _external_ids(item)
    complete = {}
    tmdb_id = _clean_id(item.get("tmdb_id")) or ids.get("tmdb")
    if tmdb_id:
        complete["tmdb_id"] = tmdb_id
    if ids.get("imdb"):
        complete["imdb_id"] = ids["imdb"]
    if ids.get("tvdb"):
        complete["tvdb_id"] = ids["tvdb"]
    return complete


def _found_result_id(found, attr):
    results = getattr(found, attr, None) or []
    if not results:
        return None
    try:
        return _clean_id(results[0]["id"])
    except (KeyError, IndexError, TypeError):
        return None


def _resolve_missing_tmdb(item):
    """Resolve a missing TMDB id via the cached ``tmdb_get`` find lookups.

    IMDb is tried first, then TVDB for TV shows and episodes (whose ids
    name the parent show). Returns None when nothing resolves, so the
    caller skips the item instead of guessing.
    """
    ids = item.get("ids") or {}
    imdb_id = _clean_id(ids.get("imdb")) or _clean_id(ids.get("imdb_id"))
    tvdb_id = _clean_id(ids.get("tvdb")) or _clean_id(ids.get("tvdb_id"))
    if not imdb_id and not tvdb_id:
        return None
    is_tv = item.get("media_type") in ("tv", "episode")
    try:
        from lib.clients.tmdb.utils.utils import tmdb_get
    except Exception:
        return None
    try:
        if imdb_id:
            found = tmdb_get("find_by_imdb_id", imdb_id)
            resolved = _found_result_id(found, "tv_results" if is_tv else "movie_results")
            if resolved:
                return resolved
        if is_tv and tvdb_id:
            found = tmdb_get("find_by_tvdb", tvdb_id)
            return _found_result_id(found, "tv_results")
    except Exception:
        return None
    return None


def _apply_tmdb_resolution(item):
    """Fill in a missing TMDB id, or return None when it cannot resolve."""
    if item is None or item.get("tmdb_id"):
        return item
    tmdb_id = _resolve_missing_tmdb(item)
    if not tmdb_id:
        return None
    item = dict(item)
    item["tmdb_id"] = tmdb_id
    ids = dict(item.get("ids") or {})
    ids["tmdb"] = tmdb_id
    item["ids"] = ids
    return item


def normalize_progress_entry(entry):
    """Normalize one ``/playback/progress`` row for the Continue Watching view."""
    if not isinstance(entry, dict):
        return None

    media_type = entry.get("media_type")
    if media_type not in ("movie", "episode"):
        return None

    ids = _external_ids(entry)
    tmdb_id = ids.get("tmdb")
    if not tmdb_id and not ids.get("imdb") and not ids.get("tvdb"):
        return None

    season = episode = None
    if media_type == "episode":
        season = _non_negative_integer(entry.get("season_number"))
        episode = _positive_integer(entry.get("episode_number"))
        if season is None or episode is None:
            return None

    position = _non_negative_number(entry.get("position_seconds"))
    duration = _non_negative_number(entry.get("duration_seconds"))
    percent = 0.0
    if duration > 0:
        percent = min(max(position / duration * 100, 0.0), 100.0)

    series_title = _clean_text(entry.get("series_title"))
    episode_title = _clean_text(entry.get("title"))
    fallback = f"TMDB {tmdb_id}" if tmdb_id else ids.get("imdb") or ids.get("tvdb") or "Unknown"
    title = series_title or episode_title or fallback

    return {
        "mode": "movies" if media_type == "movie" else "tv",
        "media_type": media_type,
        "tmdb_id": tmdb_id,
        "ids": ids,
        "title": title,
        "series_title": series_title,
        "episode_title": episode_title,
        "season": season,
        "episode": episode,
        "image": _clean_text(entry.get("image")),
        "position_seconds": int(position),
        "duration_seconds": int(duration),
        "percent": round(percent, 1),
        "completed": bool(entry.get("completed")),
    }


def normalize_media_entry(entry, media_type):
    """Normalize one ``/media/{movie|tv}`` row for the library views."""
    if not isinstance(entry, dict):
        return None

    item = entry.get("item")
    if not isinstance(item, dict):
        item = entry

    item_media_type = item.get("media_type")
    if item_media_type not in ("movie", "tv") or item_media_type != media_type:
        return None

    raw_ids = item.get("ids")
    ids = {}
    if isinstance(raw_ids, dict):
        ids = {key: str(value) for key, value in raw_ids.items() if value}
    ids.update(_external_ids(item))
    tmdb_id = ids.get("tmdb")
    if not tmdb_id and not ids.get("imdb") and not ids.get("tvdb"):
        return None

    release = _clean_text(item.get("release_datetime"))
    genres = item.get("genres")
    if not isinstance(genres, list):
        genres = []

    title = (
        _clean_text(item.get("title"))
        or (f"TMDB {tmdb_id}" if tmdb_id else None)
        or ids.get("imdb")
        or ids.get("tvdb")
        or "Unknown"
    )

    return {
        "mode": "movies" if media_type == "movie" else "tv",
        "media_type": media_type,
        "tmdb_id": tmdb_id,
        "ids": ids,
        "title": title,
        "original_title": _clean_text(item.get("original_title")),
        "overview": _clean_text(item.get("synopsis")),
        "image": _clean_text(item.get("card_image") or item.get("image")),
        "release_date": release[:10] if release else "",
        "year": release[:4] if release else "",
        "runtime": _positive_integer(item.get("runtime_minutes")),
        "genres": [str(genre) for genre in genres if genre],
        "status": entry.get("status") if isinstance(entry.get("status"), int) else None,
    }


def media_details(item):
    """Build the TMDB-shaped details dict consumed by ``set_media_infoTag``."""
    details = {
        "id": item["tmdb_id"],
        "title": item["title"],
        "name": item["title"],
        "original_title": item.get("original_title") or item["title"],
        "original_name": item.get("original_title") or item["title"],
        "overview": item.get("overview") or "",
        "genres": item.get("genres") or [],
        "poster": item.get("image") or "",
        "fanart": item.get("image") or "",
        "imdb_id": item.get("ids", {}).get("imdb", ""),
        "tvdb_id": item.get("ids", {}).get("tvdb", ""),
    }
    if item.get("runtime"):
        details["runtime"] = item["runtime"]
    if item["mode"] == "tv":
        if item.get("release_date"):
            details["first_air_date"] = item["release_date"]
    elif item.get("release_date"):
        details["release_date"] = item["release_date"]
    return details


def is_floppy_enabled():
    """Return True when Floppy is enabled with a server URL and token."""
    return bool(
        get_setting("floppy_enabled", False)
        and get_setting("floppy_base_url", "")
        and get_setting("floppy_token", "")
    )


def is_floppy_scrobbling_enabled():
    """Return True when Floppy is configured and scrobbling is enabled."""
    return bool(
        get_setting("floppy_enabled", False)
        and get_setting("floppy_scrobbling_enabled", True)
        and get_setting("floppy_base_url", "")
        and get_setting("floppy_token", "")
    )


class FloppyPage:
    """One directory request, advanced using raw rows before local filtering."""

    def __init__(self, offset=0):
        try:
            self.offset = max(0, int(offset))
        except (ValueError, TypeError):
            self.offset = 0
        self.next_offset = None


class FloppyClient:
    def __init__(self):
        self.base_url = get_setting("floppy_base_url", "")
        self.token = get_setting("floppy_token", "")

    @property
    def headers(self):
        return {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
        }

    def api_url(self, path):
        base_url = normalize_base_url(self.base_url)
        return f"{base_url}/api/v1/{path.strip('/')}/"

    def get(self, path, params=None):
        """Read one JSON object from Floppy; return None on any failure."""
        if not self.base_url or not self.token:
            return None
        try:
            url = self.api_url(path)
        except ValueError as error:
            kodilog(f"[FLOPPY] invalid configuration: {error}")
            return None
        try:
            response = requests.get(
                url,
                headers=self.headers,
                params=params,
                timeout=REQUEST_TIMEOUT,
            )
        except requests.RequestException as error:
            kodilog(f"[FLOPPY] GET {path} transport failure ({type(error).__name__})")
            return None
        if response.status_code >= 400:
            kodilog(f"[FLOPPY] GET {path} rejected (HTTP {response.status_code})")
            return None
        try:
            return response.json()
        except ValueError:
            kodilog(f"[FLOPPY] GET {path} returned invalid JSON")
            return None

    def _read_page(self, path, params, page):
        query = dict(params or {}, limit=PAGE_SIZE, offset=page.offset)
        data = self.get(path, query)
        page.next_offset = None
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            return []
        rows = data["results"]
        pagination = data.get("pagination")
        if rows and isinstance(pagination, dict) and pagination.get("next"):
            page.next_offset = page.offset + len(rows)
        return rows

    def get_pages(self, path, params=None, page=None):
        """Directory callers supply a page; keep bounded bulk reads for other callers."""
        if page is not None:
            return self._read_page(path, params, page)
        collected = []
        page = FloppyPage()
        for _ in range(MAX_PAGES):
            collected.extend(self._read_page(path, params, page))
            if page.next_offset is None:
                break
            page = FloppyPage(page.next_offset)
        return collected

    def _connection_status(self, path, params=None, authenticated=True):
        """Return the HTTP status of one connection-test probe, or None on transport failure.

        Kept separate from ``get`` so ordinary reads keep their behavior.
        Probes never log the URL or the token.
        """
        try:
            url = self.api_url(path)
        except ValueError:
            return None
        headers = {"Accept": "application/json"}
        if authenticated:
            headers["Authorization"] = f"Bearer {self.token}"
        try:
            response = requests.get(
                url,
                headers=headers,
                params=params,
                timeout=REQUEST_TIMEOUT,
            )
        except requests.RequestException as error:
            kodilog(f"[FLOPPY] connection test {path} transport failure ({type(error).__name__})")
            return None
        if response.status_code == 200 and not isinstance(response.json(), dict):
            raise ValueError("Expected a Floppy JSON object")
        return response.status_code

    def test_connection(self):
        """Check reachability, then the token against Floppy's core read endpoints.

        The public ``info`` endpoint proves the server is reachable without
        the token. The protected checks are limited to ``watchlist:read``
        and ``progress:read``. Returns ``(ok, detail)`` where detail is a
        stable diagnostic code for the caller to localize; it never
        contains the token.
        """
        if not self.base_url or not self.token:
            return False, "missing-configuration"
        try:
            normalize_base_url(self.base_url)
        except ValueError:
            return False, "invalid-base-url"

        try:
            status = self._connection_status("info", authenticated=False)
        except ValueError:
            return False, "server-error"
        if status is None or 400 <= status < 500:
            return False, "server-unreachable"
        if status != 200:
            return False, "server-error"

        token_proven = False
        for label, path, params in READ_CHECKS:
            try:
                status = self._connection_status(path, params)
            except ValueError:
                return False, "server-error"
            if status == 200:
                token_proven = True
                continue
            if status == 401:
                return False, "invalid-token"
            if status == 403:
                # 403 can mean an invalid/expired token or a missing scope;
                # only a prior successful protected check proves the token.
                if token_proven:
                    return False, f"missing-scope:{label}"
                return False, "invalid-token-or-missing-scope"
            if status is None:
                return False, "server-unreachable"
            return False, "server-error"
        return True, ""

    def get_progress(self, page=None):
        """Return normalized in-progress movies and episodes."""
        entries = self.get_pages("playback/progress", page=page)
        items = (normalize_progress_entry(entry) for entry in entries)
        resolved = (
            _apply_tmdb_resolution(item) for item in items if item and not item["completed"]
        )
        return [item for item in resolved if item]

    def get_media(self, media_type, status=None, page=None):
        """Return normalized tracked movies or TV shows."""
        params = {"status": status} if status is not None else None
        entries = self.get_pages(f"media/{media_type}", params, page=page)
        items = (
            _apply_tmdb_resolution(normalize_media_entry(entry, media_type)) for entry in entries
        )
        return [item for item in items if item]

    def get_lists(self, page=None):
        """Return the server's user lists."""
        return [
            entry
            for entry in self.get_pages("lists", page=page)
            if isinstance(entry, dict) and entry.get("id") is not None
        ]

    def get_list_items(self, list_id, page=None):
        """Return normalized movies, shows and episodes in one list."""
        entries = self.get_pages(f"lists/{int(list_id)}/items", page=page)
        items = []
        for entry in entries:
            item = entry.get("item") if isinstance(entry.get("item"), dict) else entry
            media_type = item.get("media_type")
            if media_type in ("movie", "tv"):
                normalized = normalize_media_entry(entry, media_type)
            elif media_type == "episode":
                normalized = normalize_progress_entry(item)
            else:
                normalized = None
            normalized = _apply_tmdb_resolution(normalized)
            if normalized:
                items.append(normalized)
        return items

    def scrobble(self, action, data):
        if not self.base_url or not self.token:
            return False

        payload = build_scrobble_payload(action, data)
        if payload is None:
            return False

        try:
            base_url = normalize_base_url(self.base_url)
        except ValueError as error:
            kodilog(f"[FLOPPY] invalid configuration: {error}")
            return False

        url = f"{base_url}/api/v1/scrobble/"
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
        }
        try:
            response = requests.post(
                url,
                headers=headers,
                json=payload,
                timeout=REQUEST_TIMEOUT,
            )
        except requests.RequestException as error:
            kodilog(f"[FLOPPY] {action} transport failure ({type(error).__name__})")
            return False

        if response.status_code >= 400:
            kodilog(f"[FLOPPY] {action} rejected (HTTP {response.status_code})")
            return False
        return True
