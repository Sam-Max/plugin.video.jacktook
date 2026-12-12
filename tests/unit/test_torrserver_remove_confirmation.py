import importlib
import sys
from unittest.mock import MagicMock, patch

HASH = "dd8255ecdc7ca55fb0bbf81323d87062db1f6d1c"


def _load_torrserver_utils():
    if "lib.utils.torrent.torrserver_utils" in sys.modules:
        return importlib.reload(sys.modules["lib.utils.torrent.torrserver_utils"])
    return importlib.import_module("lib.utils.torrent.torrserver_utils")


def _api_with_record():
    api = MagicMock()
    api._base_url = "http://127.0.0.1:5665"
    return api


class TestRemovingAsksFirst:
    def test_declining_keeps_the_torrent(self):
        utils = _load_torrserver_utils()
        api = _api_with_record()

        with patch.object(utils, "get_torrserver_api", return_value=api), patch.object(
            utils, "Dialog"
        ) as dialog, patch.object(utils, "refresh") as refresh, patch.object(
            utils, "translation", return_value="x"
        ):
            dialog.return_value.yesno.return_value = False
            utils.torrent_action({"info_hash": HASH, "action_str": "remove_torrent"})

        api.remove_torrent.assert_not_called()
        refresh.assert_not_called()

    def test_confirming_removes_the_torrent(self):
        utils = _load_torrserver_utils()
        api = _api_with_record()
        api.remove_torrent.return_value = MagicMock(status_code=200)

        with patch.object(utils, "get_torrserver_api", return_value=api), patch.object(
            utils, "Dialog"
        ) as dialog, patch.object(utils, "refresh"), patch.object(
            utils, "translation", return_value="x"
        ), patch.object(utils, "delete_display_metadata") as delete_meta:
            dialog.return_value.yesno.return_value = True
            utils.torrent_action({"info_hash": HASH, "action_str": "remove_torrent"})

        api.remove_torrent.assert_called_once_with(HASH)
        delete_meta.assert_called_once()
