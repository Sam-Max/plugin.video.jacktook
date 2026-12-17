from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from lib.clients.floppy import (
    FloppyClient,
    build_scrobble_payload,
    normalize_base_url,
    normalize_media_entry,
    normalize_progress_entry,
)


def test_normalize_base_url_strips_api_suffix():
    assert normalize_base_url("http://127.0.0.1:8010/api/v1") == "http://127.0.0.1:8010"
    assert normalize_base_url("https://floppy.local/base/") == "https://floppy.local/base"


@pytest.mark.parametrize(
    "value",
    ("", "ftp://floppy.local", "http://user:secret@floppy.local", "http://floppy.local/?x=1"),
)
def test_normalize_base_url_rejects_invalid(value):
    with pytest.raises(ValueError):
        normalize_base_url(value)


def test_normalize_progress_movie():
    item = normalize_progress_entry(
        {
            "media_type": "movie",
            "media_id": "603",
            "ids": {"tmdb": "603"},
            "title": "The Matrix",
            "image": "https://image.tmdb.org/t/p/w500/matrix.jpg",
            "position_seconds": 816,
            "duration_seconds": 8160,
            "completed": False,
        }
    )

    assert item["mode"] == "movies"
    assert item["tmdb_id"] == "603"
    assert item["percent"] == 10.0
    assert item["season"] is None
    assert item["episode"] is None
    assert item["completed"] is False


def test_normalize_progress_episode_uses_show_id():
    item = normalize_progress_entry(
        {
            "media_type": "episode",
            "source": "tmdb",
            "media_id": "1399",
            "season_number": 1,
            "episode_number": 2,
            "title": "Winter Is Coming",
            "series_title": "Game of Thrones",
            "position_seconds": 300,
            "duration_seconds": 3600,
        }
    )

    assert item["mode"] == "tv"
    assert item["tmdb_id"] == "1399"
    assert item["title"] == "Game of Thrones"
    assert item["episode_title"] == "Winter Is Coming"
    assert item["season"] == 1
    assert item["episode"] == 2
    assert item["percent"] == 8.3


def test_normalize_progress_skips_unknown_types():
    assert normalize_progress_entry({"media_type": "show", "media_id": "1"}) is None
    assert normalize_progress_entry({"media_type": "episode", "media_id": "1"}) is None


def test_normalize_media_movie():
    item = normalize_media_entry(
        {
            "status": 1,
            "item": {
                "media_id": "603",
                "ids": {"tmdb": "603", "imdb": "tt0133093"},
                "media_type": "movie",
                "title": "The Matrix",
                "original_title": "The Matrix",
                "synopsis": "A hacker learns the truth.",
                "card_image": "https://image.tmdb.org/t/p/w500/matrix.jpg",
                "release_datetime": "1999-03-31T00:00:00+02:00",
                "runtime_minutes": 136,
                "genres": ["Action", "Science Fiction"],
            },
        },
        "movie",
    )

    assert item["mode"] == "movies"
    assert item["tmdb_id"] == "603"
    assert item["title"] == "The Matrix"
    assert item["year"] == "1999"
    assert item["release_date"] == "1999-03-31"
    assert item["runtime"] == 136
    assert item["status"] == 1
    assert item["ids"]["imdb"] == "tt0133093"


def test_normalize_media_rejects_wrong_type():
    entry = {"item": {"media_id": "456", "media_type": "tv"}}
    assert normalize_media_entry(entry, "movie") is None


def test_normalize_progress_prefers_ids_tmdb_over_foreign_media_id():
    item = normalize_progress_entry(
        {
            "media_type": "movie",
            "source": "imdb",
            "media_id": "tt0133093",
            "ids": {"tmdb": "603", "imdb": "tt0133093"},
            "title": "The Matrix",
            "position_seconds": 100,
            "duration_seconds": 1000,
        }
    )

    assert item["tmdb_id"] == "603"


def test_normalize_media_prefers_ids_tmdb_over_foreign_media_id():
    item = normalize_media_entry(
        {
            "status": 1,
            "item": {
                "media_type": "movie",
                "source": "imdb",
                "media_id": "tt0133093",
                "ids": {"tmdb": "603", "imdb": "tt0133093"},
                "title": "The Matrix",
            },
        },
        "movie",
    )

    assert item["tmdb_id"] == "603"
    assert item["ids"]["imdb"] == "tt0133093"


def test_normalize_progress_uses_native_tmdb_media_id():
    item = normalize_progress_entry(
        {
            "media_type": "movie",
            "source": "tmdb",
            "media_id": "603",
            "title": "The Matrix",
            "position_seconds": 100,
            "duration_seconds": 1000,
        }
    )

    assert item["tmdb_id"] == "603"


def test_normalize_media_uses_native_tmdb_media_id():
    item = normalize_media_entry(
        {
            "item": {
                "media_type": "tv",
                "source": "tmdb",
                "media_id": "1399",
                "title": "Game of Thrones",
            },
        },
        "tv",
    )

    assert item["tmdb_id"] == "1399"


def test_scrobble_movie_payload():
    payload = build_scrobble_payload(
        "start",
        {
            "mode": "movies",
            "ids": {"tmdb_id": "603"},
            "title": "The Matrix",
            "progress": 10,
            "current_time": 816,
            "total_time": 8160,
        },
    )

    assert payload["action"] == "start"
    assert payload["media_type"] == "movie"
    assert payload["ids"] == {"tmdb": "603"}
    assert payload["position_seconds"] == 816
    assert payload["duration_seconds"] == 8160
    assert payload["progress_percent"] == 10.0
    assert payload["title"] == "The Matrix"
    assert payload["client_event_id"].startswith("jacktook:")


def test_scrobble_episode_payload():
    payload = build_scrobble_payload(
        "pause",
        {
            "mode": "tv",
            "ids": {"tmdb_id": "1399"},
            "tv_data": {"season": 1, "episode": 2},
            "query": "Game of Thrones",
            "progress": 50,
        },
    )

    assert payload["media_type"] == "episode"
    assert payload["season_number"] == 1
    assert payload["episode_number"] == 2
    assert payload["series_title"] == "Game of Thrones"


def test_scrobble_stop_marks_completed():
    completed = build_scrobble_payload(
        "stop", {"mode": "movies", "ids": {"tmdb_id": "603"}, "progress": 85}
    )
    unfinished = build_scrobble_payload(
        "stop", {"mode": "movies", "ids": {"tmdb_id": "603"}, "progress": 50}
    )

    assert completed["completed"] is True
    assert unfinished["completed"] is False


@pytest.mark.parametrize(
    "action,data",
    (
        ("resume", {"mode": "movies", "ids": {"tmdb_id": "603"}}),
        ("start", {"mode": "anime", "ids": {"tmdb_id": "603"}}),
        ("start", {"mode": "movies", "ids": {}}),
        ("start", {"mode": "tv", "ids": {"tmdb_id": "1399"}, "tv_data": {}}),
    ),
)
def test_scrobble_invalid_payloads_return_none(action, data):
    assert build_scrobble_payload(action, data) is None


class _FakeFloppyClient(FloppyClient):
    def __init__(self, responses):
        self.base_url = "http://floppy.local"
        self.token = "token"
        self.responses = list(responses)
        self.paths = []

    def get(self, path, params=None):
        self.paths.append((path, params))
        return self.responses.pop(0)


def test_get_pages_follows_pagination():
    client = _FakeFloppyClient(
        (
            {"results": [1, 2], "pagination": {"next": "more"}},
            {"results": [3], "pagination": {"next": None}},
        )
    )

    assert client.get_pages("media/movie") == [1, 2, 3]
    assert client.paths[1][1]["offset"] == 2


class _FakeHttpResponse:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}

    def json(self):
        return self._payload


def _http_client(monkeypatch, outcomes, base_url="http://floppy.local", token="secret-token"):
    remaining = list(outcomes)
    calls = []

    def fake_get(url, headers=None, params=None, timeout=None):
        calls.append({"url": url, "headers": dict(headers or {}), "params": params})
        outcome = remaining.pop(0) if remaining else 200
        if isinstance(outcome, Exception):
            raise outcome
        if isinstance(outcome, _FakeHttpResponse):
            return outcome
        return _FakeHttpResponse(outcome)

    monkeypatch.setattr("lib.clients.floppy.requests.get", fake_get)
    client = object.__new__(FloppyClient)
    client.base_url = base_url
    client.token = token
    return client, calls


def test_test_connection_succeeds_without_optional_permissions(monkeypatch):
    client, calls = _http_client(monkeypatch, (200, 200, 200))

    assert client.test_connection() == (True, "")
    urls = [call["url"] for call in calls]
    assert urls == [
        "http://floppy.local/api/v1/info/",
        "http://floppy.local/api/v1/media/movie/",
        "http://floppy.local/api/v1/playback/progress/",
    ]
    assert not any("lists" in url or "sync" in url for url in urls)
    assert "Authorization" not in calls[0]["headers"]
    assert calls[1]["headers"]["Authorization"] == "Bearer secret-token"
    assert calls[1]["params"] == {"limit": 1}
    assert calls[2]["params"] == {"limit": 1}


def test_test_connection_reports_unreachable_server(monkeypatch):
    client, calls = _http_client(monkeypatch, (requests.ConnectionError("down"),))

    ok, detail = client.test_connection()

    assert (ok, detail) == (False, "server-unreachable")
    assert len(calls) == 1
    assert calls[0]["url"].endswith("/api/v1/info/")
    assert "Authorization" not in calls[0]["headers"]
    assert "secret-token" not in detail


def test_connection_rejects_html_instead_of_floppy_json(monkeypatch):
    class LoginPage(_FakeHttpResponse):
        def json(self):
            raise ValueError("not JSON")

    client, calls = _http_client(monkeypatch, (LoginPage(200),))
    assert client.test_connection() == (False, "server-error")
    assert len(calls) == 1
    assert "Authorization" not in calls[0]["headers"]


def test_test_connection_reports_public_server_error(monkeypatch):
    client, calls = _http_client(monkeypatch, (500,))

    assert client.test_connection() == (False, "server-error")
    assert len(calls) == 1


def test_test_connection_reports_invalid_token_on_401(monkeypatch):
    client, _calls = _http_client(monkeypatch, (200, 401))

    ok, detail = client.test_connection()

    assert (ok, detail) == (False, "invalid-token")
    assert "secret-token" not in detail


def test_test_connection_reports_ambiguous_token_or_scope_on_first_403(monkeypatch):
    client, _calls = _http_client(monkeypatch, (200, 403))

    assert client.test_connection() == (False, "invalid-token-or-missing-scope")


def test_test_connection_reports_missing_scope_after_token_proven(monkeypatch):
    client, _calls = _http_client(monkeypatch, (200, 200, 403))

    assert client.test_connection() == (False, "missing-scope:progress:read")


def test_test_connection_reports_server_error_on_required_check(monkeypatch):
    client, _calls = _http_client(monkeypatch, (200, 200, 500))

    assert client.test_connection() == (False, "server-error")


def test_test_connection_reports_missing_or_invalid_configuration_without_requests(monkeypatch):
    client, calls = _http_client(monkeypatch, (), token="")
    assert client.test_connection() == (False, "missing-configuration")

    client, calls = _http_client(monkeypatch, (), base_url="ftp://floppy.local")
    assert client.test_connection() == (False, "invalid-base-url")
    assert calls == []


def test_get_behavior_is_unchanged_for_protected_failures(monkeypatch):
    client, _calls = _http_client(
        monkeypatch,
        (_FakeHttpResponse(403), _FakeHttpResponse(200, {"results": [1]}), requests.Timeout()),
    )

    assert client.get("media/movie") is None
    assert client.get("media/movie") == {"results": [1]}
    assert client.get("media/movie") is None


def test_floppy_root_menu_uses_floppy_label():
    from lib.utils.general.items_menus import root_menu_items

    item = next(entry for entry in root_menu_items if entry["action"] == "floppy_menu")

    assert item["name"] == 91097


@pytest.mark.parametrize(
    "detail,expected",
    (
        ("invalid-token", "text-91173"),
        ("invalid-token-or-missing-scope", "text-91174"),
        ("missing-scope:progress:read", "text-91175-progress:read"),
    ),
)
def test_floppy_test_dialog_shows_localized_detail(monkeypatch, detail, expected):
    from lib import navigation

    shown = {}

    class _Dialog:
        def ok(self, heading, message):
            shown.update(heading=heading, message=message)

    class _StubClient:
        def test_connection(self):
            return False, detail

    monkeypatch.setattr("lib.clients.floppy.FloppyClient", lambda: _StubClient())
    monkeypatch.setattr("xbmcgui.Dialog", _Dialog)
    monkeypatch.setattr(
        navigation,
        "translation",
        lambda string_id: f"text-{string_id}-%s" if string_id == 91175 else f"text-{string_id}",
    )

    navigation.floppy_test({})

    assert shown == {"heading": "text-91093", "message": expected}


def _po_entry(catalogue, string_id):
    text = Path(catalogue).read_text(encoding="utf-8")
    marker = f'msgctxt "#{string_id}"\n'
    assert marker in text
    block = text.split(marker, 1)[1].split("\n\n", 1)[0]
    msgid, msgstr = block.splitlines()[:2]
    return (
        msgid.removeprefix('msgid "').removesuffix('"'),
        msgstr.removeprefix('msgstr "').removesuffix('"'),
    )


def test_floppy_connection_strings_exist_in_english_and_spanish():
    root = Path(__file__).resolve().parents[2] / "resources" / "language"
    english = root / "resource.language.en_gb" / "strings.po"
    spanish = root / "resource.language.es_es" / "strings.po"

    for string_id in range(91169, 91176):
        en_msgid, en_msgstr = _po_entry(english, string_id)
        es_msgid, es_msgstr = _po_entry(spanish, string_id)
        assert en_msgid == en_msgstr and en_msgid
        assert es_msgid == en_msgid
        assert es_msgstr and es_msgstr != en_msgid
    assert "%s" in _po_entry(english, 91175)[0]
    assert "%s" in _po_entry(spanish, 91175)[1]

    en_help = _po_entry(english, 91094)[0]
    es_help = _po_entry(spanish, 91094)[1]
    for help_text in (en_help, es_help):
        assert "watchlist:read" in help_text
        assert "progress:read" in help_text


def test_get_list_items_normalizes_nested_episode_item():
    client = _FakeFloppyClient(
        (
            {
                "results": [
                    {
                        "id": 42,
                        "status": 1,
                        "item": {
                            "media_type": "episode",
                            "source": "tmdb",
                            "media_id": "1399",
                            "ids": {"tmdb": "1399"},
                            "season_number": 3,
                            "episode_number": 4,
                            "title": "And Now His Watch Is Ended",
                            "series_title": "Game of Thrones",
                        },
                    }
                ],
                "pagination": {"next": None},
            },
        )
    )

    items = client.get_list_items(7)

    assert len(items) == 1
    assert items[0]["mode"] == "tv"
    assert items[0]["media_type"] == "episode"
    assert items[0]["tmdb_id"] == "1399"
    assert items[0]["season"] == 3
    assert items[0]["episode"] == 4
    assert items[0]["title"] == "Game of Thrones"
    assert items[0]["episode_title"] == "And Now His Watch Is Ended"


def test_get_list_items_preserves_flat_episode_rows():
    client = _FakeFloppyClient(
        (
            {
                "results": [
                    {
                        "media_type": "episode",
                        "source": "tmdb",
                        "media_id": "1399",
                        "ids": {"tmdb": "1399"},
                        "season_number": 1,
                        "episode_number": 2,
                        "title": "Winter Is Coming",
                        "series_title": "Game of Thrones",
                    }
                ],
                "pagination": {"next": None},
            },
        )
    )

    items = client.get_list_items(7)

    assert [(item["tmdb_id"], item["season"], item["episode"]) for item in items] == [
        ("1399", 1, 2)
    ]


def test_get_list_items_prefers_ids_tmdb_over_foreign_media_id():
    client = _FakeFloppyClient(
        (
            {
                "results": [
                    {
                        "id": 1,
                        "item": {
                            "media_type": "tv",
                            "source": "tvdb",
                            "media_id": "121361",
                            "ids": {"tmdb": "1399", "tvdb": "121361"},
                            "title": "Game of Thrones",
                        },
                    }
                ],
                "pagination": {"next": None},
            },
        )
    )

    items = client.get_list_items(7)

    assert [item["tmdb_id"] for item in items] == ["1399"]


def test_get_list_items_uses_native_tmdb_media_id():
    client = _FakeFloppyClient(
        (
            {
                "results": [
                    {
                        "id": 1,
                        "item": {
                            "media_type": "movie",
                            "source": "tmdb",
                            "media_id": "603",
                            "title": "The Matrix",
                        },
                    }
                ],
                "pagination": {"next": None},
            },
        )
    )

    items = client.get_list_items(7)

    assert [item["tmdb_id"] for item in items] == ["603"]


def test_get_list_items_skips_rows_without_tmdb_mapping():
    client = _FakeFloppyClient(
        (
            {
                "results": [
                    {
                        "id": 1,
                        "item": {
                            "media_type": "movie",
                            "source": "imdb",
                            "media_id": "tt0133093",
                            "title": "The Matrix",
                        },
                    },
                    {
                        "id": 2,
                        "item": {
                            "media_type": "episode",
                            "source": "tvdb",
                            "media_id": "555",
                            "season_number": 1,
                            "episode_number": 1,
                            "title": "Pilot",
                            "series_title": "Some Show",
                        },
                    },
                ],
                "pagination": {"next": None},
            },
        )
    )

    assert client.get_list_items(7) == []


def test_get_progress_skips_rows_without_tmdb_mapping():
    client = _FakeFloppyClient(
        (
            {
                "results": [
                    {
                        "media_type": "movie",
                        "source": "imdb",
                        "media_id": "tt0133093",
                        "title": "The Matrix",
                        "position_seconds": 100,
                        "duration_seconds": 1000,
                    },
                    {
                        "media_type": "movie",
                        "source": "tmdb",
                        "media_id": "603",
                        "title": "The Matrix",
                        "position_seconds": 200,
                        "duration_seconds": 1000,
                    },
                ],
                "pagination": {"next": None},
            },
        )
    )

    items = client.get_progress()

    assert [item["tmdb_id"] for item in items] == ["603"]


@pytest.fixture(autouse=True)
def _stub_tmdb_get(monkeypatch):
    """TMDB resolution must never hit the network in tests."""
    monkeypatch.setattr("lib.clients.tmdb.utils.utils.tmdb_get", lambda *args, **kwargs: None)


def _fake_tmdb_get(monkeypatch, results, calls):
    def fake(path, params=None):
        calls.append((path, params))
        return SimpleNamespace(**results)

    monkeypatch.setattr("lib.clients.tmdb.utils.utils.tmdb_get", fake)


def test_normalize_media_preserves_external_ids_without_tmdb():
    item = normalize_media_entry(
        {
            "item": {
                "media_type": "movie",
                "source": "imdb",
                "media_id": "tt0133093",
                "ids": {"tvdb": "999"},
                "title": "The Matrix",
            }
        },
        "movie",
    )

    assert item is not None
    assert item["tmdb_id"] is None
    assert item["ids"]["imdb"] == "tt0133093"
    assert item["ids"]["tvdb"] == "999"


def test_normalize_progress_preserves_external_ids_without_tmdb():
    item = normalize_progress_entry(
        {
            "media_type": "episode",
            "source": "tvdb",
            "media_id": "121361",
            "ids": {"imdb": "tt0944947"},
            "season_number": 1,
            "episode_number": 2,
            "title": "Winter Is Coming",
            "series_title": "Game of Thrones",
            "position_seconds": 300,
            "duration_seconds": 3600,
        }
    )

    assert item is not None
    assert item["tmdb_id"] is None
    assert item["ids"]["tvdb"] == "121361"
    assert item["ids"]["imdb"] == "tt0944947"


def test_complete_ids_includes_only_known_identifiers():
    from lib.clients.floppy import complete_ids

    assert complete_ids({"tmdb_id": "603", "ids": {"imdb": "tt0133093"}}) == {
        "tmdb_id": "603",
        "imdb_id": "tt0133093",
    }
    assert complete_ids({"ids": {"tvdb_id": "121361"}}) == {"tvdb_id": "121361"}


def test_get_media_resolves_tmdb_from_imdb_source(monkeypatch):
    calls = []
    _fake_tmdb_get(monkeypatch, {"movie_results": [{"id": 603}], "tv_results": []}, calls)
    client = _FakeFloppyClient(
        (
            {
                "results": [
                    {
                        "item": {
                            "media_type": "movie",
                            "source": "imdb",
                            "media_id": "tt0133093",
                            "title": "The Matrix",
                        }
                    }
                ],
                "pagination": {"next": None},
            },
        )
    )

    items = client.get_media("movie")

    assert [item["tmdb_id"] for item in items] == ["603"]
    assert items[0]["ids"]["tmdb"] == "603"
    assert calls == [("find_by_imdb_id", "tt0133093")]


def test_completed_progress_needs_no_lookup(monkeypatch):
    calls = []
    _fake_tmdb_get(monkeypatch, {"movie_results": [{"id": 603}]}, calls)
    row = {"media_type": "movie", "ids": {"imdb": "tt0133093"}, "completed": True}
    client = _FakeFloppyClient(({"results": [row], "pagination": {"next": None}},))
    assert client.get_progress() == []
    assert calls == []


def test_get_media_falls_back_to_tvdb_for_tv(monkeypatch):
    calls = []

    def fake(path, params=None):
        calls.append((path, params))
        if path == "find_by_tvdb":
            return SimpleNamespace(tv_results=[{"id": 1399}])
        return SimpleNamespace(tv_results=[])

    monkeypatch.setattr("lib.clients.tmdb.utils.utils.tmdb_get", fake)
    client = _FakeFloppyClient(
        (
            {
                "results": [
                    {
                        "item": {
                            "media_type": "tv",
                            "source": "tvdb",
                            "media_id": "121361",
                            "ids": {"imdb": "tt0944947"},
                            "title": "Game of Thrones",
                        }
                    }
                ],
                "pagination": {"next": None},
            },
        )
    )

    items = client.get_media("tv")

    assert [item["tmdb_id"] for item in items] == ["1399"]
    assert calls == [
        ("find_by_imdb_id", "tt0944947"),
        ("find_by_tvdb", "121361"),
    ]


def test_get_list_items_resolves_episode_parent_show_from_tvdb(monkeypatch):
    calls = []
    _fake_tmdb_get(monkeypatch, {"tv_results": [{"id": 1399}]}, calls)
    client = _FakeFloppyClient(
        (
            {
                "results": [
                    {
                        "id": 3,
                        "item": {
                            "media_type": "episode",
                            "source": "tvdb",
                            "media_id": "121361",
                            "season_number": 2,
                            "episode_number": 5,
                            "title": "The Climb",
                            "series_title": "Game of Thrones",
                        },
                    }
                ],
                "pagination": {"next": None},
            },
        )
    )

    items = client.get_list_items(7)

    assert [(i["tmdb_id"], i["season"], i["episode"]) for i in items] == [("1399", 2, 5)]
    assert calls == [("find_by_tvdb", "121361")]


def test_get_progress_skips_when_tmdb_resolution_fails(monkeypatch):
    calls = []
    _fake_tmdb_get(monkeypatch, {"movie_results": [], "tv_results": []}, calls)
    client = _FakeFloppyClient(
        (
            {
                "results": [
                    {
                        "media_type": "movie",
                        "source": "imdb",
                        "media_id": "tt0000000",
                        "title": "Unknown",
                        "position_seconds": 1,
                        "duration_seconds": 10,
                    }
                ],
                "pagination": {"next": None},
            },
        )
    )

    assert client.get_progress() == []
    assert calls == [("find_by_imdb_id", "tt0000000")]


def test_get_media_uses_existing_tmdb_without_resolving(monkeypatch):
    calls = []
    _fake_tmdb_get(monkeypatch, {"movie_results": [{"id": 1}]}, calls)
    client = _FakeFloppyClient(
        (
            {
                "results": [
                    {
                        "item": {
                            "media_type": "movie",
                            "source": "imdb",
                            "media_id": "tt0133093",
                            "ids": {"tmdb": "603"},
                            "title": "The Matrix",
                        }
                    }
                ],
                "pagination": {"next": None},
            },
        )
    )

    assert [i["tmdb_id"] for i in client.get_media("movie")] == ["603"]
    assert calls == []


def test_movie_resolution_never_tries_tvdb(monkeypatch):
    calls = []
    _fake_tmdb_get(monkeypatch, {"tv_results": [{"id": 1399}]}, calls)
    client = _FakeFloppyClient(
        (
            {
                "results": [
                    {
                        "item": {
                            "media_type": "movie",
                            "source": "tvdb",
                            "media_id": "999",
                            "title": "Not A Show",
                        }
                    }
                ],
                "pagination": {"next": None},
            },
        )
    )

    assert client.get_media("movie") == []
    assert calls == []


def test_get_media_skips_rows_without_tmdb_mapping():
    client = _FakeFloppyClient(
        (
            {
                "results": [
                    {
                        "item": {
                            "media_type": "movie",
                            "source": "tvdb",
                            "media_id": "12345",
                            "title": "Some Show",
                        },
                    },
                    {
                        "item": {
                            "media_type": "movie",
                            "source": "tmdb",
                            "media_id": "603",
                            "title": "The Matrix",
                        },
                    },
                ],
                "pagination": {"next": None},
            },
        )
    )

    items = client.get_media("movie")

    assert [item["tmdb_id"] for item in items] == ["603"]
