import importlib
import sys
from unittest.mock import patch


def _load_navigation():
    if "lib.navigation" in sys.modules:
        return importlib.reload(sys.modules["lib.navigation"])
    return importlib.import_module("lib.navigation")


class TestSearchMenuIsNotCached:
    def test_recent_searches_refresh_without_a_restart(self):
        nav = _load_navigation()

        with patch.object(nav, "end_of_directory") as end_of_directory, patch.object(
            nav, "cache"
        ) as cache, patch.object(nav, "add_directory_items_batch"), patch.object(
            nav, "apply_section_view"
        ), patch.object(nav, "set_pluging_category"):
            cache.get_list.return_value = []
            nav.search_menu({})

        end_of_directory.assert_called_once_with(cache=False)
