from unittest.mock import MagicMock, patch

from lib.utils.kodi import utils as kodi_utils


def test_batch_registers_rating_label2_sort_method():
    items = [("plugin://x", MagicMock(), True)]
    with patch.object(kodi_utils, "addSortMethod") as add_sort, patch.object(
        kodi_utils, "addDirectoryItems"
    ), patch("lib.api.imdb.ratings.apply_imdb_ratings"), patch(
        "lib.utils.simkl_indicators.apply_simkl_indicators"
    ):
        kodi_utils.add_directory_items_batch(items)

    add_sort.assert_called_once_with(
        kodi_utils.get_addon_handle(),
        kodi_utils.SORT_METHOD_UNSORTED,
        labelMask="%L",
        label2Mask="%R",
    )


def test_empty_batch_registers_no_sort_method():
    with patch.object(kodi_utils, "addSortMethod") as add_sort:
        kodi_utils.add_directory_items_batch([])

    add_sort.assert_not_called()
