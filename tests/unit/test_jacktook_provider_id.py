from unittest.mock import Mock, patch

import pytest

from lib.jacktook import provider_base
from lib.jacktook import utils as provider_utils
from lib.utils.kodi import utils

RADAR = "script.jacktook.radar"
BURST = "script.jacktook.burst"
OTHER = "script.jacktook.other"


@pytest.mark.parametrize("installed", [(RADAR,), (BURST,), (RADAR, BURST), ()])
def test_settings_shortcut_always_opens_radar(installed, monkeypatch):
    conditions = {f"System.HasAddon({addon_id})" for addon_id in installed}
    close, builtin = Mock(), Mock()
    monkeypatch.setattr(utils.xbmc, "getCondVisibility", lambda condition: condition in conditions)
    monkeypatch.setattr(utils, "close_all_dialog", close)
    monkeypatch.setattr(utils.xbmc, "executebuiltin", builtin)

    utils.burst_addon_settings()

    close.assert_called_once_with()
    builtin.assert_called_once_with(f"Addon.OpenSettings({RADAR})")


def test_historical_burst_addon_id_remains_importable():
    assert provider_utils.JACKTOOK_BURST_ADOON_ID == utils.JACKTOOK_BURST_ADOON_ID == BURST


def test_legacy_discovery_only_returns_unrelated_jacktook_providers():
    addons = [
        (addon_id, "xbmc.python.script")
        for addon_id in (OTHER, RADAR, BURST, "script.unrelated", "script.jacktook.another")
    ]
    with patch.object(provider_base, "get_installed_addons", return_value=addons):
        assert provider_base.get_providers() == [OTHER, "script.jacktook.another"]
