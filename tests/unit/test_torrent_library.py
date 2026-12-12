import json
import sqlite3
from unittest.mock import MagicMock, call

import pytest

from lib import router
from lib.api.torrserver.client import TorrServer
from lib.db import cached
from lib.utils.torrent import torrserver_utils


def _response(value, status=200):
    return MagicMock(status_code=status, **{"json.return_value": value})


def _client():
    session = MagicMock()
    return TorrServer("localhost", "5665", "", "", session=session), session


@pytest.mark.parametrize(("action", "value", "field"), [
    ("set_poster", " https://example.test/cover.png ", "poster"),
    ("set_category", " custom ", "category"),
])
def test_metadata_edit_keeps_other_fields_and_refreshes(monkeypatch, action, value, field):
    api, session = _client()
    remote = {"title": "Remote title", "poster": "remote poster", "category": "remote category"}
    if field == "category":
        remote.update(title="", poster="", data="saved metadata")
    session.request.side_effect = [_response([remote] if field == "category" else remote), _response({})]
    info_hash = "a" * 40
    dialog, refresh, notification = MagicMock(), MagicMock(), MagicMock()
    dialog.input.side_effect = ["   ", value]
    monkeypatch.setattr(torrserver_utils, "get_torrserver_api", lambda: api)
    monkeypatch.setattr(torrserver_utils, "Dialog", lambda: dialog)
    monkeypatch.setattr(torrserver_utils, "refresh", refresh)
    monkeypatch.setattr(torrserver_utils, "notification", notification)
    metadata = {"title": "Local title", "plot": "Local plot", "poster": "old local poster"}
    save = MagicMock()
    monkeypatch.setattr(torrserver_utils, "get_display_metadata", lambda *_: metadata)
    monkeypatch.setattr(torrserver_utils, "save_display_metadata", save)
    params = {"info_hash": info_hash, "action_str": action}

    router._route_torrserver("torrent_action", params)
    session.request.assert_not_called()
    refresh.assert_not_called()
    notification.assert_not_called()
    save.assert_not_called()
    router._route_torrserver("torrent_action", params)
    assert session.request.call_count == 2
    assert session.request.call_args.args == ("post", "http://localhost:5665/torrents")
    get_payload, set_payload = (
        json.loads(call_.kwargs["data"]) for call_ in session.request.call_args_list
    )
    assert get_payload == {"action": "get", "hash": info_hash}
    # TorrServer's set overwrites every field it receives, so the other fields
    # must be sent with their current values.
    assert set_payload == {
        **remote, "action": "set", "hash": info_hash, field: value.strip(),
    }
    refresh.assert_called_once_with()
    notification.assert_not_called()
    if field == "poster":
        save.assert_called_once_with(
            api._base_url, info_hash, **{**metadata, "poster": value.strip()},
        )
    else:
        save.assert_not_called()


_CURRENT = {"title": "Title", "poster": "", "category": ""}


@pytest.mark.parametrize("response", [
    _response(_CURRENT, 500),
    MagicMock(status_code=200, **{"json.side_effect": ValueError("bad JSON")}),
    _response(None),
    _response([]),
    _response([_CURRENT, _CURRENT]),
    _response({"title": "Title", "poster": ""}),
    _response(dict(_CURRENT, title=None)),
    _response(dict(_CURRENT, poster=False)),
    _response(dict(_CURRENT, category=1)),
    _response(dict(_CURRENT, data={})),
    _response(dict(_CURRENT, hash="b" * 40)),
    _response(dict(_CURRENT, error="not found")),
])
def test_failed_metadata_read_never_writes(monkeypatch, response):
    api, session = _client()
    session.request.return_value = response
    dialog, refresh, notification, save = MagicMock(), MagicMock(), MagicMock(), MagicMock()
    dialog.input.return_value = "new poster"
    monkeypatch.setattr(torrserver_utils, "get_torrserver_api", lambda: api)
    monkeypatch.setattr(torrserver_utils, "Dialog", lambda: dialog)
    monkeypatch.setattr(torrserver_utils, "refresh", refresh)
    monkeypatch.setattr(torrserver_utils, "notification", notification)
    monkeypatch.setattr("lib.api.torrserver.client.notification", notification)
    monkeypatch.setattr(torrserver_utils, "get_display_metadata", lambda *_: {"title": "local"})
    monkeypatch.setattr(torrserver_utils, "save_display_metadata", save)
    info_hash = "a" * 40
    router._route_torrserver("torrent_action", {"info_hash": info_hash, "action_str": "set_poster"})

    session.request.assert_called_once()
    assert json.loads(session.request.call_args.kwargs["data"]) == {"action": "get", "hash": info_hash}
    save.assert_not_called()
    refresh.assert_not_called()
    notification.assert_called_once_with(torrserver_utils.translation(91124))


def test_search_history_round_trip_and_provider_endpoints(monkeypatch):
    from lib.torrent_library import search

    api, session = _client()
    session.request.return_value = _response([
        {"Title": "Result", "Magnet": "magnet:?xt=urn:btih:abc", "Size": "1 GB"},
        {"Title": "Missing link"},
    ])
    notices, execute, ended = MagicMock(), MagicMock(), MagicMock()
    keyboard = MagicMock(side_effect=["   ", " first ", "second", "first"])
    entries = []
    monkeypatch.setattr(sqlite3, "connect", sqlite3.dbapi2.connect)
    db = cached.SQLiteCache(":memory:")
    monkeypatch.setattr(cached, "SQLiteCache", lambda: db)
    monkeypatch.setattr(search, "cache", cached.HybridCache())
    monkeypatch.setattr(search, "get_torrserver_api", lambda: api)
    monkeypatch.setattr(search, "translation", lambda value: str(value))
    monkeypatch.setattr(search, "show_keyboard", keyboard)
    monkeypatch.setattr(search, "execute_builtin", execute)
    monkeypatch.setattr(search, "refresh", lambda: execute("Container.Refresh"))
    monkeypatch.setattr(search, "end_of_directory", ended)
    monkeypatch.setattr(search, "notification", notices)
    monkeypatch.setattr(search, "build_list_item", lambda label, _: MagicMock(label=label))
    monkeypatch.setattr(search, "build_url", lambda action, **p: (action, p))
    monkeypatch.setattr(
        search, "addDirectoryItem",
        lambda _h, url, item, isFolder=False: entries.append((item.label, url, isFolder)),
    )

    def route(action, **params):
        assert action in router._TORRSERVER_ACTIONS
        router._route_torrserver(action, params)

    def history(source, terms):
        entries.clear()
        route("torrserver_search", source=source)
        assert entries == [
            ("91116", ("torrserver_new_search", {"source": source}), False),
            *((term, ("torrserver_search", {"source": source, "query": term}), True)
              for term in terms),
            ("91117", ("torrserver_clear_search_history", {}), False),
        ]

    try:
        route("torrserver_new_search", source="rutor")
        history("rutor", [])
        execute.assert_not_called()
        session.request.assert_not_called()
        for source in ("rutor", "torznab", "rutor"):
            route("torrserver_new_search", source=source)
        assert "first" in execute.call_args.args[0]
        history("torznab", ["first", "second"])
        for source, endpoint, query in (
            ("rutor", "/search/", {"query": "first"}),
            ("torznab", "/torznab/search/", {"query": "first", "index": -1}),
        ):
            entries.clear()
            route("torrserver_search", source=source, query="first")
            assert session.request.call_args.args == ("get", f"http://localhost:5665{endpoint}")
            assert session.request.call_args.kwargs["params"] == query
            assert entries == [
                ("Result (1 GB)", ("play_magnet", {"magnet": "magnet:?xt=urn:btih:abc"}), False),
            ]
        history("rutor", ["first", "second"])
        session.request.reset_mock()
        route("torrserver_clear_search_history")
        execute.assert_called_with("Container.Refresh")
        history("rutor", [])
        session.request.assert_not_called()
        notices.assert_not_called()
        assert all(args == call(cache=False) for args in ended.call_args_list)
    finally:
        db.close()


@pytest.fixture
def daemon(monkeypatch):
    from lib.torrent_library import daemon_settings

    addon = MagicMock()
    addon.getSettingInt.side_effect = lambda name: {"torrserver_daemon_CacheSize": 25}.get(name, 0)
    addon.getSettingBool.side_effect = lambda name: name == "torrserver_daemon_EnableDLNA"
    addon.getSettingString.return_value = "special://profile/torrents"
    monkeypatch.setattr(daemon_settings, "ADDON", addon)
    monkeypatch.setattr(daemon_settings, "translatePath", lambda path: path.replace(
        "special://profile", "/kodi/profile"
    ))
    return daemon_settings, addon


def test_settings_mapping_converts_kodi_types_and_units(daemon):
    settings, _ = daemon
    payload = settings.get_daemon_settings()
    assert payload["CacheSize"] == 25 * 1024 * 1024
    assert payload["TorrentsSavePath"] == "/kodi/profile/torrents"
    assert payload["EnableDLNA"] is True
    assert payload["DisableDHT"] is False
    assert payload["RetrackersMode"] == 0
    assert len(payload) == 25


def test_apply_posts_merged_settings_even_when_auto_sync_disabled(daemon, monkeypatch):
    settings, _ = daemon
    api, session = _client()
    indexers = [{"URL": "https://example.test"}]
    session.request.side_effect = [_response({"Torznab": indexers}), _response(None)]
    monkeypatch.setattr(settings, "get_torrserver_api", lambda: api)
    monkeypatch.setattr(settings, "translation", lambda value: str(value))
    notify = MagicMock()
    monkeypatch.setattr(settings, "notification", notify)

    assert "torrserver_apply_settings" in router._TORRSERVER_ACTIONS
    router._route_torrserver("torrserver_apply_settings", {})
    assert [request.args for request in session.request.call_args_list] == [
        ("post", "http://localhost:5665/settings"),
        ("post", "http://localhost:5665/settings"),
    ]
    assert [json.loads(request.kwargs["data"]) for request in session.request.call_args_list] == [
        {"action": "get"},
        {"action": "set", "sets": {"Torznab": indexers, **settings.get_daemon_settings()}},
    ]
    notify.assert_called_once_with("91122")


def test_sync_only_posts_when_enabled_and_settings_change(daemon, monkeypatch):
    settings, addon = daemon
    api, session = _client()
    session.request.return_value = _response({})
    get_api = MagicMock(return_value=api)
    monkeypatch.setattr(settings, "get_torrserver_api", get_api)
    sync = settings.DaemonSettingsSync()

    sync()
    get_api.assert_not_called()
    session.request.assert_not_called()
    addon.getSettingBool.side_effect = lambda name: name == "torrserver_daemon_auto_sync"
    sync()
    sync()
    assert session.request.call_count == 2
    addon.getSettingInt.side_effect = None
    addon.getSettingInt.return_value = 10
    sync()
    assert session.request.call_count == 4
    assert json.loads(session.request.call_args.kwargs["data"])["sets"]["CacheSize"] == 10 << 20
