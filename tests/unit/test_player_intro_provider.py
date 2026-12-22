"""Player-side tests for the skip-intro provider selector."""

import importlib
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

INTRODB_SEGMENTS = {"intro": {"start_ms": 1000, "end_ms": 90000}}
INTROHATER_SEGMENTS = {
    "intro": {"start_ms": 2000, "end_ms": 80000},
    "recap": {"start_ms": 100, "end_ms": 900},
    "outro": {"start_ms": 120000, "end_ms": 130000},
}
ANISKIP_SEGMENTS = {
    "intro": {"start_ms": 310571, "end_ms": 400571},
    "recap": {"start_ms": 132773, "end_ms": 201296},
}


@pytest.fixture
def fresh_player_module(monkeypatch):
    import xbmc

    import lib

    class FakeKodiPlayer:
        def __init__(self, *args, **kwargs):
            pass

    original_player_module = sys.modules.get("lib.player")

    monkeypatch.setattr(xbmc, "Player", FakeKodiPlayer)
    sys.modules.pop("lib.player", None)
    if hasattr(lib, "player"):
        delattr(lib, "player")

    try:
        from lib.player import JacktookPLayer

        yield JacktookPLayer
    finally:
        sys.modules.pop("lib.player", None)
        if hasattr(lib, "player"):
            delattr(lib, "player")

        if original_player_module is not None:
            sys.modules["lib.player"] = original_player_module
            lib.player = original_player_module


def _player(
    player_class,
    provider="theintrodb",
    anime=False,
    total_time=145.0,
    skip_credits=False,
    skip_auto=True,
):
    player = object.__new__(player_class)
    player.data = {
        "ids": {"tmdb_id": 178319, "imdb_id": "tt0903747"},
        "tv_data": {"season": 3, "episode": 9},
    }
    if anime:
        player.data["anime"] = True
    if provider is not None:
        player.skip_intro_provider = provider
    player.skip_intro_auto = skip_auto
    player.skip_credits_enabled = skip_credits
    player.skip_intro_segments = None
    player.skip_intro_handled = {}
    player.total_time = total_time
    return player


def _wire(
    monkeypatch,
    *,
    introdb=INTRODB_SEGMENTS,
    introhater_segments=INTROHATER_SEGMENTS,
    introdb_error=None,
    introhater_error=None,
    aniskip=ANISKIP_SEGMENTS,
):
    calls = {"introdb": [], "introhater": [], "skip_times": []}

    introdb_module = importlib.import_module("lib.clients.introdb")

    def fake_introdb(ids, season, episode):
        calls["introdb"].append((ids, season, episode))
        if introdb_error is not None:
            raise introdb_error
        return introdb

    monkeypatch.setattr(introdb_module, "get_segments", fake_introdb)

    try:
        introhater_module = importlib.import_module("lib.clients.introhater")
    except ImportError:
        introhater_module = None

    if introhater_module is not None:

        def fake_introhater(ids, season, episode):
            calls["introhater"].append((ids, season, episode))
            if introhater_error is not None:
                raise introhater_error
            return introhater_segments

        monkeypatch.setattr(introhater_module, "get_segments", fake_introhater)

    monkeypatch.setattr("lib.player.time.sleep", lambda seconds: None)
    monkeypatch.setattr(
        "lib.anime.stream_target.resolve_anime_route",
        lambda ids, season, episode, air_date=None: SimpleNamespace(mal_id=59193, absolute=58),
    )
    monkeypatch.setattr(
        "lib.anime.providers.aniskip.get_skip_times",
        lambda mal_id, episode, length: (
            calls["skip_times"].append((mal_id, episode, length)) or aniskip
        ),
    )
    return calls


# --- provider selection -----------------------------------------------------


@pytest.mark.parametrize("provider", ["theintrodb", "introhater", "automatic"])
def test_set_constants_reads_provider_spinner_values(fresh_player_module, monkeypatch, provider):
    player = object.__new__(fresh_player_module)
    player.PLAYLIST = MagicMock()
    calls = []
    values = {
        "skip_intro_enabled": "true",
        "skip_intro_provider": provider,
        "skip_intro_auto": "false",
        "skip_credits_enabled": "false",
    }

    def fake_get_setting(key, default=None):
        calls.append((key, default))
        return values.get(key, default)

    monkeypatch.setattr("lib.player.get_setting", fake_get_setting)
    monkeypatch.setattr("lib.player.clear_property", lambda *_args, **_kwargs: None)

    player.set_constants({"url": "https://example.com/video.mp4"})

    assert player.skip_intro_provider == provider
    assert ("skip_intro_provider", "theintrodb") in calls


def test_missing_or_invalid_provider_defaults_to_theintrodb(fresh_player_module, monkeypatch):
    calls = _wire(monkeypatch)
    player = _player(fresh_player_module, provider=None)
    monkeypatch.setattr(
        "lib.player.get_setting",
        lambda key, default=None: default if key == "skip_intro_provider" else "",
    )

    player.fetch_introdb_segments()

    assert len(calls["introdb"]) == 1
    assert calls["introhater"] == []
    assert player.skip_intro_segments == INTRODB_SEGMENTS


@pytest.mark.parametrize("provider", ["", "bogus", "THEINTRODB"])
def test_empty_invalid_and_case_insensitive_provider_selects_theintrodb(
    fresh_player_module, monkeypatch, provider
):
    calls = _wire(monkeypatch)
    player = _player(fresh_player_module, provider=provider)

    player.fetch_introdb_segments()

    assert len(calls["introdb"]) == 1
    assert calls["introhater"] == []
    assert player.skip_intro_segments == INTRODB_SEGMENTS


def test_introhater_provider_is_exclusive(fresh_player_module, monkeypatch):
    calls = _wire(monkeypatch)
    player = _player(fresh_player_module, provider="introhater")

    player.fetch_introdb_segments()

    assert calls["introdb"] == []
    assert len(calls["introhater"]) == 1
    assert calls["introhater"][0][1:] == (3, 9)
    assert player.skip_intro_segments == INTROHATER_SEGMENTS


def test_automatic_uses_introdb_and_fills_missing_enabled_types(fresh_player_module, monkeypatch):
    calls = _wire(
        monkeypatch,
        introdb={"intro": INTRODB_SEGMENTS["intro"], "recap": {"start_ms": 5, "end_ms": 6}},
        introhater_segments=INTROHATER_SEGMENTS,
    )
    player = _player(fresh_player_module, provider="automatic", skip_credits=True)

    player.fetch_introdb_segments()

    assert len(calls["introdb"]) == 1
    assert len(calls["introhater"]) == 1
    assert player.skip_intro_segments == {
        "intro": INTRODB_SEGMENTS["intro"],
        "recap": {"start_ms": 5, "end_ms": 6},
        "outro": INTROHATER_SEGMENTS["outro"],
    }


def test_automatic_skips_introhater_when_introdb_covers_enabled_types_without_credits(
    fresh_player_module, monkeypatch
):
    calls = _wire(
        monkeypatch,
        introdb={
            "intro": INTRODB_SEGMENTS["intro"],
            "recap": {"start_ms": 5, "end_ms": 6},
        },
    )
    player = _player(fresh_player_module, provider="automatic", skip_credits=False)

    player.fetch_introdb_segments()

    assert len(calls["introdb"]) == 1
    assert calls["introhater"] == []
    assert player.skip_intro_segments == {
        "intro": INTRODB_SEGMENTS["intro"],
        "recap": {"start_ms": 5, "end_ms": 6},
    }


def test_automatic_skips_introhater_when_introdb_covers_all_enabled_types_with_credits(
    fresh_player_module, monkeypatch
):
    complete = {
        "intro": INTRODB_SEGMENTS["intro"],
        "recap": {"start_ms": 5, "end_ms": 6},
        "outro": {"start_ms": 7, "end_ms": 8},
    }
    calls = _wire(monkeypatch, introdb=complete)
    player = _player(fresh_player_module, provider="automatic", skip_credits=True)

    player.fetch_introdb_segments()

    assert len(calls["introdb"]) == 1
    assert calls["introhater"] == []
    assert player.skip_intro_segments == complete


def test_automatic_does_not_fill_disabled_segment_types(fresh_player_module, monkeypatch):
    _wire(
        monkeypatch,
        introdb={"intro": INTRODB_SEGMENTS["intro"]},
        introhater_segments=INTROHATER_SEGMENTS,
    )
    player = _player(
        fresh_player_module,
        provider="automatic",
        skip_credits=False,
        skip_auto=False,
    )

    player.fetch_introdb_segments()

    assert player.skip_intro_segments == {
        "intro": INTRODB_SEGMENTS["intro"],
        "recap": INTROHATER_SEGMENTS["recap"],
    }


def test_automatic_fetch_is_independent_of_auto_skip(fresh_player_module, monkeypatch):
    _wire(monkeypatch)
    player = _player(fresh_player_module, provider="automatic", skip_auto=False, skip_credits=True)

    player.fetch_introdb_segments()

    assert player.skip_intro_segments == {
        "intro": INTRODB_SEGMENTS["intro"],
        "recap": INTROHATER_SEGMENTS["recap"],
        "outro": INTROHATER_SEGMENTS["outro"],
    }


def test_no_valid_imdb_never_calls_introhater(fresh_player_module, monkeypatch):
    _wire(monkeypatch)
    player = _player(fresh_player_module, provider="introhater")
    player.data["ids"] = {"tmdb_id": 178319}

    player.fetch_introdb_segments()

    assert player.skip_intro_segments is None


def test_automatic_without_imdb_still_uses_introdb(fresh_player_module, monkeypatch):
    calls = _wire(monkeypatch)
    player = _player(fresh_player_module, provider="automatic")
    player.data["ids"] = {"tmdb_id": 178319}

    player.fetch_introdb_segments()

    assert len(calls["introdb"]) == 1
    assert calls["introhater"] == []
    assert player.skip_intro_segments == INTRODB_SEGMENTS


# --- failure isolation and AniSkip priority ---------------------------------


def test_automatic_isolates_introdb_failure(fresh_player_module, monkeypatch):
    calls = _wire(monkeypatch, introdb_error=RuntimeError("introdb down"))
    player = _player(fresh_player_module, provider="automatic", skip_credits=True)

    player.fetch_introdb_segments()

    assert len(calls["introdb"]) == 1
    assert len(calls["introhater"]) == 1
    assert player.skip_intro_segments == INTROHATER_SEGMENTS


def test_automatic_isolates_introhater_failure(fresh_player_module, monkeypatch):
    calls = _wire(monkeypatch, introhater_error=RuntimeError("introhater down"))
    player = _player(fresh_player_module, provider="automatic")

    player.fetch_introdb_segments()

    assert len(calls["introdb"]) == 1
    assert len(calls["introhater"]) == 1
    assert player.skip_intro_segments == INTRODB_SEGMENTS


def test_aniskip_keeps_priority_over_both_providers(fresh_player_module, monkeypatch):
    calls = _wire(monkeypatch)
    player = _player(
        fresh_player_module,
        provider="automatic",
        anime=True,
        skip_credits=True,
    )

    player.fetch_introdb_segments()

    assert calls["skip_times"] == [(59193, 58, 145)]
    assert player.skip_intro_segments == {
        "intro": ANISKIP_SEGMENTS["intro"],
        "recap": ANISKIP_SEGMENTS["recap"],
        "outro": INTROHATER_SEGMENTS["outro"],
    }


@pytest.mark.parametrize(
    ("provider", "introdb_error", "introhater_error"),
    [
        ("theintrodb", RuntimeError("introdb down"), None),
        ("introhater", None, RuntimeError("introhater down")),
        ("automatic", RuntimeError("introdb down"), RuntimeError("introhater down")),
    ],
)
def test_aniskip_still_merges_when_provider_fails(
    fresh_player_module,
    monkeypatch,
    provider,
    introdb_error,
    introhater_error,
):
    calls = _wire(
        monkeypatch,
        introdb_error=introdb_error,
        introhater_error=introhater_error,
    )
    player = _player(fresh_player_module, provider=provider, anime=True)

    player.fetch_introdb_segments()

    assert len(calls["skip_times"]) == 1
    assert player.skip_intro_segments == ANISKIP_SEGMENTS
