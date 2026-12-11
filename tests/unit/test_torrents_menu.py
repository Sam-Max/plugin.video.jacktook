from unittest.mock import MagicMock, patch

import pytest

from lib import navigation, router
from lib.nav import torrserver as nav_torrserver
from lib.utils.kodi import utils as kodi


def _call_root(params, api=None, *, addon=False, action="torrents"):
    api = api or MagicMock()
    api.torrents.return_value = [
        {"hash": "m", "title": "Movie", "category": "movie"},
        {"hash": "u", "title": "Uncategorized"},
    ]
    items = []
    with patch.object(kodi, "JACKTORR_ADDON", addon), patch.object(
        navigation, "get_torrserver_api", return_value=api
    ), patch.object(navigation, "translation", side_effect=lambda v: f"label-{v}"), patch.object(
        navigation,
        "build_list_item",
        side_effect=lambda label, *_a, **_k: MagicMock(label=label),
    ), patch.object(
        navigation, "build_url", side_effect=lambda action, **p: (action, p)
    ), patch.object(
        navigation,
        "addDirectoryItem",
        side_effect=lambda _h, url, li, isFolder=False: items.append((li.label, url, isFolder)),
    ), patch.object(navigation, "end_of_directory"), patch.object(
        navigation, "apply_section_view"
    ), patch.object(navigation, "prune_display_metadata"), patch(
        "lib.utils.torrent.torrserver_utils.get_torrent_meta", return_value={}
    ):
        router._route_torrserver(action, params)
    return items


def test_standalone_root_lists_library_add_search_and_settings_entries():
    assert _call_root({}) == [
        ("label-91077", ("torrserver_add", {}), False),
        ("label-90012", ("torrents", {"list": True}), True),
        ("label-91109", ("torrserver_all", {}), True),
        ("label-91114", ("torrserver_search", {"source": "rutor"}), True),
        ("label-91115", ("torrserver_search", {"source": "torznab"}), True),
        ("label-91120", ("torrserver_apply_settings", {}), False),
    ]


@pytest.mark.parametrize("addon", [False, True])
def test_existing_list_shows_category_folders(addon):
    items = _call_root({"list": "True"}, addon=addon)
    assert items == [
        ("movie", ("torrents", {"category": "movie"}), True),
        ("label-90963", ("torrents", {"uncategorized": True}), True),
    ]


def test_all_torrents_route_lists_categorized_and_uncategorized_torrents():
    assert "torrserver_all" in router._TORRSERVER_ACTIONS
    assert _call_root({}, action="torrserver_all") == [
        ("Movie", ("torrent_files", {"info_hash": "m"}), True),
        ("Uncategorized", ("torrent_files", {"info_hash": "u"}), True),
    ]


def test_router_dispatches_torrserver_add():
    with patch.object(navigation, "torrserver_add") as add:
        router._route_torrserver("torrserver_add", {"x": "1"})
    add.assert_called_once_with({"x": "1"})


class _Add:
    """Run torrserver_add with patched Kodi dependencies."""

    def __init__(
        self,
        select=0,
        keyboard="magnet:?xt=urn:btih:abc",
        browse="/tmp/a.torrent",
        addon=True,
        api=None,
    ):
        self.api = api or MagicMock()
        self.select = select
        self.keyboard = keyboard
        self.browse = browse
        self.addon = addon

    def run(self):
        self.notif = MagicMock()
        self.refresh = MagicMock()
        self.kb = MagicMock(return_value=self.keyboard)
        self.dialog = MagicMock()
        self.dialog.select.return_value = self.select
        self.dialog.browse.return_value = self.browse
        m = nav_torrserver
        with patch.object(kodi, "JACKTORR_ADDON", self.addon), patch.object(
            m, "get_torrserver_api", return_value=self.api
        ), patch.object(m, "translation", side_effect=lambda v: f"label-{v}"), patch.object(
            m, "notification", self.notif
        ), patch.object(m, "execute_builtin", self.refresh), patch.object(
            m, "show_keyboard", self.kb
        ), patch.object(m.xbmcgui, "Dialog", return_value=self.dialog):
            m.torrserver_add({})
        return self


def test_add_magnet_success_notifies_and_refreshes():
    t = _Add().run()
    t.api.add_magnet.assert_called_once_with("magnet:?xt=urn:btih:abc")
    t.api.add_torrent.assert_not_called()
    t.notif.assert_called_once_with("label-90360")
    t.refresh.assert_called_once_with("Container.Refresh")


def test_add_magnet_strips_input():
    t = _Add(keyboard="  magnet:?x  ").run()
    t.api.add_magnet.assert_called_once_with("magnet:?x")


def test_add_file_success_calls_add_torrent():
    t = _Add(select=1).run()
    t.api.add_torrent.assert_called_once_with("/tmp/a.torrent")
    t.api.add_magnet.assert_not_called()
    assert t.dialog.browse.call_args.args[0] == 1
    assert t.dialog.browse.call_args.args[2:] == ("files", ".torrent")
    t.notif.assert_called_once_with("label-90360")
    t.refresh.assert_called_once_with("Container.Refresh")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"select": -1},
        {"keyboard": None},
        {"keyboard": "   "},
        {"select": 1, "browse": ""},
    ],
)
def test_cancel_paths_make_no_api_call(kwargs):
    t = _Add(**kwargs).run()
    t.api.add_magnet.assert_not_called()
    t.api.add_torrent.assert_not_called()
    t.notif.assert_not_called()
    t.refresh.assert_not_called()


@pytest.mark.parametrize("select", [0, 1])
@pytest.mark.parametrize("exc", [RuntimeError("boom"), OSError("nofile")])
def test_api_errors_do_not_raise(select, exc):
    api = MagicMock()
    api.add_magnet.side_effect = exc
    api.add_torrent.side_effect = exc
    t = _Add(select=select, api=api).run()
    t.notif.assert_called_once()
    t.refresh.assert_not_called()


def test_add_without_jacktorr_uploads_magnet_and_refreshes():
    t = _Add(addon=False).run()
    t.api.add_magnet.assert_called_once_with("magnet:?xt=urn:btih:abc")
    t.api.add_torrent.assert_not_called()
    t.notif.assert_called_once_with("label-90360")
    t.refresh.assert_called_once_with("Container.Refresh")
