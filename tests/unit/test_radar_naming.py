"""Radar naming: no Burst left in labels, settings, messages or source keys."""

import json
import re
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import pytest

from lib.domain.torrent import TorrentStream
from lib.gui.source_select import _get_source_indexer_label
from lib.utils.general.utils import Indexer

ROOT = Path(__file__).resolve().parents[2]
RADAR = "script.jacktook.radar"


def test_radar_source_key_is_radar():
    assert Indexer.RADAR == "Radar"


def test_radar_results_are_labelled_radar_in_the_source_list():
    source = TorrentStream(title="Movie", type="Torrent", indexer=Indexer.RADAR)
    assert _get_source_indexer_label(source, {}) == "Radar"


@patch("lib.gui.source_manager_dialog.get_setting")
@patch("lib.gui.source_manager_dialog.xbmcgui.Dialog")
@patch("lib.gui.source_manager_dialog.xbmcgui.ListItem")
@patch("lib.gui.source_manager_dialog.cache")
def test_source_manager_shows_and_saves_radar(
    mock_cache, mock_listitem, mock_dialog_cls, mock_get_setting
):
    mock_get_setting.side_effect = lambda key: key in ("jackett_enabled", "radar_enabled")
    mock_cache.get.return_value = None
    dialog = MagicMock()
    dialog.multiselect.return_value = [0, 1]
    mock_dialog_cls.return_value = dialog
    saved = {}
    mock_cache.set.side_effect = lambda key, value, *args, **kwargs: saved.update({key: value})

    from lib.gui.source_manager_dialog import open_source_manager_dialog

    open_source_manager_dialog()

    labels = [call.kwargs.get("label", call.args[0] if call.args else "") for call in mock_listitem.call_args_list]
    assert labels == ["Jackett", "Radar"]
    selection = saved["source_manager_selection"]
    assert (json.loads(selection) if isinstance(selection, str) else selection) == ["Jackett", "Radar"]


def test_radar_settings_action_opens_radar_settings(monkeypatch):
    import lib.navigation
    from lib.router import _route_core

    opened = Mock()
    monkeypatch.setattr(lib.navigation, "open_radar_config", opened)
    _route_core("open_radar_config", {})
    opened.assert_called_once_with({})


def test_settings_open_radar_with_the_new_action():
    settings = (ROOT / "resources" / "settings.xml").read_text(encoding="utf-8")
    assert "action=open_radar_config" in settings
    assert "open_burst_config" not in settings


def test_radar_setting_ids_do_not_mention_burst():
    settings = (ROOT / "resources" / "settings.xml").read_text(encoding="utf-8")
    ids = re.findall(r'<(?:setting|group) id="([^"]+)"', settings)
    assert {"radar", "radar_enabled", "radar_config"} <= set(ids)
    assert [i for i in ids if "burst" in i.lower()] == []
    code = [p for p in (ROOT / "lib").rglob("*.py") if "jacktookburst" in p.read_text(encoding="utf-8")]
    assert code == []


def test_no_user_visible_text_mentions_burst():
    for po in (ROOT / "resources" / "language").glob("*/strings.po"):
        offending = [line for line in po.read_text(encoding="utf-8").splitlines()
                     if re.match(r"msg(id|str) ", line) and "burst" in line.lower()]
        assert offending == [], po.parent.name


def test_client_messages_name_radar(monkeypatch):
    from lib.jacktook import client as client_module

    report = Mock()
    radar = client_module.Radar(notification=Mock())
    monkeypatch.setattr(radar, "handle_exception", report)
    monkeypatch.setattr(client_module, "search_providers", lambda *a, **k: ([], True))

    assert radar.search("", "Title", "search", "", None, None) == []
    report.assert_called_once_with("Radar error: No results found")

    report.reset_mock()
    monkeypatch.setattr(client_module, "search_providers", Mock(side_effect=TypeError))
    assert radar.search("", "Title", "search", "", None, None) == []
    report.assert_called_once_with("Radar search failed (TypeError)")


@pytest.mark.parametrize("installed", [(RADAR,), ("script.jacktook.burst",), ()])
def test_settings_shortcut_always_opens_radar(installed, monkeypatch):
    from lib.utils.kodi import utils

    conditions = {f"System.HasAddon({addon_id})" for addon_id in installed}
    close, builtin = Mock(), Mock()
    monkeypatch.setattr(utils.xbmc, "getCondVisibility", lambda condition: condition in conditions)
    monkeypatch.setattr(utils, "close_all_dialog", close)
    monkeypatch.setattr(utils.xbmc, "executebuiltin", builtin)

    utils.radar_addon_settings()

    close.assert_called_once_with()
    builtin.assert_called_once_with(f"Addon.OpenSettings({RADAR})")
