import importlib
import sys
from unittest.mock import MagicMock, patch

HASH = "dd8255ecdc7ca55fb0bbf81323d87062db1f6d1c"


def _load_torrserver_utils():
    if "lib.utils.torrent.torrserver_utils" in sys.modules:
        return importlib.reload(sys.modules["lib.utils.torrent.torrserver_utils"])
    return importlib.import_module("lib.utils.torrent.torrserver_utils")


def _api_with_record(title="Jacktook test BBB", poster="", category=""):
    api = MagicMock()
    api._base_url = "http://127.0.0.1:5665"
    api.get_torrent_info_by_hash.return_value = {
        "title": title,
        "poster": poster,
        "category": category,
    }
    return api


class TestEditingKeepsTheRecord:
    def test_category_edit_keeps_title_and_poster(self):
        utils = _load_torrserver_utils()
        api = _api_with_record(title="Jacktook test BBB", poster="http://img/p.jpg")

        with patch.object(utils, "get_torrserver_api", return_value=api), patch.object(
            utils, "Dialog"
        ) as dialog, patch.object(utils, "translation", return_value="x"):
            dialog.return_value.input.return_value = "test"
            assert utils._edit_torrent(HASH, "category", 91113) is True

        api.set_torrent.assert_called_once_with(
            HASH, title="Jacktook test BBB", poster="http://img/p.jpg", category="test"
        )

    def test_poster_edit_still_sends_the_new_poster(self):
        utils = _load_torrserver_utils()
        api = _api_with_record(title="Jacktook test BBB", category="movies")

        with patch.object(utils, "get_torrserver_api", return_value=api), patch.object(
            utils, "Dialog"
        ) as dialog, patch.object(utils, "translation", return_value="x"), patch.object(
            utils, "get_display_metadata", return_value=None
        ):
            dialog.return_value.input.return_value = "http://img/new.jpg"
            assert utils._edit_torrent(HASH, "poster", 91111) is True

        kwargs = api.set_torrent.call_args.kwargs
        assert kwargs["poster"] == "http://img/new.jpg"
        assert kwargs["category"] == "movies"
