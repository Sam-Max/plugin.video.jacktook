import base64
import importlib
import json
import sys
from threading import Event, Thread, current_thread
from types import ModuleType, SimpleNamespace
from unittest.mock import ANY, MagicMock, Mock
from urllib.parse import parse_qs, urlparse

import pytest

from lib.domain.torrent import TorrentStream
from lib.gui.base_window import BaseWindow
from lib.jacktook import listener, provider_base, providers
from lib.jacktook.client import Radar
from lib.utils.debrid import debrid_utils
from lib.utils.kodi import utils
from lib.utils.torrent import torrserver_utils

RADAR = "script.jacktook.radar"
BURST = "script.jacktook.burst"
OTHER = "script.jacktook.other"
LATE = "script.jacktook.late"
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
OTHER_RESULT = {
    "title": "External title",
    "guid": "magnet:?xt=urn:btih:example",
    "indexer": "External tracker",
    "size": "500 MB",
    "seeders": "7",
    "peers": None,
}


@pytest.fixture
def routing(monkeypatch):
    state = Mock()
    state.installed = [BURST, RADAR]
    state.listener = MagicMock()
    state.listener.__enter__.return_value = state.listener
    state.listener.snapshot = {}
    state.dialog = Mock(return_value=state.listener)
    state.builtin = Mock()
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
    monkeypatch.setattr(utils.xbmcaddon, "Addon", Mock())
    monkeypatch.setattr(providers, "ProviderListenerDialog", state.dialog)
    monkeypatch.setattr(providers, "kodilog", state.log)
    monkeypatch.setattr(provider_base, "ADDON_ID", "plugin.video.jacktook")

    def execute_jsonrpc(_):
        if state.installed is None:
            return "{}"
        addons = [
            {"addonid": addon_id, "type": "xbmc.python.script"} for addon_id in state.installed
        ]
        return json.dumps({"result": {"addons": addons}})

    monkeypatch.setattr(provider_base.xbmc, "executeJSONRPC", execute_jsonrpc)
    return state


@pytest.mark.parametrize(
    "mode,media_type,packs,silent,method,radar_args",
    [
        ("search", "", False, False, "search", ("Title",)),
        ("search", "movies", False, True, "search_movie", ("tt123", "Title")),
        ("tv", "", True, False, "search_season", ("tt123", "Title", 2)),
        ("search", "tv", False, True, "search_episode", ("tt123", "Title", 2, 3)),
    ],
)
def test_radar_and_external_receive_same_media_route(
    routing, monkeypatch, mode, media_type, packs, silent, method, radar_args
):
    routing.installed.extend([OTHER, "script.unrelated"])
    routing.listener.snapshot = {OTHER: [OTHER_RESULT]}
    setting = Mock(return_value=packs)
    monkeypatch.setattr("lib.jacktook.client.get_setting", setting)

    radar_method = getattr(routing.api, method)
    events = Mock()
    events.attach_mock(routing.builtin, "send")
    events.attach_mock(radar_method, "radar")

    results = routing.client.search("tt123", "Title", mode, media_type, "2", "3", silent=silent)

    radar_method.assert_called_once_with(*radar_args, silent=silent, deadline=ANY)
    for other_method in set(METHODS) - {method}:
        getattr(routing.api, other_method).assert_not_called()
    if method in ("search_episode", "search_season"):
        setting.assert_called_once_with("include_season_packs")
    routing.dialog.assert_called_once_with([OTHER], method, timeout=30, silent=silent)
    (send,) = routing.builtin.call_args.args
    prefix = f"RunScript({OTHER},plugin.video.jacktook,{method},"
    assert send.startswith(prefix) and send.endswith(")")
    assert json.loads(base64.b64decode(send[len(prefix) : -1])) == {"args": list(radar_args)}
    assert [call[0] for call in events.mock_calls] == ["send", "radar"]
    routing.listener.__exit__.assert_called_once()
    assert sorted(result.title for result in results) == ["External title", "Radar title"]
    external_result = next(result for result in results if result.title == "External title")
    assert external_result == TorrentStream(
        title="External title",
        type="Torrent",
        guid=OTHER_RESULT["guid"],
        indexer="Burst",
        provider="External tracker",
        size=524_288_000,
        seeders=7,
    )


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
            indexer="Burst",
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
    routing.dialog.assert_not_called()
    routing.builtin.assert_not_called()


@pytest.mark.parametrize(
    "client,path,param",
    [
        ("torrest", "/play_url", "url"),
        ("jacktorr", "/play_url", "url"),
        ("elementum", "/play", "uri"),
    ],
)
@pytest.mark.parametrize("uri", [URI, MAGNET], ids=["http-torrent", "magnet"])
def test_radar_result_uses_original_uri_for_playback(
    routing, monkeypatch, client, path, param, uri
):
    routing.api.search.return_value = [{**RADAR_RESULT, "uri": uri}]
    settings = {"torrent_enable": "true", "torrent_client": client.capitalize()}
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
    routing.dialog.assert_not_called()
    routing.builtin.assert_not_called()


def test_legacy_listener_excludes_late_reply_while_radar_is_still_running(routing, monkeypatch):
    routing.installed.extend([OTHER, LATE])
    caller = current_thread()
    radar_started, late_delivered = Event(), Event()
    clock = SimpleNamespace(now=0.0)
    progress = Mock()
    active = []
    polls = []

    class Monitor:
        def __init__(self):
            active.append(self)

        def waitForAbort(self, interval):
            assert radar_started.wait(timeout=2)
            polls.append(interval)
            clock.now = 30.2
            return False

    # Load isolated copies so the real listener inherits a Kodi Monitor stub
    # rather than the suite's generic MagicMock (which replaces the subclass).
    with monkeypatch.context() as kodi:
        kodi.setattr(provider_base.xbmc, "Monitor", Monitor)
        fresh_base, fresh_listener = [
            importlib.util.module_from_spec(module.__spec__) for module in (provider_base, listener)
        ]
        kodi.setitem(sys.modules, provider_base.__name__, fresh_base)
        fresh_base.__spec__.loader.exec_module(fresh_base)
        fresh_listener.__spec__.loader.exec_module(fresh_listener)

    fresh_base.ADDON_ID = provider_base.ADDON_ID
    fresh_base.time = SimpleNamespace(time=lambda: clock.now)
    fresh_listener.DialogProgressBG = Mock(return_value=progress)

    def notify(sender, result):
        active[0].onNotification(sender, "Other.plugin.video.jacktook.search", json.dumps([result]))

    def run_script(command):
        if command.startswith(f"RunScript({OTHER},"):
            clock.now = 29.8
            notify(OTHER, OTHER_RESULT)

    def deliver_late():
        if not late_delivered.is_set():
            clock.now = 30.32
            notify(LATE, {**OTHER_RESULT, "title": "Late title"})
            late_delivered.set()

    def search_radar(*_args, **_kwargs):
        radar_started.set()
        if current_thread() is caller:
            # The old synchronous route cannot poll until Radar returns; its
            # external callback arrives at the same simulated time nevertheless.
            deliver_late()
        assert late_delivered.wait(timeout=2)
        return [RADAR_RESULT]

    class ObservedListener(fresh_listener.ProviderListenerDialog):
        def __exit__(self, *exc):
            outcome = super().__exit__(*exc)
            deliver_late()
            return outcome

    monkeypatch.setattr(providers, "ProviderListenerDialog", ObservedListener)
    routing.builtin.side_effect = run_script
    routing.api.search.side_effect = search_radar

    results = routing.client.search("", "Title", "search", "", None, None)

    assert [result.title for result in results] == ["Radar title", "External title"]
    assert polls == [0.2]
    progress.create.assert_called_once()
    progress.update.assert_called_once_with(50)
    progress.close.assert_called_once()
    routing.api.search.assert_called_once_with("Title", silent=False, deadline=ANY)
    payload = base64.b64encode(json.dumps({"args": ["Title"]}).encode()).decode()
    assert [call.args for call in routing.builtin.call_args_list] == [
        (f"RunScript({addon},plugin.video.jacktook,search,{payload})",) for addon in (OTHER, LATE)
    ]


@pytest.mark.parametrize("external", [False, True])
def test_search_passes_deadline_and_waits_for_radar_cleanup(routing, monkeypatch, external):
    if external:
        routing.installed.append(OTHER)
        routing.listener.snapshot = {OTHER: [OTHER_RESULT]}
    radar_expired, release_cleanup, radar_cleaned, caller_finished = (Event() for _ in range(4))
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(providers, "monotonic", lambda: clock.now)
    report = Mock()
    monkeypatch.setattr(routing.client, "handle_exception", report)
    titles = []

    def radar_search(query, *, silent, deadline):
        assert (query, silent, deadline) == ("Title", True, 130.0)
        assert (current_thread() is caller) == (not external)
        clock.now = deadline
        radar_expired.set()
        assert release_cleanup.wait(2)
        radar_cleaned.set()
        return [RADAR_RESULT] if external else []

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
    assert titles == (["Radar title", "External title"] if external else [])
    report.assert_not_called()
    routing.api.search.assert_called_once_with("Title", silent=True, deadline=130.0)


@pytest.mark.parametrize("radar_available", [True, False])
def test_valid_external_search_without_matches_reports_existing_message(
    routing, monkeypatch, radar_available
):
    routing.installed.append(OTHER)
    routing.listener.snapshot = {OTHER: []}
    if radar_available:
        routing.api.search.return_value = []
    else:
        routing.api.search.side_effect = RuntimeError("Unavailable")
    report = Mock()
    monkeypatch.setattr(routing.client, "handle_exception", report)

    assert routing.client.search("", "Title", "search", "", None, None) == []

    report.assert_called_once_with("Radar error: No results found")
    routing.builtin.assert_called_once()
    routing.api.search.assert_called_once_with("Title", silent=False, deadline=ANY)


@pytest.mark.parametrize("radar_state", ["empty", "error", "missing", "disabled"])
@pytest.mark.parametrize("external", [False, True])
def test_empty_or_unavailable_radar_preserves_external_results(
    routing, monkeypatch, radar_state, external
):
    if radar_state == "empty":
        routing.api.search.return_value = []
    elif radar_state == "error":
        routing.api.search.side_effect = RuntimeError(URI)
    elif radar_state == "missing":
        monkeypatch.setitem(sys.modules, "jacktook_radar", None)
        routing.installed.remove(RADAR)
        # Importing the adapter itself must not require the dependency.
        importlib.reload(providers)
        monkeypatch.setattr(providers, "ProviderListenerDialog", routing.dialog)
        monkeypatch.setattr(providers, "kodilog", routing.log)
    else:
        monkeypatch.setattr(utils.xbmcaddon, "Addon", Mock(side_effect=RuntimeError("Disabled")))
    if external:
        routing.installed.append(OTHER)
        routing.listener.snapshot = {OTHER: [OTHER_RESULT]}

    report = Mock()
    monkeypatch.setattr(routing.client, "handle_exception", report)
    results = routing.client.search("", "Title", "search", "", None, None, silent=True)

    assert [result.title for result in results] == (["External title"] if external else [])
    if radar_state == "empty" and not external:
        report.assert_called_once_with("Radar error: No results found")
    else:
        report.assert_not_called()
    if external:
        routing.dialog.assert_called_once_with([OTHER], "search", timeout=30, silent=True)
        (send,) = routing.builtin.call_args.args
        assert send.startswith(f"RunScript({OTHER},plugin.video.jacktook,search,")
    else:
        routing.dialog.assert_not_called()
        routing.builtin.assert_not_called()
    if radar_state in ("missing", "disabled"):
        routing.api.search.assert_not_called()
    if radar_state == "disabled":
        utils.xbmcaddon.Addon.assert_called_once_with(RADAR)
    if radar_state in ("error", "missing"):
        assert "Radar" in str(routing.log.call_args_list)
        assert "synthetic-header" not in str(routing.log.call_args_list)


@pytest.mark.parametrize(
    "external_state", ["empty", "dispatch-error", "discovery-error", "wait-error"]
)
def test_empty_or_failing_external_route_preserves_radar(routing, external_state):
    routing.installed.append(OTHER)
    if external_state == "dispatch-error":
        routing.builtin.side_effect = RuntimeError("RunScript failed")
    elif external_state == "discovery-error":
        # Kodi's JSON-RPC response does not contain a result.
        routing.installed = None
    elif external_state == "wait-error":
        routing.listener.snapshot = {OTHER: [OTHER_RESULT]}
        routing.listener.__exit__.side_effect = RuntimeError("Wait failed")

    results = routing.client.search("", "Title", "search", "", None, None)

    assert sorted(result.title for result in results) == (
        ["External title", "Radar title"] if external_state == "wait-error" else ["Radar title"]
    )
    routing.api.search.assert_called_once_with("Title", silent=False, deadline=ANY)
    if external_state != "empty":
        assert routing.log.called


def test_saved_burst_source_routes_imdb_and_silent_through_search(routing, monkeypatch):
    from lib import search

    executor = Mock()
    executor.submit.side_effect = lambda function, *args, **kwargs: function(*args, **kwargs)
    monkeypatch.setattr(search, "get_setting", lambda key: key == "jacktookburst_enabled")
    monkeypatch.setattr(search.cache, "get", lambda _: '["Burst"]')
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
    assert [result.indexer for result in tasks[0]] == ["Burst"]
    routing.builtin.assert_not_called()
    routing.dialog.assert_not_called()
