import sys
from threading import Event
from unittest.mock import MagicMock, Mock
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
import xbmc
import xbmcgui
import xbmcplugin

from lib import router
from lib.utils.kodi import utils as kodi
from lib.utils.player import utils as player_utils
from lib.utils.torrent import torrserver_init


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
    monkeypatch.setattr(player_utils, "get_setting", lambda key: player_utils.Players.JACKTORR)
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
    monkeypatch.setattr("lib.torrent_playback.playback.requests.get", download)
    url = "https://example.invalid/file.torrent?kind=private&format=torrent"

    invoke("torrserver_play_url", url=url + suffix, resolution_token="session")

    download.assert_called_once()
    assert (download.call_args.kwargs.get("headers") or {}) == headers
    assert download.call_args.args == (url,)
    response.raise_for_status.assert_called_once_with()
    api.add_torrent_obj.assert_called_once_with(response.raw, title="", poster="", category=None)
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
    api.drop_torrent.assert_called_once_with("abc")
    api.get_stream_url.assert_not_called()
    api.remove_torrent.assert_not_called()


@pytest.mark.parametrize(("paths", "chosen", "use_picker"), [
    (["Season 02/EP03.mkv", "Show S02E03.mkv", "Show S02E04.mkv"], "Show S02E03.mkv", False),
    (["Show S02E03-E04.mkv", "Show 2x03.mkv"], "Show 2x03.mkv", False),
    (["A.S02E03.mkv", "B.S02E03.mkv"], "A.S02E03.mkv", True),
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
        assert picker.call_args.args[-1] == paths
    else:
        picker.assert_not_called()
    resolved.assert_called_once_with(42, True, item)
