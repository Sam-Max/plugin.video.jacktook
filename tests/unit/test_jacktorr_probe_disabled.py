from unittest.mock import patch

from lib.utils.kodi import utils as kodi_utils


class TestJackTorrProbe:
    def test_disabled_jacktorr_is_not_opened(self):
        def installed_but_disabled(expression):
            return expression == f"System.HasAddon({kodi_utils.JACKTORR_ADDON_ID})"

        with patch.object(
            kodi_utils.xbmc, "getCondVisibility", side_effect=installed_but_disabled
        ), patch.object(kodi_utils.xbmcaddon, "Addon") as addon_cls:
            assert kodi_utils._get_jacktorr_addon() is None

        addon_cls.assert_not_called()

    def test_enabled_jacktorr_is_returned(self):
        sentinel = object()

        with patch.object(kodi_utils.xbmc, "getCondVisibility", return_value=True) as visible, patch.object(
            kodi_utils.xbmcaddon, "Addon", return_value=sentinel
        ):
            assert kodi_utils._get_jacktorr_addon() is sentinel

        visible.assert_called_once_with("System.AddonIsEnabled(plugin.video.jacktorr)")
