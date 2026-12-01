"""S4: Jacktook recognizes both provider ids (Radar preferred, Burst fallback)."""

from unittest.mock import MagicMock, patch

import pytest

import lib.jacktook.provider_base as provider_base
import lib.jacktook.providers as providers
from lib.utils.kodi import utils

RADAR = "script.jacktook.radar"
BURST = "script.jacktook.burst"
OTHER = "script.jacktook.other"


def _installed(*addon_ids):
    """Patch System.HasAddon so only ``addon_ids`` are reported installed."""
    conds = {f"System.HasAddon({addon_id})" for addon_id in addon_ids}
    return patch.object(utils.xbmc, "getCondVisibility", side_effect=lambda c: c in conds)


# --- get_jacktook_provider_id -------------------------------------------------


@pytest.mark.parametrize(
    "installed, expected",
    [
        ((RADAR,), RADAR),
        ((BURST,), BURST),
        ((RADAR, BURST), RADAR),
        ((), BURST),
    ],
    ids=["radar-only", "burst-only", "both", "none"],
)
def test_get_jacktook_provider_id(installed, expected):
    with _installed(*installed):
        assert utils.get_jacktook_provider_id() == expected


@pytest.mark.parametrize(
    "installed, expected",
    [
        ([RADAR, OTHER], RADAR),
        ([BURST, OTHER], BURST),
        ([BURST, RADAR], RADAR),
        ([OTHER], BURST),
    ],
    ids=["radar-only", "burst-only", "both", "none"],
)
def test_get_jacktook_provider_id_from_installed_list(installed, expected):
    with patch.object(utils.xbmc, "getCondVisibility") as cond:
        assert utils.get_jacktook_provider_id(installed) == expected
    cond.assert_not_called()


# --- is_burst_addon -----------------------------------------------------------


@pytest.mark.parametrize(
    "installed, expected",
    [((RADAR,), True), ((BURST,), True), ((RADAR, BURST), True), ((), False)],
    ids=["radar-only", "burst-only", "both", "none"],
)
def test_is_burst_addon(installed, expected):
    with _installed(*installed):
        assert bool(utils.is_burst_addon()) is expected


# --- burst_addon_settings -----------------------------------------------------


@pytest.mark.parametrize(
    "installed, expected_id",
    [((RADAR,), RADAR), ((BURST,), BURST), ((RADAR, BURST), RADAR), ((), BURST)],
    ids=["radar-only", "burst-only", "both", "none"],
)
def test_burst_addon_settings_opens_active_provider(installed, expected_id):
    with _installed(*installed), patch.object(utils, "close_all_dialog"), patch.object(
        utils.xbmc, "executebuiltin"
    ) as builtin:
        utils.burst_addon_settings()
    builtin.assert_called_once_with(f"Addon.OpenSettings({expected_id})")


# --- _burst_supports_silent ---------------------------------------------------


@pytest.mark.parametrize(
    "installed, expected_id",
    [((RADAR,), RADAR), ((BURST,), BURST), ((RADAR, BURST), RADAR)],
    ids=["radar-only", "burst-only", "both"],
)
def test_supports_silent_checks_active_provider_version(installed, expected_id):
    addon = MagicMock()
    addon.getAddonInfo.return_value = "0.0.101"
    with _installed(*installed), patch.object(utils.xbmcaddon, "Addon", return_value=addon) as ctor:
        assert providers._burst_supports_silent() is True
    ctor.assert_called_once_with(expected_id)


def test_supports_silent_false_when_no_provider_installed():
    with _installed(), patch.object(utils.xbmcaddon, "Addon", side_effect=RuntimeError):
        assert providers._burst_supports_silent() is False


# --- get_providers ------------------------------------------------------------


def _addons(*ids):
    return [(addon_id, "xbmc.python.script") for addon_id in ids]


@pytest.mark.parametrize(
    "installed, expected",
    [
        ((RADAR, OTHER), [RADAR, OTHER]),
        ((BURST, OTHER), [BURST, OTHER]),
        ((BURST, RADAR, OTHER), [RADAR, OTHER]),
        ((OTHER,), [OTHER]),
    ],
    ids=["radar-only", "burst-only", "both-skips-legacy-stub", "none"],
)
def test_get_providers_uses_only_active_provider_id(installed, expected):
    with _installed(*installed), patch.object(
        provider_base, "get_installed_addons", return_value=_addons(*installed)
    ):
        assert provider_base.get_providers() == expected


# --- search routing -----------------------------------------------------------


def _search_sends(installed, silent=True):
    listener = MagicMock()
    listener.__enter__.return_value.data = {}
    with _installed(*installed), patch.object(
        provider_base, "get_installed_addons", return_value=_addons(*installed)
    ), patch.object(providers, "send_to_providers") as send, patch.object(
        providers, "ProviderListenerDialog", return_value=listener
    ) as dialog, patch.object(providers, "_burst_supports_silent", return_value=True) as sup:
        with pytest.raises(Exception, match="No results found"):
            providers.search("search_movie", "tt1", "Title", silent=silent)
    calls = {call.args[0][0]: call.kwargs for call in send.call_args_list}
    return calls, dialog.call_args.args[0], [c.args for c in sup.call_args_list]


def test_search_sends_silent_to_radar():
    calls, waited, silent_checks = _search_sends((RADAR, OTHER))
    assert calls[RADAR]["silent"] is True
    assert "silent" not in calls[OTHER]
    assert waited == [RADAR, OTHER]
    assert silent_checks == [(RADAR,)]


def test_search_with_both_installed_skips_burst_stub():
    calls, waited, silent_checks = _search_sends((BURST, RADAR, OTHER))
    assert set(calls) == {RADAR, OTHER}
    assert calls[RADAR]["silent"] is True
    assert waited == [RADAR, OTHER]
    assert silent_checks == [(RADAR,)]


def test_search_burst_only_preserved():
    calls, waited, silent_checks = _search_sends((BURST, OTHER))
    assert calls[BURST]["silent"] is True
    assert "silent" not in calls[OTHER]
    assert waited == [BURST, OTHER]
    assert silent_checks == [(BURST,)]


def test_search_without_any_provider_raises_no_providers():
    with _installed(), patch.object(provider_base, "get_installed_addons", return_value=[]):
        with pytest.raises(providers.NoProvidersError):
            providers.search("search", "q")
