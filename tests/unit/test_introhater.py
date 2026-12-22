"""Offline tests for the IntroHater public segments client.

Every HTTP call is stubbed through a fake ``requests.get`` and the module cache
is replaced with an in-memory double, so nothing here touches the network or
the Kodi property store.
"""

from datetime import timedelta

import pytest
import requests

from lib.clients import introhater

SEGMENTS_URL = "https://introhater.com/api/v1/segments/tt0903747:1:1"
BREAKING_BAD_INTRO = [
    {
        "start": 228,
        "end": 246,
        "label": "Intro",
        "votes": 1,
        "verified": True,
        "reportCount": 0,
    }
]


class FakeResponse:
    """Minimal stand-in for a requests response."""

    def __init__(self, status_code=200, body=None, text=""):
        self.status_code = status_code
        self._body = body
        self.text = text

    def json(self):
        if self._body is None:
            raise ValueError("malformed json")
        return self._body


class FakeCache:
    """Minimal stand-in for MemoryCache that records every stored entry."""

    def __init__(self):
        self.store = {}
        self.sets = []

    def get(self, key):
        return self.store.get(key)

    def set(self, key, data, expires=None):
        self.store[key] = data
        self.sets.append((key, data, expires))


class FakeHttp:
    """Records outgoing requests and replays queued responses or exceptions."""

    def __init__(self, monkeypatch):
        self.calls = []
        self.queued = []
        monkeypatch.setattr(introhater.requests, "get", self.get)

    def queue(self, *responses):
        self.queued.extend(responses)

    def get(self, url, params=None, timeout=None):
        self.calls.append({"url": url, "params": params, "timeout": timeout})
        if not self.queued:
            raise AssertionError("unexpected HTTP request")
        response = self.queued.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


@pytest.fixture
def cache(monkeypatch):
    fake = FakeCache()
    monkeypatch.setattr(introhater, "_cache", fake)
    return fake


@pytest.fixture
def http(monkeypatch):
    return FakeHttp(monkeypatch)


# --- request shape and validation -------------------------------------------


def test_uses_the_public_segments_endpoint_with_imdb_id(http, cache):
    http.queue(FakeResponse(200, BREAKING_BAD_INTRO))

    result = introhater.get_segments({"imdb_id": "tt0903747"}, 1, 1)

    assert len(http.calls) == 1
    assert http.calls[0]["url"] == SEGMENTS_URL
    assert http.calls[0]["timeout"] == 5
    assert result["intro"] == {
        "start_ms": 228000,
        "end_ms": 246000,
        "start_sec": 228.0,
        "end_sec": 246.0,
    }


@pytest.mark.parametrize(
    "ids",
    [
        {},
        {"tmdb_id": 1396},
        {"imdb_id": None},
        {"imdb_id": ""},
        {"imdb_id": "1396"},
        {"imdb_id": "tt"},
        {"imdb_id": "ttabc"},
        {"imdb_id": "tt12x"},
        {"imdb_id": 1396},
    ],
)
def test_only_valid_imdb_ids_perform_a_request(http, ids):
    assert introhater.get_segments(ids, 1, 1) is None
    assert http.calls == []


@pytest.mark.parametrize(
    ("season", "episode"),
    [
        (None, 1),
        (1, None),
        (0, 1),
        (1, 0),
        (-1, 1),
        (1, -1),
        ("abc", 1),
        (1, "abc"),
    ],
)
def test_invalid_episode_info_never_performs_a_request(http, season, episode):
    assert introhater.get_segments({"imdb_id": "tt0903747"}, season, episode) is None
    assert http.calls == []


def test_numeric_strings_are_coerced_to_integers(http):
    http.queue(FakeResponse(200, BREAKING_BAD_INTRO))

    introhater.get_segments({"imdb_id": "tt0903747"}, "1", "2")

    assert http.calls[0]["url"] == "https://introhater.com/api/v1/segments/tt0903747:1:2"


# --- response mapping -------------------------------------------------------


def test_maps_intro_recap_and_outro_labels_case_insensitively(http):
    http.queue(
        FakeResponse(
            200,
            [
                {"start": 0, "end": 42, "label": "recap", "votes": 2, "verified": True},
                {"start": 228, "end": 246, "label": "INTRO", "votes": 3, "verified": True},
                {"start": 2400, "end": 2520, "label": "Outro", "votes": 1, "verified": False},
            ],
        )
    )

    result = introhater.get_segments({"imdb_id": "tt0903747"}, 1, 1)

    assert sorted(result) == ["intro", "outro", "recap"]
    assert result["recap"]["start_ms"] == 0
    assert result["recap"]["end_ms"] == 42000
    assert result["intro"]["start_sec"] == 228.0
    assert result["outro"]["start_ms"] == 2400000
    assert result["outro"]["end_ms"] == 2520000


def test_unknown_labels_and_invalid_intervals_are_ignored(http):
    http.queue(
        FakeResponse(
            200,
            [
                {"start": 1, "end": 2, "label": "Preview"},
                {"start": 5, "end": 2, "label": "Intro"},
                {"start": 5, "end": 5, "label": "Recap"},
                {"start": -1, "end": 10, "label": "Outro"},
                {"start": "x", "end": 10, "label": "Intro"},
                {"start": 1, "end": "x", "label": "Intro"},
                "not-an-object",
                {"start": 10, "end": 20, "label": "Intro"},
            ],
        )
    )

    result = introhater.get_segments({"imdb_id": "tt0903747"}, 1, 1)

    assert sorted(result) == ["intro"]
    assert result["intro"]["start_ms"] == 10000
    assert result["intro"]["end_ms"] == 20000


def test_duplicate_segments_prefer_verified_then_votes(http):
    http.queue(
        FakeResponse(
            200,
            [
                {"start": 10, "end": 20, "label": "Intro", "votes": 50, "verified": False},
                {"start": 30, "end": 40, "label": "Intro", "votes": 1, "verified": True},
                {"start": 50, "end": 60, "label": "Intro", "votes": 10, "verified": False},
                {"start": 70, "end": 80, "label": "Intro", "votes": 5, "verified": True},
            ],
        )
    )

    result = introhater.get_segments({"imdb_id": "tt0903747"}, 1, 1)

    assert result["intro"]["start_ms"] == 70000
    assert result["intro"]["end_ms"] == 80000


def test_equal_priority_duplicates_keep_the_first_segment(http):
    http.queue(
        FakeResponse(
            200,
            [
                {"start": 10, "end": 20, "label": "Intro", "votes": 3, "verified": True},
                {"start": 30, "end": 40, "label": "Intro", "votes": 3, "verified": True},
            ],
        )
    )

    result = introhater.get_segments({"imdb_id": "tt0903747"}, 1, 1)

    assert result["intro"]["start_ms"] == 10000


def test_empty_list_is_negatively_cached(http, cache):
    http.queue(FakeResponse(200, []))

    assert introhater.get_segments({"imdb_id": "tt0903747"}, 1, 1) is None
    assert cache.sets[0][1] == introhater._SENTINEL
    assert cache.sets[0][2] == timedelta(hours=24)

    assert introhater.get_segments({"imdb_id": "tt0903747"}, 1, 1) is None
    assert len(http.calls) == 1


# --- caching and failures ---------------------------------------------------


def test_cached_segments_avoid_a_second_request(http, cache):
    http.queue(FakeResponse(200, BREAKING_BAD_INTRO))

    first = introhater.get_segments({"imdb_id": "tt0903747"}, 1, 1)
    second = introhater.get_segments({"imdb_id": "tt0903747"}, 1, 1)

    assert len(http.calls) == 1
    assert second == first
    assert cache.sets[0][2] == timedelta(hours=24)


def test_404_is_negatively_cached(http, cache):
    http.queue(FakeResponse(404, text="not found"))

    assert introhater.get_segments({"imdb_id": "tt0903747"}, 1, 1) is None
    assert cache.sets[0][1] == introhater._SENTINEL

    assert introhater.get_segments({"imdb_id": "tt0903747"}, 1, 1) is None
    assert len(http.calls) == 1


def test_timeout_is_not_negatively_cached(http, cache):
    http.queue(requests.exceptions.Timeout("timed out"))
    http.queue(FakeResponse(200, BREAKING_BAD_INTRO))

    assert introhater.get_segments({"imdb_id": "tt0903747"}, 1, 1) is None
    assert cache.sets == []

    assert introhater.get_segments({"imdb_id": "tt0903747"}, 1, 1) is not None
    assert len(http.calls) == 2


def test_request_exception_returns_none(http, cache):
    http.queue(requests.exceptions.ConnectionError("no route to host"))

    assert introhater.get_segments({"imdb_id": "tt0903747"}, 1, 1) is None
    assert cache.sets == []


def test_unexpected_status_is_not_negatively_cached(http, cache):
    http.queue(FakeResponse(500, text="boom"))
    http.queue(FakeResponse(200, BREAKING_BAD_INTRO))

    assert introhater.get_segments({"imdb_id": "tt0903747"}, 1, 1) is None
    assert cache.sets == []

    assert introhater.get_segments({"imdb_id": "tt0903747"}, 1, 1) is not None
    assert len(http.calls) == 2


def test_malformed_json_returns_none_without_caching(http, cache):
    http.queue(FakeResponse(200, body=None, text="<html>not json</html>"))
    http.queue(FakeResponse(200, BREAKING_BAD_INTRO))

    assert introhater.get_segments({"imdb_id": "tt0903747"}, 1, 1) is None
    assert cache.sets == []

    assert introhater.get_segments({"imdb_id": "tt0903747"}, 1, 1) is not None
    assert len(http.calls) == 2


def test_unexpected_payload_shape_returns_none_without_caching(http, cache):
    http.queue(FakeResponse(200, {"error": "unexpected"}))

    assert introhater.get_segments({"imdb_id": "tt0903747"}, 1, 1) is None
    assert cache.sets == []


def test_empty_usable_segments_are_negatively_cached(http, cache):
    http.queue(FakeResponse(200, [{"start": 1, "end": 2, "label": "Preview"}]))

    assert introhater.get_segments({"imdb_id": "tt0903747"}, 1, 1) is None
    assert cache.sets[0][1] == introhater._SENTINEL
