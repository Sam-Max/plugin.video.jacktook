"""IntroHater public API client for intro, recap and outro segments.

IntroHater indexes segments by IMDb id, season and episode and returns ranges
in seconds. It maps onto the same addon segment names (``intro``/``recap``/
``outro``) as the other skip providers, so the player can merge the sources
without conversion. Data is provided under the Open Database License (ODbL).
"""

import math
import re
from datetime import timedelta

import requests
import xbmc

from lib.db.cached import MemoryCache
from lib.utils.kodi.utils import kodilog

LOG = xbmc.LOGINFO

INTROHATER_BASE_URL = "https://introhater.com/api/v1"
INTROHATER_SEGMENTS_PATH = "/segments"
INTROHATER_TIMEOUT = 5
INTROHATER_CACHE_EXPIRY = timedelta(hours=24)

_LABEL_MAP = {
    "intro": "intro",
    "recap": "recap",
    "outro": "outro",
}
_IMDB_ID_PATTERN = re.compile(r"^tt\d+$")

_cache = MemoryCache(database="introhater")
_SENTINEL = "__introhater_none__"


def _coerce_positive_int(value):
    """Return value as a positive int, or None when it is not usable."""
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _coerce_seconds(value):
    """Return value as a non-negative finite float, or None when unusable."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return number


def _coerce_votes(value):
    """Return votes as a non-negative finite float, defaulting to zero."""
    if isinstance(value, bool):
        return 0.0
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(number) or number < 0:
        return 0.0
    return number


def get_valid_imdb_id(ids):
    """Return the ids dict's valid IMDb id, or None when it is not usable."""
    if not isinstance(ids, dict):
        return None

    imdb_id = ids.get("imdb_id")
    if isinstance(imdb_id, str) and _IMDB_ID_PATTERN.match(imdb_id):
        return imdb_id
    return None


def _normalize_segment(candidate):
    """Normalize one IntroHater entry into a player segment and its priority."""
    if not isinstance(candidate, dict):
        return None

    label = candidate.get("label")
    if not isinstance(label, str):
        return None

    segment_name = _LABEL_MAP.get(label.strip().lower())
    if segment_name is None:
        return None

    start_sec = _coerce_seconds(candidate.get("start"))
    end_sec = _coerce_seconds(candidate.get("end"))
    if start_sec is None or end_sec is None or end_sec <= start_sec:
        return None

    segment = {
        "start_ms": int(start_sec * 1000),
        "end_ms": int(end_sec * 1000),
        "start_sec": start_sec,
        "end_sec": end_sec,
    }
    priority = (bool(candidate.get("verified")), _coerce_votes(candidate.get("votes")))
    return segment_name, segment, priority


def _extract_segments(entries):
    """Map IntroHater entries to addon segments, preferring verified then votes."""
    segments = {}
    priorities = {}

    for candidate in entries or []:
        normalized = _normalize_segment(candidate)
        if normalized is None:
            continue

        segment_name, segment, priority = normalized
        if segment_name not in segments or priority > priorities[segment_name]:
            segments[segment_name] = segment
            priorities[segment_name] = priority

    return segments


def get_segments(ids, season, episode):
    """
    Fetch intro, recap and outro segments from IntroHater for an episode.

    Only a valid IMDb id is accepted. Results are cached in memory for 24
    hours, and negative lookups (404, empty list or no usable segments) are
    cached as well.

    Args:
        ids: dict carrying at least a valid "imdb_id" entry.
        season: Season number (int)
        episode: Episode number (int)

    Returns:
        dict keyed by 'intro', 'recap' or 'outro', each value carrying
        'start_ms', 'end_ms', 'start_sec' and 'end_sec'. Types without usable
        segments are omitted, and None is returned when nothing is usable.
    """
    imdb_id = get_valid_imdb_id(ids)
    if imdb_id is None:
        kodilog("IntroHater: No valid IMDb id, skipping request", level=LOG)
        return None

    season_number = _coerce_positive_int(season)
    episode_number = _coerce_positive_int(episode)
    if season_number is None or episode_number is None:
        kodilog("IntroHater: Missing or invalid season/episode, skipping request", level=LOG)
        return None

    cache_key = f"introhater:{imdb_id}:{season_number}:{episode_number}"
    cached = _cache.get(cache_key)
    if cached is not None:
        if cached == _SENTINEL:
            kodilog(f"IntroHater: Cache hit (no data) for {cache_key}", level=LOG)
            return None
        kodilog(f"IntroHater: Cache hit for {cache_key}", level=LOG)
        return cached

    request_url = (
        f"{INTROHATER_BASE_URL}{INTROHATER_SEGMENTS_PATH}/"
        f"{imdb_id}:{season_number}:{episode_number}"
    )
    kodilog(f"IntroHater: Requesting {request_url}", level=LOG)

    try:
        response = requests.get(request_url, timeout=INTROHATER_TIMEOUT)
    except requests.exceptions.Timeout:
        kodilog(f"IntroHater: Request timed out for {cache_key}", level=LOG)
        return None
    except requests.exceptions.RequestException as e:
        kodilog(f"IntroHater: Request failed for {cache_key}: {e}", level=LOG)
        return None

    status_code = response.status_code
    kodilog(f"IntroHater: Response status {status_code} for {cache_key}", level=LOG)

    if status_code == 404:
        kodilog(f"IntroHater: No segments found for {cache_key}", level=LOG)
        _cache.set(cache_key, _SENTINEL, expires=INTROHATER_CACHE_EXPIRY)
        return None

    if status_code != 200:
        kodilog(f"IntroHater: Unexpected status {status_code} for {cache_key}", level=LOG)
        return None

    try:
        data = response.json()
    except ValueError as e:
        kodilog(f"IntroHater: Failed to parse response for {cache_key}: {e}", level=LOG)
        return None

    if not isinstance(data, list):
        kodilog(f"IntroHater: Unexpected response payload for {cache_key}", level=LOG)
        return None

    if not data:
        kodilog(f"IntroHater: No segments found for {cache_key}", level=LOG)
        _cache.set(cache_key, _SENTINEL, expires=INTROHATER_CACHE_EXPIRY)
        return None

    segments = _extract_segments(data)
    if not segments:
        kodilog(f"IntroHater: No usable segments for {cache_key}", level=LOG)
        _cache.set(cache_key, _SENTINEL, expires=INTROHATER_CACHE_EXPIRY)
        return None

    kodilog(f"IntroHater: Got segments for {cache_key}: {sorted(segments)}", level=LOG)
    _cache.set(cache_key, segments, expires=INTROHATER_CACHE_EXPIRY)
    return segments
