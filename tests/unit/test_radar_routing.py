import importlib
import sys
from threading import Event, Thread, current_thread
from types import ModuleType, SimpleNamespace
from unittest.mock import ANY, Mock
from urllib.parse import parse_qs, urlparse

import pytest

from lib.domain.torrent import TorrentStream
from lib.gui.base_window import BaseWindow
from lib.jacktook import providers
from lib.jacktook.client import Radar
from lib.utils.debrid import debrid_utils
from lib.utils.general.utils import Players
from lib.utils.kodi import utils
from lib.utils.torrent import torrserver_utils

RADAR = "script.jacktook.radar"
METHODS = ("search", "search_movie", "search_season", "search_episode")
URI = "https://example.invalid/file.torrent|Authorization=synthetic-header"
MAGNET = "magnet:?xt=urn:btih:" + "f" * 40
RADAR_RESULT = {
    "name": "Radar title",
    "uri": URI,
    "info_hash": "f" * 40,
    "size": 1_234_567_891,
    "size_label": "1.15 GiB",
    "seeds": 12,
    "peers": 3,
    "provider": "Radar tracker",
    "language": "",
    "resolution": "1080p",
}


@pytest.fixture
def routing(monkeypatch):
    state = Mock()
    state.builtin = Mock()
    state.jsonrpc = Mock(return_value="{}")
    state.log = Mock()
    state.client = Radar(notification=Mock())
    state.api = ModuleType("jacktook_radar.api")
    for method in METHODS:
        setattr(state.api, method, Mock(return_value=[RADAR_RESULT]))
    package = ModuleType("jacktook_radar")
    package.api = state.api
    monkeypatch.setitem(sys.modules, "jacktook_radar", package)
    monkeypatch.setattr(utils.xbmc, "getCondVisibility", lambda _: True)
    monkeypatch.setattr(utils.xbmc, "executebuiltin", state.builtin)
    monkeypatch.setattr(utils.xbmc, "executeJSONRPC", state.jsonrpc)
    monkeypatch.setattr(utils.xbmcaddon, "Addon", Mock())
    monkeypatch.setattr(providers, "kodilog", state.log)
    return state


def assert_only_radar_was_contacted(routing):
    # No other script.jacktook.* add-on is discovered or started.
    routing.jsonrpc.assert_not_called()
    routing.builtin.assert_not_called()


@pytest.mark.parametrize(
    "mode,media_type,packs,silent,method,radar_args",
    [
        ("search", "", False, False, "search", ("Title",)),
        ("search", "movies", False, True, "search_movie", ("tt123", "Title")),
        ("tv", "", True, False, "search_season", ("tt123", "Title", 2)),
        ("search", "tv", False, True, "search_episode", ("tt123", "Title", 2, 3)),
    ],
)
def test_searches_only_radar_with_the_media_route(
    routing, monkeypatch, mode, media_type, packs, silent, method, radar_args
):
    setting = Mock(return_value=packs)
    monkeypatch.setattr("lib.jacktook.client.get_setting", setting)
    caller = current_thread()
    threads = []
    radar_method = getattr(routing.api, method)
    radar_method.side_effect = lambda *a, **k: threads.append(current_thread()) or [RADAR_RESULT]

    results = routing.client.search("tt123", "Title", mode, media_type, "2", "3", silent=silent)

    radar_method.assert_called_once_with(*radar_args, silent=silent, deadline=ANY)
    for other_method in set(METHODS) - {method}:
        getattr(routing.api, other_method).assert_not_called()
    if method in ("search_episode", "search_season"):
        setting.assert_called_once_with("include_season_packs")
    assert threads == [caller]
    assert [result.title for result in results] == ["Radar title"]
    assert_only_radar_was_contacted(routing)


@pytest.mark.parametrize("info_hash", ["f" * 40, None])
def test_radar_only_preserves_http_stream_bytes_and_uri_without_hash_fallback(routing, info_hash):
    row = {**RADAR_RESULT, "language": "English"}
    if info_hash is None:
        del row["info_hash"]
    routing.api.search.return_value = [row]

    results = routing.client.search("", "Title", "search", "", None, None)

    assert results == [
        TorrentStream(
            title="Radar title",
            type="Torrent",
            indexer="Radar",
            guid=URI,
            infoHash="",
            size=1_234_567_891,
            seeders=12,
            peers=3,
            provider="Radar tracker",
            fullLanguages="English",
            quality="1080p",
        )
    ]
    assert_only_radar_was_contacted(routing)


@pytest.mark.parametrize(
    "client,path,param",
    [
        ("torrest", "/play_url", "url"),
        ("torrserver", "/play_url", "url"),
        ("elementum", "/play", "uri"),
    ],
)
@pytest.mark.parametrize("uri", [URI, MAGNET], ids=["http-torrent", "magnet"])
def test_radar_result_uses_original_uri_for_playback(
    routing, monkeypatch, client, path, param, uri
):
    routing.api.search.return_value = [{**RADAR_RESULT, "uri": uri}]
    setting_value = Players.TORRSERVER if client == "torrserver" else client.capitalize()
    settings = {"torrent_enable": "true", "torrent_client": setting_value}
    monkeypatch.setattr(utils, "ADDON_ID", "plugin.video.jacktook")
    monkeypatch.setattr(utils.ADDON, "getSetting", lambda name: settings.get(name, ""))
    monkeypatch.setattr(utils, "Window", Mock(return_value=Mock(getProperty=Mock(return_value=""))))
    get = Mock(
        return_value=SimpleNamespace(
            status_code=200,
            url=URI.split("|")[0],
            content=b"d4:infod4:name4:testee",
        )
    )
    monkeypatch.setattr(debrid_utils.requests, "get", get)
    monkeypatch.setattr(torrserver_utils.cache, "set", Mock())

    (source,) = routing.client.search("", "Title", "search", "", None, None)
    window = BaseWindow("unused.xml", "")
    resolved = window._ensure_playback_info(source)

    playback = urlparse(resolved["url"])
    if client == "torrserver":
        assert (playback.scheme, playback.netloc, playback.path) == (
            "plugin", "plugin.video.jacktook", "/",
        )
        expected_action = "play_magnet" if uri == MAGNET else "torrserver_play_url"
        assert parse_qs(playback.query)["action"] == [expected_action]
    else:
        assert (playback.scheme, playback.netloc, playback.path) == (
            "plugin",
            f"plugin.video.{client}",
            "/play_magnet" if uri == MAGNET and client != "elementum" else path,
        )
    key = "magnet" if uri == MAGNET and client != "elementum" else param
    assert parse_qs(playback.query)[key] == [uri]
    assert source.size == 1_234_567_891
    assert source.infoHash == ("f" * 40 if uri == MAGNET else "")
    if uri == URI:
        get.assert_called_once()
        assert get.call_args.args == ("https://example.invalid/file.torrent",)
        assert get.call_args.kwargs["headers"]["Authorization"] == "synthetic-header"
    else:
        get.assert_not_called()


@pytest.mark.parametrize("partial", [False, True])
def test_search_passes_deadline_and_waits_for_radar_cleanup(routing, monkeypatch, partial):
    radar_expired, release_cleanup, radar_cleaned, caller_finished = (Event() for _ in range(4))
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(providers, "monotonic", lambda: clock.now)
    report = Mock()
    monkeypatch.setattr(routing.client, "handle_exception", report)
    titles = []

    def radar_search(query, *, silent, deadline):
        assert (query, silent, deadline) == ("Title", True, 130.0)
        clock.now = deadline
        radar_expired.set()
        assert release_cleanup.wait(2)
        radar_cleaned.set()
        # Results collected before the deadline are kept; an expired empty reply is no answer.
        return [RADAR_RESULT] if partial else []

    def search():
        try:
            results = routing.client.search("", "Title", "search", "", None, None, silent=True)
            titles.extend(result.title for result in results)
        finally:
            caller_finished.set()

    routing.api.search.side_effect = radar_search
    caller = Thread(target=search)
    caller.start()
    try:
        assert radar_expired.wait(1), "Radar never received the search deadline"
        assert not caller_finished.wait(0.05), "caller returned before Radar closed its progress"
    finally:
        release_cleanup.set()
        caller.join(2)
    assert caller_finished.is_set() and radar_cleaned.is_set()
    assert titles == (["Radar title"] if partial else [])
    report.assert_not_called()
    routing.api.search.assert_called_once_with("Title", silent=True, deadline=130.0)


@pytest.mark.parametrize("radar_state", ["empty", "error", "missing", "disabled"])
def test_no_results_notice_only_when_radar_answered_empty(routing, monkeypatch, radar_state):
    if radar_state == "empty":
        routing.api.search.return_value = []
    elif radar_state == "error":
        routing.api.search.side_effect = RuntimeError(URI)
    elif radar_state == "missing":
        monkeypatch.setitem(sys.modules, "jacktook_radar", None)
        # Importing the adapter itself must not require the dependency.
        importlib.reload(providers)
        monkeypatch.setattr(providers, "kodilog", routing.log)
    else:
        monkeypatch.setattr(utils.xbmcaddon, "Addon", Mock(side_effect=RuntimeError("Disabled")))

    report = Mock()
    monkeypatch.setattr(routing.client, "handle_exception", report)
    results = routing.client.search("", "Title", "search", "", None, None, silent=True)

    assert results == []
    if radar_state == "empty":
        report.assert_called_once_with("Radar error: No results found")
    else:
        report.assert_not_called()
    if radar_state in ("missing", "disabled"):
        routing.api.search.assert_not_called()
    if radar_state == "disabled":
        utils.xbmcaddon.Addon.assert_called_once_with(RADAR)
    if radar_state in ("error", "missing"):
        assert "Radar" in str(routing.log.call_args_list)
        assert "synthetic-header" not in str(routing.log.call_args_list)
    assert_only_radar_was_contacted(routing)


def test_saved_radar_source_routes_imdb_and_silent_through_search(routing, monkeypatch):
    from lib import search

    executor = Mock()
    executor.submit.side_effect = lambda function, *args, **kwargs: function(*args, **kwargs)
    monkeypatch.setattr(search, "get_setting", lambda key: key == "radar_enabled")
    monkeypatch.setattr(search.cache, "get", lambda _: '["Radar"]')
    tasks = []
    search._submit_search_tasks(
        executor,
        tasks,
        None,
        "Title",
        "movies",
        "movies",
        None,
        None,
        {"tmdb_id": 456, "imdb_id": "tt123"},
        "",
        456,
        "tt123",
        False,
    )

    routing.api.search_movie.assert_called_once_with("tt123", "Title", silent=True, deadline=ANY)
    assert len(tasks) == 1
    assert [result.indexer for result in tasks[0]] == ["Radar"]
    assert_only_radar_was_contacted(routing)


def test_legacy_provider_protocol_is_gone():
    from lib.jacktook import utils as jacktook_utils

    for module in ("lib.jacktook.provider_base", "lib.jacktook.listener"):
        with pytest.raises(ImportError):
            importlib.import_module(module)
    for name in ("get_installed_addons", "notify_all", "run_script", "RADAR_ADDON_IDS",
                 "LEGACY_BURST_ADDON_ID", "JACKTOOK_BURST_ADOON_ID"):
        assert not hasattr(jacktook_utils, name), name
