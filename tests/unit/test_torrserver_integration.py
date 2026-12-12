"""Exercise Jacktook's torrent entry points with no legacy addon installed."""

import json
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import urlsplit
from xml.etree import ElementTree

import pytest
import requests
import xbmc
import xbmcgui
import xbmcplugin

from lib import navigation, router
from lib.nav import torrserver as nav_torrserver
from lib.torrent_playback import playback
from lib.utils.kodi import utils as kodi
from lib.utils.player import utils as player_utils
from lib.utils.torrent import torrserver_utils

ROOT = Path(__file__).resolve().parents[2]
MAGNET = "magnet:?xt=urn:btih:" + "a" * 40
HINT = (
    "TorrServer is unreachable. Enable the built-in server or configure an external "
    "TorrServer in Jacktook settings."
)
LABEL = "TorrServer (built-in or external)"


def _english_string(string_id):
    text = (ROOT / "resources/language/resource.language.en_gb/strings.po").read_text(encoding="utf-8")
    return text.split(f'msgctxt "#{string_id}"\nmsgid "', 1)[1].split('"\n', 1)[0]


@pytest.fixture
def without_legacy_addon(monkeypatch):
    monkeypatch.setattr(kodi, "JACKTORR_ADDON", None)
    monkeypatch.setattr(kodi, "ADDON_ID", "plugin.video.jacktook")
    monkeypatch.setattr(kodi.ADDON, "getSetting", lambda _: "")
    monkeypatch.setattr(
        kodi.ADDON, "getLocalizedString", lambda key: {91162: HINT, 30714: LABEL}.get(key, f"label-{key}"),
    )
    dialog = Mock()
    dialog.select.return_value = 0
    dialog.input.return_value = "new poster"
    monkeypatch.setattr(xbmcgui, "Dialog", lambda: dialog)
    monkeypatch.setattr(torrserver_utils, "Dialog", lambda: dialog)
    monkeypatch.setattr(player_utils, "Dialog", lambda: dialog)
    monkeypatch.setattr(nav_torrserver, "show_keyboard", lambda _label: MAGNET)
    return dialog


def test_source_add_does_not_require_legacy_addon(without_legacy_addon, monkeypatch):
    api = Mock()
    api.add_magnet.return_value = "saved"
    monkeypatch.setattr(torrserver_utils, "get_torrserver_api", lambda: api)
    monkeypatch.setattr(torrserver_utils, "save_display_metadata", Mock())
    monkeypatch.setattr(torrserver_utils, "save_torrent_meta", Mock())

    assert torrserver_utils.add_source_to_torrserver(magnet=MAGNET) == "saved"

    api.add_magnet.assert_called_once_with(MAGNET, title="", poster="")
    assert [call.args[1] for call in without_legacy_addon.notification.call_args_list] == ["label-90360"]


def test_client_label_changes_without_changing_the_stored_value(without_legacy_addon):
    settings = ElementTree.parse(ROOT / "resources/settings.xml")
    setting = settings.find(".//setting[@id='torrent_client']")
    option = setting.find("./constraints/options/option[@label='30714']")
    assert option.text == setting.findtext("default") == player_utils.Players.TORRSERVER == "Jacktorr"
    assert _english_string(option.attrib["label"]) == LABEL

    assert player_utils.get_torrent_client_selection(MAGNET, "", "movie", {}) == "Jacktorr"
    assert without_legacy_addon.select.call_args.args[1] == [LABEL, "Torrest", "Elementum"]


@pytest.mark.parametrize(
    ("action", "params"),
    [
        ("source_add", {}),
        ("torrserver_add", {}),
        ("torrserver_all", {}),
        ("play_magnet", {"magnet": MAGNET}),
        ("torrent_files", {"info_hash": "abc"}),
        ("torrent_action", {"action_str": "set_poster", "info_hash": "abc"}),
        ("display_picture", {"info_hash": "abc", "path": "cover.jpg", "file_id": 1}),
        ("display_text", {"info_hash": "abc", "path": "readme.txt", "file_id": 1}),
        ("torrserver_search", {"query": "test"}),
        ("torrserver_apply_settings", {}),
    ],
)
def test_unreachable_server_shows_one_actionable_notification(
    action, params, without_legacy_addon, monkeypatch,
):
    request = Mock(side_effect=requests.ConnectionError("raw connection failure"))
    monkeypatch.setattr(requests, "request", request)
    monkeypatch.setattr(xbmc, "Monitor", lambda: Mock(**{"waitForAbort.return_value": False}))
    resolved, store_display, store_meta = Mock(), Mock(), Mock()
    end_directory, builtin = Mock(), Mock()
    monkeypatch.setattr(xbmcplugin, "setResolvedUrl", resolved)
    monkeypatch.setattr(kodi, "endOfDirectory", end_directory)
    monkeypatch.setattr(xbmc, "executebuiltin", builtin)
    monkeypatch.setattr(torrserver_utils, "save_display_metadata", store_display)
    monkeypatch.setattr(torrserver_utils, "save_torrent_meta", store_meta)

    if action == "source_add":
        assert torrserver_utils.add_source_to_torrserver(magnet=MAGNET) is None
    else:
        router._route_torrserver(action, params)

    assert [call.args[1] for call in without_legacy_addon.notification.call_args_list] == [HINT]
    assert _english_string(91162) == HINT
    assert request.called
    assert resolved.call_count == (action == "play_magnet")
    if action == "play_magnet":
        assert resolved.call_args.args[1] is False
    store_display.assert_not_called()
    store_meta.assert_not_called()
    without_legacy_addon.textviewer.assert_not_called()
    assert all(
        not call.args[0].startswith(("Container.Refresh", "ShowPicture"))
        for call in builtin.call_args_list
    )
    if action in {"torrserver_all", "torrent_files", "torrserver_search"}:
        end_directory.assert_called_once_with(kodi.get_addon_handle(), cacheToDisc=False)
    else:
        end_directory.assert_not_called()


@pytest.mark.parametrize(("action", "path"), [
    ("display_picture", "cover.jpg"), ("display_text", "readme.txt"),
])
def test_torrent_file_viewers_still_use_the_stream(action, path, without_legacy_addon, monkeypatch):
    request = Mock(return_value=Mock(content=b"MatriX", text="Hello from TorrServer"))
    show = Mock()
    monkeypatch.setattr(requests, "request", request)
    monkeypatch.setattr(torrserver_utils, "show_picture", show)
    stream_url = f"http://127.0.0.1:5665/stream/{path}?link=abc&index=1&play"

    router._route_torrserver(action, {"info_hash": "abc", "path": path, "file_id": 1})

    if action == "display_picture":
        assert request.call_args.args == ("get", "http://127.0.0.1:5665/echo")
        show.assert_called_once_with(stream_url)
        without_legacy_addon.textviewer.assert_not_called()
    else:
        assert request.call_args.args == ("get", stream_url)
        without_legacy_addon.textviewer.assert_called_once_with(path, "Hello from TorrServer")
        show.assert_not_called()
    without_legacy_addon.notification.assert_not_called()


def test_external_server_lists_and_plays_without_legacy_addon(without_legacy_addon, monkeypatch):
    settings = {
        "builtin_torrserver": "false", "torrserver_host": "external.invalid",
        "torrserver_port": "8443", "torrserver_ssl": "true",
    }
    monkeypatch.setattr(kodi.ADDON, "getSetting", lambda key: settings.get(key, ""))
    monkeypatch.setattr(player_utils, "get_setting", lambda key: "Jacktorr")
    monkeypatch.setattr(player_utils, "_save_torrserver_playback_metadata", Mock())
    endpoint = "https://external.invalid:8443"
    video = {"path": "film.mkv", "id": 2, "length": 150 * 1024**2}
    resolved, rendered = Mock(), Mock()
    monkeypatch.setattr(xbmcplugin, "setResolvedUrl", resolved)
    monkeypatch.setattr(navigation, "addDirectoryItem", rendered)
    monkeypatch.setattr(navigation, "get_display_metadata", lambda *_: {})
    monkeypatch.setattr(navigation, "prune_display_metadata", Mock())
    monkeypatch.setattr(playback.display_metadata, "save_display_metadata", Mock())
    monkeypatch.setattr(playback, "buffer_file", Mock())
    monkeypatch.setattr(playback, "monitor_playback", Mock())
    monkeypatch.setattr(playback, "is_video", lambda path: path == video["path"])
    monkeypatch.setattr(xbmcgui, "ListItem", Mock(return_value=Mock()))
    log = Mock()
    monkeypatch.setattr(playback, "kodilog", log)

    def request(method, url, **kwargs):
        assert url.startswith(endpoint + "/")
        if url.endswith("/torrents"):
            action = json.loads(kwargs["data"])["action"]
            data = [{"hash": "abc", "title": "Film"}] if action == "list" else {"hash": "abc"}
        else:
            data = {"stat": 2, "file_stats": [video]}
        return Mock(status_code=200, json=lambda: data, content=b"")

    monkeypatch.setattr(requests, "request", request)
    router._route_torrserver("torrserver_all", {})
    assert rendered.call_count == 1
    assert "action=torrent_files&info_hash=abc" in rendered.call_args.args[1]

    url = player_utils.get_torrent_url_for_client(MAGNET, "", "movie", {})
    assert urlsplit(url).netloc == "plugin.video.jacktook"
    router._route_torrserver("play_magnet", {"magnet": MAGNET})

    assert resolved.call_count == 1
    assert resolved.call_args.args[1] is True, log.call_args_list
    assert playback.monitor_playback.call_args.args[2] == (
        endpoint + "/stream/film.mkv?link=abc&index=2&play"
    )
    without_legacy_addon.notification.assert_not_called()
