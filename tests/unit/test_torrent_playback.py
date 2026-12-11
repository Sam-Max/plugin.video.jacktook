import gzip
import sys
from io import BytesIO
from threading import Event
from unittest.mock import MagicMock, Mock, PropertyMock, call
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
import requests
import xbmc
import xbmcgui
import xbmcplugin

from lib import router
from lib.api.torrserver.client import TorrServer
from lib.torrent_playback import buffering, player
from lib.utils.kodi import utils as kodi
from lib.utils.player import utils as player_utils
from lib.utils.torrent import display_metadata, torrserver_init


@pytest.fixture(autouse=True)
def addon_id(monkeypatch):
    monkeypatch.setattr(kodi, "ADDON_ID", "plugin.video.jacktook")


def test_play_media_builders_target_jacktook():
    for command, expected in (
        (kodi.play_info_hash("a&b"), {"action": ["play_info_hash"], "info_hash": ["a&b"]}),
        (
            kodi.buffer_and_play("a&b", 1, "A + B/film.mkv"),
            {
                "action": ["buffer_and_play"], "info_hash": ["a&b"],
                "file_id": ["1"], "path": ["A + B/film.mkv"],
            },
        ),
    ):
        url = urlsplit(command.removeprefix("PlayMedia(").removesuffix(")"))
        assert url.netloc == "plugin.video.jacktook"
        assert parse_qs(url.query) == expected


def test_existing_jacktorr_selection_routes_to_jacktook(monkeypatch):
    monkeypatch.setattr(player_utils, "get_setting", lambda key: player_utils.Players.TORRSERVER)
    dialog = Mock()
    monkeypatch.setattr(player_utils, "Dialog", dialog)
    magnet = "magnet:?xt=urn:btih:example"
    url = urlsplit(player_utils.get_torrent_url_for_client(magnet, "", "movie", {}))
    assert url.netloc == "plugin.video.jacktook"
    assert parse_qs(url.query) == {"action": ["play_magnet"], "magnet": [magnet]}
    dialog.assert_not_called()


@pytest.fixture
def playback(monkeypatch):
    api = Mock()
    api.torrents.return_value = []
    api.get_torrent_info.return_value = {"stat": 2, "poster": "poster.jpg"}
    api.get_playlist.return_value = ""
    api.get_stream_url.return_value = "http://server/stream/video.mkv?index=2&play"
    preloaded = Event()
    api.preload_torrent.side_effect = lambda *args: preloaded.set()
    progress = Mock()
    progress.iscanceled.return_value = False
    item, resolved, window = Mock(), Mock(), Mock()
    monitor, player = Mock(), Mock()
    monitor.waitForAbort.return_value = False
    player.isPlaying.side_effect = [True, False]
    player.getPlayingFile.return_value = api.get_stream_url.return_value
    monkeypatch.setattr(torrserver_init, "get_torrserver_api", lambda: api)
    monkeypatch.setattr("lib.utils.tmdb_init.ensure_tmdb_init", lambda: None)
    monkeypatch.setattr(xbmc, "Monitor", lambda: monitor)
    monkeypatch.setattr(xbmc, "Player", lambda: player)
    monkeypatch.setattr(xbmcgui, "DialogProgress", lambda: progress)
    monkeypatch.setattr(xbmcgui, "ListItem", Mock(return_value=item))
    monkeypatch.setattr(xbmcplugin, "setResolvedUrl", resolved)
    monkeypatch.setattr(kodi, "Window", lambda window_id: window)
    get_setting = kodi.get_setting
    monkeypatch.setattr(
        kodi, "get_setting",
        lambda key, default=None: False if key == "ask_to_delete_torrent" else get_setting(key, default),
    )
    core_route = Mock()
    monkeypatch.setattr(router, "_route_core", core_route)

    def invoke(action, **params):
        monkeypatch.setattr(sys, "argv", ["plugin://plugin.video.jacktook/", "42", "?" + urlencode({"action": action, **params})])
        router.addon_router()
        core_route.assert_not_called()

    return invoke, api, preloaded, progress, item, resolved, window


def test_buffer_and_play_polls_until_ready_then_resolves(playback):
    invoke, api, preloaded, progress, item, resolved, window = playback
    statuses = iter([
        {"preloaded_bytes": 0, "preload_size": 0},
        {"preloaded_bytes": 50, "preload_size": 100},
        {"preloaded_bytes": 100, "preload_size": 100},
    ])

    def poll(*args):
        assert preloaded.wait(1)
        resolved.assert_not_called()
        return next(statuses)

    api.get_torrent_file_info.side_effect = poll
    api.get_playlist.return_value = (
        "#EXTVLCOPT:input-slave=http://server/sub.srt#http://server/sub.idx\n"
        "http://server/stream/video.mkv?index=2&play\n"
    )
    invoke(
        "buffer_and_play", info_hash="abc", file_id=2, path="folder/video.mkv",
        resolution_token="session", subtitles='["/local/sub.srt","http://server/sub.srt"]',
    )

    api.preload_torrent.assert_called_once_with("abc", "2")
    assert [call.args[0] for call in progress.update.call_args_list] == [0, 50]
    progress.close.assert_called_once()
    api.get_stream_url.assert_called_once_with(link="abc", file_id="2", path="folder/video.mkv")
    xbmcgui.ListItem.assert_called_once_with(label="video.mkv", path=api.get_stream_url.return_value, offscreen=True)
    item.setProperty.assert_any_call("no-ext-subs-scan", "true")
    item.setSubtitles.assert_called_once_with(["/local/sub.srt", "http://server/sub.srt"])
    resolved.assert_called_once_with(42, True, item)
    window.setProperty.assert_not_called()
    api.drop_torrent.assert_not_called()


@pytest.mark.parametrize(
    ("suffix", "headers"),
    [
        pytest.param(
            "|Authorization=synthetic-header|X-Tracker=value=with=equals",
            {"Authorization": "synthetic-header", "X-Tracker": "value=with=equals"},
            id="kodi-headers",
        ),
        pytest.param("", {}, id="plain-url"),
    ],
)
def test_torrent_download_forwards_locator_headers(playback, monkeypatch, suffix, headers):
    invoke, api, preloaded, _, item, resolved, window = playback
    api.add_torrent_obj.return_value = "abc"
    api.get_torrent_info.return_value["file_stats"] = [
        {"path": "movie.mkv", "id": 2, "length": 150 * 1024**2}
    ]
    api.get_torrent_file_info.return_value = {"preloaded_bytes": 1, "preload_size": 1}
    download = MagicMock()
    response = download.return_value.__enter__.return_value
    response.content = b"d4:infodee"
    monkeypatch.setattr("lib.torrent_playback.playback.requests.get", download)
    url = "https://example.invalid/file.torrent?kind=private&format=torrent"

    invoke("torrserver_play_url", url=url + suffix, resolution_token="session")

    download.assert_called_once()
    assert (download.call_args.kwargs.get("headers") or {}) == headers
    assert download.call_args.args == (url,)
    response.raise_for_status.assert_called_once_with()
    api.add_torrent_obj.assert_called_once()
    uploaded = api.add_torrent_obj.call_args.args[0]
    assert uploaded.read() == response.content
    assert api.add_torrent_obj.call_args.kwargs == {"title": "", "poster": "", "category": None}
    assert preloaded.wait(1)
    api.preload_torrent.assert_called_once_with("abc", "2")
    resolved.assert_called_once_with(42, True, item)
    window.setProperty.assert_not_called()


def test_cancelled_buffering_reports_failure_for_only_the_current_token(playback):
    invoke, api, _, progress, item, resolved, window = playback
    api.get_torrent_file_info.return_value = {"preloaded_bytes": 0, "preload_size": 100}
    progress.iscanceled.return_value = True

    invoke("buffer_and_play", info_hash="abc", file_id=2, path="video.mkv", resolution_token="current")

    window.setProperty.assert_called_once_with("plugin.video.jacktook.torrserver.resolution_status.current", "failed")
    resolved.assert_called_once_with(42, False, item)
    progress.close.assert_called_once()
    api.drop_torrent.assert_called_once_with("abc", timeout=5)
    api.get_stream_url.assert_not_called()
    api.remove_torrent.assert_not_called()


@pytest.mark.parametrize(("paths", "chosen", "use_picker"), [
    (["Season 02/EP03.mkv", "Show S02E03.mkv", "Show S02E04.mkv"], "Show S02E03.mkv", False),
    (["Show S02E03-E04.mkv", "Show 2x03.mkv"], "Show 2x03.mkv", False),
    (["A.S02E03.mkv", "B.S02E03.mkv"], "A.S02E03.mkv", True),
    (["Show S02E03.mkv"], "Show S02E03.mkv", False),
    (["Show S02E04.mkv"], "Show S02E04.mkv", True),
])
def test_play_magnet_selects_episode_without_guessing(playback, monkeypatch, paths, chosen, use_picker):
    invoke, api, _, _, item, resolved, _ = playback
    api.add_magnet.return_value = "abc"
    api.get_torrent_info.return_value["file_stats"] = [
        {"path": path, "id": index, "length": 150 * 1024**2}
        for index, path in enumerate(paths, 1)
    ]
    api.get_torrent_file_info.return_value = {"preloaded_bytes": 1, "preload_size": 1}
    picker = Mock(return_value=0)
    monkeypatch.setattr(xbmcgui.Dialog, "select", picker)
    monkeypatch.setattr("lib.utils.torrent.display_metadata.save_display_metadata", Mock())
    magnet = "magnet:?xt=urn:btih:example"
    invoke("play_magnet", magnet=magnet, title="Episode title", category="tv", season="02", episode="03")

    api.add_magnet.assert_called_once_with(magnet, title="Episode title", poster="", category="tv")
    api.get_stream_url.assert_called_once_with(link="abc", file_id=str(paths.index(chosen) + 1), path=chosen)
    if use_picker:
        picker.assert_called_once_with("Select file", paths)
    else:
        picker.assert_not_called()
    resolved.assert_called_once_with(42, True, item)


@pytest.fixture
def stop_prompt(playback, monkeypatch):
    invoke, api, _, _, item, resolved, _ = playback
    api._base_url = "http://server:80"
    api.get_torrent_file_info.return_value = {"preloaded_bytes": 1, "preload_size": 1}
    api.remove_torrent.return_value = Mock(status_code=200)
    settings = Mock(return_value=True)
    monkeypatch.setattr(kodi, "get_setting", settings)
    translations = {
        91162: "TorrServer connection help",
        91167: "Remove this torrent from TorrServer?",
        91168: "Remove torrent",
    }
    monkeypatch.setattr(kodi.ADDON, "getLocalizedString", translations.__getitem__)
    prompt, delete_metadata, builtin, folder, notify = (
        Mock(return_value=False), Mock(), Mock(), Mock(), Mock(),
    )
    monkeypatch.setattr(xbmcgui.Dialog, "yesno", prompt)
    monkeypatch.setattr(display_metadata, "delete_display_metadata", delete_metadata)
    monkeypatch.setattr(xbmc, "executebuiltin", builtin)
    # Ignore busy-window cleanup before Kodi accepts the resolved stream.
    resolved.side_effect = lambda *_: builtin.reset_mock()
    monkeypatch.setattr(xbmc, "getInfoLabel", folder)
    monkeypatch.setattr(xbmc, "getCondVisibility", Mock(return_value=False))
    monkeypatch.setattr("lib.api.torrserver.client.notification", notify)
    monkeypatch.setattr("lib.torrent_playback.playback.notification", notify)
    xbmc.Player().isPlaying.side_effect = [False, True, True, False]

    def play():
        invoke("buffer_and_play", info_hash="abc", file_id=2, path="video.mkv")
        resolved.assert_called_once_with(42, True, item)
        api.drop_torrent.assert_not_called()

    return play, api, settings, prompt, delete_metadata, builtin, folder, notify


def test_stop_prompt_waits_for_playback_and_busy_dialog(stop_prompt):
    play, api, settings, prompt, delete_metadata, builtin, folder, notify = stop_prompt

    def busy(condition):
        if "busydialog" in condition:
            prompt.assert_not_called()
            return xbmc.getCondVisibility.call_count == 2
        return False

    xbmc.getCondVisibility.side_effect = busy

    observed = Mock(return_value=False)
    prompt.side_effect = lambda *_: observed(
        xbmc.Player().isPlaying.call_count, xbmc.Monitor().waitForAbort.call_args_list.copy(),
    )
    play()

    prompt.assert_called_once_with("Remove torrent", "Remove this torrent from TorrServer?")
    observed.assert_called_once_with(4, [call(0.5), call(0.2), call(0.5), call(0.1)])
    assert call("ask_to_delete_torrent", True) in settings.call_args_list
    api.remove_torrent.assert_not_called()
    delete_metadata.assert_not_called()
    builtin.assert_not_called()
    folder.assert_not_called()
    notify.assert_not_called()


def test_stop_prompt_busy_wait_is_bounded(stop_prompt):
    play, _, _, prompt, *_ = stop_prompt
    xbmc.getCondVisibility.side_effect = lambda condition: "busydialog" in condition

    play()

    prompt.assert_called_once_with("Remove torrent", "Remove this torrent from TorrServer?")
    assert xbmc.Monitor().waitForAbort.call_args_list.count(call(0.1)) == 100


@pytest.mark.parametrize(("folder_action", "params", "navigation"), [
    ("torrent_files", {"info_hash": "abc"}, [call("Action(Back)", False)]),
    ("torrents", {"category": "Sci & Fi"}, [call("Container.Refresh")]),
    ("torrents", {"uncategorized": True}, [call("Container.Refresh")]),
    ("torrents", {"list": True}, [call("Container.Refresh")]),
    ("torrserver_all", {}, [call("Container.Refresh")]),
    ("torrent_files", {"info_hash": "other"}, []),
    ("search", {}, []),
])
def test_confirming_stop_removes_torrent_and_updates_current_folder(
    stop_prompt, folder_action, params, navigation,
):
    play, api, _, prompt, delete_metadata, builtin, folder, notify = stop_prompt
    prompt.return_value = True
    folder.return_value = kodi.build_url(folder_action, **params)
    effects = Mock()
    effects.attach_mock(api.remove_torrent, "remove")
    effects.attach_mock(delete_metadata, "delete_metadata")
    effects.attach_mock(builtin, "builtin")

    play()

    prompt.assert_called_once_with("Remove torrent", "Remove this torrent from TorrServer?")
    assert effects.mock_calls == [
        call.builtin("Dialog.Close(busydialognocancel)", False),
        call.builtin("Dialog.Close(busydialog)", False),
        call.remove("abc"),
        call.delete_metadata("http://server:80", "abc"),
        *[call.builtin(*effect.args) for effect in navigation],
    ]
    folder.assert_called_once_with("Container.FolderPath")
    notify.assert_not_called()


@pytest.mark.parametrize("reason", ["disabled", "never-started", "abort"])
def test_stop_prompt_skipped(stop_prompt, monkeypatch, reason):
    play, api, settings, prompt, delete_metadata, builtin, folder, notify = stop_prompt
    if reason == "disabled":
        settings.return_value = False
    elif reason == "never-started":
        xbmc.Player().isPlaying.side_effect = None
        xbmc.Player().isPlaying.return_value = False
        monkeypatch.setattr(player, "monotonic", Mock(side_effect=[0, 60]))
    else:
        xbmc.Monitor().waitForAbort.side_effect = [False, True]

    play()

    prompt.assert_not_called()
    api.remove_torrent.assert_not_called()
    delete_metadata.assert_not_called()
    builtin.assert_not_called()
    folder.assert_not_called()
    notify.assert_not_called()


@pytest.mark.parametrize("unreachable_at", ["probe", "remove"])
def test_stop_prompt_unreachable_server_notifies_once(stop_prompt, monkeypatch, unreachable_at):
    play, api, _, prompt, delete_metadata, builtin, folder, notify = stop_prompt
    prompt.return_value = True

    def request(method, url, **kwargs):
        if url.endswith("/echo") and unreachable_at == "remove":
            return Mock(content=b"TorrServer")
        raise requests.ConnectionError("TorrServer went offline")

    client = TorrServer("server", 80, "", "", session=Mock(request=Mock(side_effect=request)))
    probe = PropertyMock(side_effect=lambda: client.torr_version)
    monkeypatch.setattr(type(api), "torr_version", probe, raising=False)
    api.remove_torrent.side_effect = client.remove_torrent

    play()

    prompt.assert_called_once_with("Remove torrent", "Remove this torrent from TorrServer?")
    probe.assert_called_once_with()
    if unreachable_at == "probe":
        api.remove_torrent.assert_not_called()
    else:
        api.remove_torrent.assert_called_once_with("abc")
    notify.assert_called_once_with("TorrServer connection help")
    delete_metadata.assert_not_called()
    builtin.assert_not_called()
    folder.assert_not_called()


@pytest.mark.parametrize("action", ["play_magnet", "torrserver_play_url", "play_info_hash", "duplicate"])
@pytest.mark.parametrize(("failure", "message"), [
    ("timeout", "Timed out waiting for torrent metadata"),
    ("empty", "No candidate video files found in torrent"),
    ("cancel", None),
])
def test_early_failure_drops_only_new_torrents(playback, monkeypatch, action, failure, message):
    invoke, api, _, progress, item, resolved, window = playback
    monkeypatch.setattr(kodi, "get_setting", Mock(return_value=True))
    prompt = Mock()
    monkeypatch.setattr(xbmcgui.Dialog, "yesno", prompt)
    api.add_magnet.return_value = api.add_torrent_obj.return_value = "abc"
    download = MagicMock()
    download.return_value.__enter__.return_value.content = b"torrent"
    monkeypatch.setattr("lib.torrent_playback.playback.requests.get", download)
    notify = Mock()
    monkeypatch.setattr("lib.torrent_playback.playback.notification", notify)
    if failure == "timeout":
        api.get_torrent_info.return_value = {"stat": 1}
        ticks = iter([0, 0, buffering.METADATA_TIMEOUT])
        monkeypatch.setattr(buffering, "monotonic", lambda: next(ticks, buffering.METADATA_TIMEOUT))
    elif failure == "cancel":
        api.get_torrent_info.return_value["file_stats"] = [
            {"path": f"video-{index}.mkv", "id": index, "length": 150 * 1024**2}
            for index in (1, 2)
        ]
        monkeypatch.setattr(xbmcgui.Dialog, "select", Mock(return_value=-1))

    if action == "duplicate":
        api.torrents.return_value = [{"hash": "ABC"}]
    invoke(
        "play_magnet" if action == "duplicate" else action, info_hash="abc",
        magnet="magnet:?xt=urn:btih:example", url="https://example.invalid/a.torrent",
        resolution_token="session",
    )

    if action in ("play_magnet", "torrserver_play_url"):
        api.drop_torrent.assert_called_once()
        assert api.drop_torrent.call_args.args == ("abc",)
    else:
        api.drop_torrent.assert_not_called()
    if message:
        notify.assert_called_once_with(message)
    else:
        notify.assert_not_called()
    if failure == "timeout":
        progress.close.assert_called_once()
    resolved.assert_called_once_with(42, False, item)
    window.setProperty.assert_called_once_with("plugin.video.jacktook.torrserver.resolution_status.session", "failed")
    api.preload_torrent.assert_not_called()
    api.remove_torrent.assert_not_called()
    prompt.assert_not_called()


@pytest.fixture
def sync_preload(monkeypatch):
    def start_thread(*, target, args, daemon):
        return Mock(start=lambda: target(*args))

    monkeypatch.setattr(buffering, "Thread", start_thread)
    monkeypatch.setattr(buffering, "Event", Mock(return_value=Mock(wait=Mock(return_value=False))))


def test_preload_unexpected_error_reaches_route_before_status_poll(playback, monkeypatch, sync_preload):
    invoke, api, _, progress, item, resolved, _ = playback
    api.preload_torrent.side_effect = ValueError("bad preload payload")
    notify = Mock()
    monkeypatch.setattr("lib.torrent_playback.playback.notification", notify)

    invoke("buffer_and_play", info_hash="abc", file_id=2, path="video.mkv")

    resolved.assert_called_once_with(42, False, item)
    notify.assert_called_once_with("bad preload payload")
    api.preload_torrent.assert_called_once_with("abc", "2")
    api.get_torrent_file_info.assert_not_called()
    progress.close.assert_called_once()


def test_cleanup_error_does_not_mask_cancellation(playback, monkeypatch):
    invoke, api, _, progress, item, resolved, _ = playback
    progress.iscanceled.return_value = True
    api.drop_torrent.side_effect = RuntimeError("drop failed")
    notify = Mock()
    monkeypatch.setattr("lib.torrent_playback.playback.notification", notify)

    invoke("buffer_and_play", info_hash="abc", file_id=2, path="video.mkv")

    api.drop_torrent.assert_called_once()
    notify.assert_not_called()
    progress.close.assert_called_once()
    resolved.assert_called_once_with(42, False, item)


def _status_response(code=200, **payload):
    return Mock(status_code=code, json=Mock(return_value=payload))


@pytest.mark.parametrize("operation", ["preload", "metadata", "metadata-refresh", "status"])
@pytest.mark.parametrize(("failures", "message"), [
    ([429, 503, None], None),
    ([404], "TorrServer /stream returned HTTP 404"),
    ([None, None, None, None], "TorrServer connection help"),
])
def test_playback_poll_retry_policy(playback, monkeypatch, sync_preload, operation, failures, message):
    invoke, _, _, progress, item, resolved, _ = playback
    notify = Mock()
    monkeypatch.setattr("lib.api.torrserver.client.notification", notify)
    monkeypatch.setattr("lib.api.torrserver.client.translation", lambda _: "TorrServer connection help")
    monkeypatch.setattr("lib.torrent_playback.playback.notification", notify)
    pending = iter(failures)
    target_calls = Mock()
    first_metadata = True

    def request(method, url, **kwargs):
        nonlocal first_metadata
        params = kwargs.get("params", {})
        if params.get("preload"):
            kind = "preload"
        elif params.get("index"):
            kind = "status"
        else:
            kind = "metadata"
        if not url.endswith("/stream"):
            return Mock(status_code=200, content=b"")
        if kind == "metadata" and operation == "metadata-refresh":
            if first_metadata:
                first_metadata = False
                return _status_response(stat=1)
            kind = "metadata-refresh"
        if kind == operation:
            target_calls()
            code = next(pending, 200)
            if code is None:
                raise requests.ConnectionError("stream disconnected")
            if code != 200:
                return _status_response(code)
        return _status_response(stat=2, preloaded_bytes=1, preload_size=1)

    api = TorrServer("server", 80, "", "", session=Mock(request=request))
    monkeypatch.setattr(torrserver_init, "get_torrserver_api", lambda: api)
    monkeypatch.setattr("lib.torrent_playback.playback.monitor_playback", Mock())
    invoke("buffer_and_play", info_hash="abc", file_id=2, path="video.mkv")

    resolved.assert_called_once_with(42, message is None, item)
    assert target_calls.call_count == len(failures) + (message is None)
    if message:
        notify.assert_called_once_with(message)
    else:
        notify.assert_not_called()
    if operation == "status" and message is None:
        assert progress.update.call_args_list[-1].args == (0, "Retrying TorrServer (3/3)…")


def test_pause_overlay_continues_after_transport_error(playback, monkeypatch):
    _, api, *_ = playback
    monkeypatch.setattr(player, "_playing_url", Mock(return_value="stream"))
    monkeypatch.setattr(xbmc, "getCondVisibility", Mock(return_value=True))
    monkeypatch.setattr(xbmc.Monitor(), "waitForAbort", Mock(side_effect=[False, True]))
    clock = iter([0, 1, 2])
    monkeypatch.setattr(player, "monotonic", lambda: next(clock))
    overlay = Mock()
    monkeypatch.setattr(player, "TorrentStatusOverlay", Mock(return_value=overlay))
    log = Mock()
    monkeypatch.setattr(player, "kodilog", log)
    status = {"stat": 2}
    api.get_torrent_info.side_effect = [requests.ConnectionError("overlay disconnected"), status]

    player.monitor_playback(api, "abc", "stream", "video.mkv")

    log.assert_called_once_with("[TORRSERVER] Could not refresh pause overlay")
    overlay.update.assert_called_once_with(status, "video.mkv")
    overlay.close.assert_called_once_with()


def test_torrent_download_decodes_content_encoding(playback, monkeypatch):
    from urllib3.response import HTTPResponse

    invoke, api, _, _, item, resolved, _ = playback
    api.add_torrent_obj.return_value = "abc"
    api.get_torrent_info.return_value["file_stats"] = [
        {"path": "movie.mkv", "id": 2, "length": 150 * 1024**2}
    ]
    api.get_torrent_file_info.return_value = {"preloaded_bytes": 1, "preload_size": 1}
    torrent = b"d4:infodee"
    response = requests.Response()
    response.status_code = 200
    response.raw = HTTPResponse(
        body=BytesIO(gzip.compress(torrent)), headers={"Content-Encoding": "gzip"},
        preload_content=False, decode_content=False,
    )
    monkeypatch.setattr("lib.torrent_playback.playback.requests.get", Mock(return_value=response))
    uploaded = Mock(return_value="abc")
    api.add_torrent_obj.side_effect = lambda stream, **kwargs: uploaded(stream.read())

    invoke("torrserver_play_url", url="https://example.invalid/a.torrent")

    uploaded.assert_called_once_with(torrent)
    resolved.assert_called_once_with(42, True, item)
