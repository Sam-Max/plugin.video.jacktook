import json
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlparse

import pytest

from lib.utils.views import (
    floppy_continue_watching,
    floppy_library,
    floppy_lists,
    floppy_watchlist,
)


class _FakeListItem:
    def __init__(self, label=None):
        self.label = label
        self.properties = {}
        self.video_tag = MagicMock()

    def setProperty(self, key, value):
        self.properties[key] = value

    def getVideoInfoTag(self):
        return self.video_tag


class _FakeClient:
    def __init__(self, items):
        self.items = items

    def get_media(self, media_type, status=None, page=None):
        if isinstance(self.items, dict):
            return self.items.get(media_type, [])
        return self.items

    def get_progress(self, page=None):
        return self.items

    def get_list_items(self, list_id, page=None):
        return self.items

    def get_lists(self, page=None):
        return []


@pytest.fixture
def captured(monkeypatch):
    def _capture(view, client):
        items = []
        info_calls = []
        monkeypatch.setattr(view, "FloppyClient", lambda: client)
        monkeypatch.setattr(view, "add_directory_items_batch", items.extend)
        monkeypatch.setattr(
            view, "make_list_item", lambda label=None, **kwargs: _FakeListItem(label)
        )
        monkeypatch.setattr(
            view,
            "set_media_infoTag",
            lambda *args, **kwargs: info_calls.append(kwargs.get("data")),
        )
        for name in (
            "set_pluging_category",
            "setContent",
            "end_of_directory",
            "apply_section_view",
            "notification",
        ):
            monkeypatch.setattr(view, name, lambda *args, **kwargs: None)
        monkeypatch.setattr(view, "translation", lambda value: str(value))
        monkeypatch.setattr(view, "get_addon_handle", lambda: 1)
        return items, info_calls

    return _capture


def _movie():
    return {
        "mode": "movies",
        "media_type": "movie",
        "tmdb_id": "603",
        "title": "The Matrix",
        "year": "1999",
        "ids": {"tmdb": "603", "imdb": "tt0133093"},
    }


def _show():
    return {
        "mode": "tv",
        "media_type": "tv",
        "tmdb_id": "1399",
        "title": "Game of Thrones",
        "year": "2011",
        "ids": {"tmdb": "1399", "imdb": "tt0944947", "tvdb": "121361"},
    }


def _episode():
    return {
        "mode": "tv",
        "media_type": "episode",
        "tmdb_id": "1399",
        "title": "Game of Thrones",
        "season": 1,
        "episode": 2,
        "percent": 10.0,
        "image": "",
        "ids": {"tmdb": "1399", "imdb": "tt0944947", "tvdb": "121361"},
    }


def _query(url):
    return parse_qs(urlparse(url).query)


def _url_ids(url):
    return json.loads(_query(url)["ids"][0])


def test_library_movie_url_sends_complete_ids(captured):
    items, _ = captured(floppy_library, _FakeClient([_movie()]))

    floppy_library.show_floppy_library({"mode": "movies"})

    assert _url_ids(items[0][0]) == {"tmdb_id": "603", "imdb_id": "tt0133093"}


def test_library_tv_url_sends_complete_ids(captured):
    items, _ = captured(floppy_library, _FakeClient([_show()]))

    floppy_library.show_floppy_library({"mode": "tv"})

    assert "action=show_seasons_details" in items[0][0]
    assert _url_ids(items[0][0]) == {
        "tmdb_id": "1399",
        "imdb_id": "tt0944947",
        "tvdb_id": "121361",
    }


def test_continue_watching_url_sends_complete_ids(captured):
    items, info_calls = captured(floppy_continue_watching, _FakeClient([_episode()]))

    floppy_continue_watching.show_floppy_continue_watching()

    assert _url_ids(items[0][0]) == {
        "tmdb_id": "1399",
        "imdb_id": "tt0944947",
        "tvdb_id": "121361",
    }
    tv_data = json.loads(_query(items[0][0])["tv_data"][0])
    assert (tv_data["season"], tv_data["episode"]) == (1, 2)
    assert _query(items[0][0])["resume_percent"] == ["10.0"]
    assert info_calls[0]["imdb_id"] == "tt0944947"
    assert info_calls[0]["tvdb_id"] == "121361"


def test_list_items_urls_send_complete_ids(captured):
    items, _ = captured(floppy_lists, _FakeClient([_show(), _episode()]))

    floppy_lists.show_floppy_list_items({"list_id": "7"})

    assert _url_ids(items[0][0])["tvdb_id"] == "121361"
    assert _url_ids(items[1][0]) == {
        "tmdb_id": "1399",
        "imdb_id": "tt0944947",
        "tvdb_id": "121361",
    }


@pytest.mark.parametrize("view", [floppy_lists, floppy_continue_watching])
def test_playable_episode_has_kodi_episode_metadata(captured, view, monkeypatch):
    from lib.utils.general.utils import set_media_infoTag

    items, _ = captured(view, _FakeClient([_episode()]))
    monkeypatch.setattr(view, "set_media_infoTag", set_media_infoTag)
    monkeypatch.setattr(_FakeListItem, "setArt", MagicMock(), raising=False)
    if view is floppy_lists:
        view.show_floppy_list_items({"list_id": "7"})
    else:
        view.show_floppy_continue_watching()

    ((url, item, folder),) = items
    assert not folder and item.properties["IsPlayable"] == "true"
    assert _query(url)["action"] == ["floppy_resume"]
    tag = item.getVideoInfoTag()
    tag.setMediaType.assert_called_with("episode")
    tag.setSeason.assert_called_with(1)
    tag.setEpisode.assert_called_with(2)
    tag.setTvShowTitle.assert_called_with("Game of Thrones")


def test_watchlist_urls_send_complete_ids(captured):
    items, _ = captured(
        floppy_watchlist,
        _FakeClient({"movie": [_movie()], "tv": [_show()]}),
    )

    floppy_watchlist.show_floppy_watchlist()

    assert _url_ids(items[0][0]) == {"tmdb_id": "603", "imdb_id": "tt0133093"}
    assert _url_ids(items[1][0])["tvdb_id"] == "121361"


@pytest.mark.parametrize(
    ("view", "action", "params", "path"),
    [
        (floppy_library, "floppy_library", {"mode": "tv", "status": "0"}, "media/tv"),
        (floppy_lists, "floppy_lists", {}, "lists"),
        (floppy_lists, "floppy_list_items", {"list_id": "7"}, "lists/7/items"),
        (floppy_continue_watching, "floppy_continue_watching", {}, "playback/progress"),
    ],
)
def test_floppy_pages_only_on_navigation(monkeypatch, captured, view, action, params, path):
    from lib import navigation
    from lib.clients.floppy import FloppyClient

    calls = []
    client = FloppyClient()
    items, _ = captured(view, client)
    notices = []
    monkeypatch.setattr(view, "notification", lambda *a, **kw: notices.append(a))

    def get(endpoint, query):
        calls.append((endpoint, query))
        if query["offset"] == 1000:
            return {"results": [{}, {}], "pagination": {"next": "more"}}
        return {"results": [], "pagination": {"next": None}}

    monkeypatch.setattr(client, "get", get)
    handler = getattr(navigation, action)
    handler(dict(params, offset="1000"))
    expected = {"limit": 50, "offset": 1000}
    if action == "floppy_library":
        expected["status"] = 0
    assert calls == [(path, expected)]
    assert len(items) == 1 and items[0][2] and not notices
    url_params = {k: v[0] for k, v in _query(items[0][0]).items()}
    assert url_params == dict(params, action=action, offset="1002")
    items.clear()
    handler(url_params)
    assert calls[1:] == [(path, dict(expected, offset=1002))]
    assert not items


def test_watchlist_stops_requesting_exhausted_source(monkeypatch, captured):
    from lib.clients.floppy import FloppyClient

    client = FloppyClient()
    items, _ = captured(floppy_watchlist, client)
    calls = []

    def get(path, params):
        calls.append((path, params))
        if path == "media/tv" and params["offset"] == 0:
            return {"results": [_show()], "pagination": {"next": "more"}}
        return {"results": [_movie()] if path == "media/movie" else []}

    monkeypatch.setattr(client, "get", get)
    floppy_watchlist.show_floppy_watchlist()
    first = {"limit": 50, "offset": 0, "status": 0}
    assert calls == [("media/movie", first), ("media/tv", first)]
    assert len(items) == 3 and items[-1][2]
    params = {k: v[0] for k, v in _query(items[-1][0]).items()}
    assert params == {"action": "floppy_watchlist", "tv_offset": "1"}
    items.clear()
    floppy_watchlist.show_floppy_watchlist(params)
    assert calls[2:] == [("media/tv", dict(first, offset=1))]
    assert not items
