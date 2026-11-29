import contextlib
import importlib.util
from pathlib import Path
from unittest.mock import MagicMock, patch

import xbmc


def _load_real_player_module(monkeypatch):
    """Load lib/player.py with a real xbmc.Player base class.

    tests/conftest.py mocks the whole xbmc module, which makes xbmc.Player a
    MagicMock. JacktookPLayer needs a real class as its base for this unit test.
    """

    class PlayerStub:
        pass

    monkeypatch.setattr(xbmc, "Player", PlayerStub)

    player_path = Path(__file__).resolve().parents[2] / "lib" / "player.py"
    spec = importlib.util.spec_from_file_location(
        "_jacktook_player_resolution_test",
        player_path,
    )

    if spec is None or spec.loader is None:
        raise RuntimeError("Unable to load lib/player.py")

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_player_callback_marks_failed_playback_resolution(monkeypatch):
    player_module = _load_real_player_module(monkeypatch)
    JacktookPLayer = player_module.JacktookPLayer

    player = object.__new__(JacktookPLayer)
    player._playback_error_detected = False

    JacktookPLayer.onPlayBackError(player)

    assert player._playback_error_detected is True


def test_source_select_clears_resolving_after_failed_resolution():
    from lib.gui.source_select import SourceSelect

    window = object.__new__(SourceSelect)
    window.resolved = False
    window._kodi_resolution_consumed = False
    window.item_information = {}
    window.setProperty = MagicMock()

    resolver = MagicMock()
    resolver.doModal.return_value = False

    with patch(
        "lib.gui.source_select.ResolverWindow",
        return_value=resolver,
    ):
        SourceSelect._resolve_item(
            window,
            selected_source=MagicMock(),
            pack_select=False,
        )

    assert window.resolved is False
    window.setProperty.assert_any_call("resolving", "true")
    window.setProperty.assert_any_call("resolving", "false")


def test_elementum_url_is_scoped_to_current_playback_session(monkeypatch):
    player_module = _load_real_player_module(monkeypatch)
    JacktookPLayer = player_module.JacktookPLayer

    player = object.__new__(JacktookPLayer)
    player.playback_session_id = "new-session"
    player.url = (
        "plugin://plugin.video.elementum/play"
        "?uri=magnet%3A%3Fxt%3Durn%3Abtih%3ATEST"
        "&type=tv"
        "&resolution_token=old-session"
    )
    player.data = {"url": player.url}

    JacktookPLayer._scope_resolution_signal(player)

    assert "resolution_token=new-session" in player.url
    assert "old-session" not in player.url
    assert player.data["url"] == player.url


def test_playback_failure_callback_keeps_parent_dialogs_open(monkeypatch):
    player_module = _load_real_player_module(monkeypatch)
    JacktookPLayer = player_module.JacktookPLayer

    player = object.__new__(JacktookPLayer)
    player.on_error = MagicMock()
    player.kill_dialog = MagicMock()
    player.stop = MagicMock()

    JacktookPLayer.handle_playback_failure(player)

    player.on_error.assert_called_once_with()
    player.kill_dialog.assert_not_called()
    player.stop.assert_called_once_with()


def test_playback_failure_without_callback_keeps_legacy_dialog_cleanup(monkeypatch):
    player_module = _load_real_player_module(monkeypatch)
    JacktookPLayer = player_module.JacktookPLayer

    player = object.__new__(JacktookPLayer)
    player.on_error = None
    player.kill_dialog = MagicMock()
    player.stop = MagicMock()

    JacktookPLayer.handle_playback_failure(player)

    player.kill_dialog.assert_called_once_with()
    player.stop.assert_called_once_with()


def test_elementum_scope_clears_only_current_session_signal(monkeypatch):
    player_module = _load_real_player_module(monkeypatch)
    JacktookPLayer = player_module.JacktookPLayer

    clear_property = MagicMock()
    monkeypatch.setattr(player_module, "clear_property", clear_property)

    player = object.__new__(JacktookPLayer)
    player.playback_session_id = "session-two"
    player.url = "plugin://plugin.video.elementum/play?uri=magnet%3A%3Fxt%3Durn%3Abtih%3ATEST"
    player.data = {"url": player.url}

    JacktookPLayer._scope_resolution_signal(player)

    clear_property.assert_called_once_with("plugin.video.elementum.resolution_status.session-two")


def test_source_select_backgrounds_do_not_fade_while_resolving():
    import re

    xml = (
        Path(__file__).resolve().parents[2]
        / "resources"
        / "skins"
        / "Default"
        / "1080i"
        / "source_select.xml"
    ).read_text()

    resolving_fades = re.findall(
        r'<animation[^>]*effect="fade"[^>]*'
        r'condition="String\.IsEqual'
        r'\(Window\(\)\.Property\(resolving\),true\)"'
        r"[^>]*>Conditional</animation>",
        xml,
    )

    assert resolving_fades == []


def test_source_select_retry_uses_explicit_playback_handoff():
    from lib.gui.source_select import SourceSelect

    window = object.__new__(SourceSelect)
    window.resolved = False
    window.item_information = {}
    window.setProperty = MagicMock()
    window._kodi_resolution_consumed = False

    first_resolver = MagicMock()
    first_resolver.doModal.return_value = False
    first_resolver.playback_resolution_attempted = True

    retry_resolver = MagicMock()
    retry_resolver.doModal.return_value = False
    retry_resolver.playback_resolution_attempted = True

    with patch(
        "lib.gui.source_select.ResolverWindow",
        side_effect=[first_resolver, retry_resolver],
    ) as resolver_class:
        SourceSelect._resolve_item(
            window,
            selected_source=MagicMock(),
            pack_select=False,
        )

        assert resolver_class.call_args_list[0].kwargs["direct_playback_handoff"] is False
        assert window._kodi_resolution_consumed is True

        SourceSelect._resolve_item(
            window,
            selected_source=MagicMock(),
            pack_select=False,
        )

        assert resolver_class.call_args_list[1].kwargs["direct_playback_handoff"] is True


def test_normal_playback_uses_pending_kodi_resolution(monkeypatch):
    player_module = _load_real_player_module(monkeypatch)
    JacktookPLayer = player_module.JacktookPLayer

    player = object.__new__(JacktookPLayer)
    player.url = "plugin://plugin.video.elementum/play?uri=test"
    player.data = {}
    player.play = MagicMock()
    player._check_volume = MagicMock(return_value=True)
    player._handle_trakt_scrobble = MagicMock()
    player._handle_simkl_scrobble = MagicMock()
    player.handle_subtitles = MagicMock()
    player.monitor = MagicMock()

    list_item = MagicMock()

    with patch.object(player_module, "setResolvedUrl") as set_resolved, patch.object(
        player_module, "get_addon_handle", return_value=7
    ):
        JacktookPLayer.play_video(player, list_item)

    set_resolved.assert_called_once_with(
        7,
        True,
        list_item,
    )
    player.play.assert_not_called()


def test_explicit_handoff_uses_player_play(monkeypatch):
    player_module = _load_real_player_module(monkeypatch)
    JacktookPLayer = player_module.JacktookPLayer

    player = object.__new__(JacktookPLayer)
    player.url = "plugin://plugin.video.elementum/play?uri=test"
    player.data = {"direct_playback_handoff": True}
    player.play = MagicMock()
    player._check_volume = MagicMock(return_value=True)
    player._handle_trakt_scrobble = MagicMock()
    player._handle_simkl_scrobble = MagicMock()
    player.handle_subtitles = MagicMock()
    player.monitor = MagicMock()

    list_item = MagicMock()

    with patch.object(player_module, "setResolvedUrl") as set_resolved:
        JacktookPLayer.play_video(player, list_item)

    set_resolved.assert_not_called()
    player.play.assert_called_once_with(player.url, list_item)


ELEMENTUM_STATUS_KEY = "plugin.video.elementum.resolution_status.session-one"


def _monitor_waiting_player(player_module, owns_session=True):
    player = object.__new__(player_module.JacktookPLayer)
    player.url = "plugin://plugin.video.elementum/play?uri=x"
    player._resolution_status_property = ELEMENTUM_STATUS_KEY
    player.data = {}
    player.playback_session_id = "session-one"
    player._playback_error_detected = False
    player._was_superseded = False
    player.pause_overlay_enabled = False
    player.pause_overlay = MagicMock()
    player.isPlayingVideo = MagicMock(return_value=False)
    player.kodi_monitor = MagicMock(abortRequested=MagicMock(return_value=False))
    player._owns_playback_session = MagicMock(return_value=owns_session)
    player.handle_playback_failure = MagicMock()
    player.notify_playback_never_started = MagicMock()
    player._release_playback_session = MagicMock()
    player.clear_playback_properties = MagicMock()
    player.handle_playback_stop = MagicMock()
    return player


def _stub_monitor_module(monkeypatch, player_module, status):
    props = {ELEMENTUM_STATUS_KEY: status}
    no_fallback = MagicMock(side_effect=lambda key: props.get(key))
    plain = MagicMock(return_value=None)
    cleared = MagicMock()
    monkeypatch.setattr(player_module, "get_property_no_fallback", no_fallback, raising=False)
    monkeypatch.setattr(player_module, "get_property", plain)
    monkeypatch.setattr(player_module, "clear_property", cleared)

    def _bounded_sleep(_ms):
        raise AssertionError("monitor kept waiting; failure signal was not honoured")

    monkeypatch.setattr(player_module, "sleep", _bounded_sleep)
    monkeypatch.setattr(player_module, "get_visibility", lambda _c: False)
    return no_fallback, plain, cleared


def test_monitor_polls_elementum_status_without_cache_fallback(monkeypatch):
    player_module = _load_real_player_module(monkeypatch)
    no_fallback, plain, _cleared = _stub_monitor_module(monkeypatch, player_module, "failed")
    player = _monitor_waiting_player(player_module)

    player_module.JacktookPLayer.monitor(player)

    no_fallback.assert_any_call(ELEMENTUM_STATUS_KEY)
    assert all(c.args[0] != ELEMENTUM_STATUS_KEY for c in plain.call_args_list)


def test_monitor_elementum_failure_handled_once_without_never_started(monkeypatch):
    player_module = _load_real_player_module(monkeypatch)
    _nf, _plain, cleared = _stub_monitor_module(monkeypatch, player_module, "failed")
    player = _monitor_waiting_player(player_module)
    # Even if the start timeout would be crossed, the failure must win.
    monkeypatch.setattr(player_module, "PLUGIN_START_FAILURE_TIMEOUT_MS", 0)

    player_module.JacktookPLayer.monitor(player)

    player.handle_playback_failure.assert_called_once_with()
    player.notify_playback_never_started.assert_not_called()
    cleared.assert_called_once_with(ELEMENTUM_STATUS_KEY)


def test_monitor_superseded_session_ignores_elementum_failure(monkeypatch):
    player_module = _load_real_player_module(monkeypatch)
    _nf, _plain, cleared = _stub_monitor_module(monkeypatch, player_module, "failed")
    player = _monitor_waiting_player(player_module, owns_session=False)

    player_module.JacktookPLayer.monitor(player)

    assert player._was_superseded is True
    player.handle_playback_failure.assert_not_called()
    player.notify_playback_never_started.assert_not_called()
    cleared.assert_not_called()


JACKTORR_STATUS_KEY = "plugin.video.jacktorr.resolution_status.session-one"


def _scope_url(monkeypatch, url, session="session-one"):
    player_module = _load_real_player_module(monkeypatch)
    cleared = MagicMock()
    monkeypatch.setattr(player_module, "clear_property", cleared)
    player = object.__new__(player_module.JacktookPLayer)
    player.playback_session_id = session
    player.url = url
    player.data = {"url": url}
    player_module.JacktookPLayer._scope_resolution_signal(player)
    return player, cleared


def test_jacktorr_play_magnet_url_gets_resolution_token(monkeypatch):
    player, cleared = _scope_url(
        monkeypatch,
        "plugin://plugin.video.jacktorr/play_magnet?magnet=magnet%3A%3Fxt%3Dabc"
        "&resolution_token=old-session",
    )

    assert "resolution_token=session-one" in player.url
    assert "old-session" not in player.url
    assert player.url.startswith("plugin://plugin.video.jacktorr/play_magnet?")
    assert player.data["url"] == player.url
    cleared.assert_called_once_with(JACKTORR_STATUS_KEY)


def test_jacktorr_play_url_gets_resolution_token(monkeypatch):
    player, cleared = _scope_url(
        monkeypatch,
        "plugin://plugin.video.jacktorr/play_url?url=http%3A%2F%2Fx%2Ft.torrent",
    )

    assert "resolution_token=session-one" in player.url
    assert player.data["url"] == player.url
    cleared.assert_called_once_with(JACKTORR_STATUS_KEY)


def test_unsupported_plugin_url_is_not_scoped_or_polled(monkeypatch):
    url = "plugin://plugin.video.torrest/play_magnet?magnet=magnet%3A%3Fxt%3Dabc"
    player, cleared = _scope_url(monkeypatch, url)

    assert player.url == url
    assert "resolution_token" not in player.url
    cleared.assert_not_called()

    player_module = _load_real_player_module(monkeypatch)
    no_fallback, _plain, _c = _stub_monitor_module(monkeypatch, player_module, "failed")
    waiting = _monitor_waiting_player(player_module)
    waiting.url = url
    waiting._resolution_status_property = player._resolution_status_property
    waiting.isPlayingVideo = MagicMock(side_effect=[False, True])
    waiting._plugin_start_failure_detected = MagicMock(return_value=False)
    waiting.kodi_monitor.waitForAbort = MagicMock(return_value=False)
    monkeypatch.setattr(player_module, "sleep", lambda _ms: None)
    with contextlib.suppress(Exception):  # post-start monitor internals are stubbed out
        player_module.JacktookPLayer.monitor(waiting)

    polled = [c.args[0] for c in no_fallback.call_args_list]
    assert not any("resolution_status" in str(k) for k in polled)
    waiting.handle_playback_failure.assert_not_called()


def test_monitor_jacktorr_failure_handled_once_without_never_started(monkeypatch):
    player_module = _load_real_player_module(monkeypatch)
    no_fallback, _plain, cleared = _stub_monitor_module(monkeypatch, player_module, None)
    props = {JACKTORR_STATUS_KEY: "failed"}
    no_fallback.side_effect = lambda key: props.get(key)
    player = _monitor_waiting_player(player_module)
    player.url = "plugin://plugin.video.jacktorr/play_magnet?magnet=x"
    player._resolution_status_property = JACKTORR_STATUS_KEY
    monkeypatch.setattr(player_module, "PLUGIN_START_FAILURE_TIMEOUT_MS", 0)

    player_module.JacktookPLayer.monitor(player)

    no_fallback.assert_any_call(JACKTORR_STATUS_KEY)
    player.handle_playback_failure.assert_called_once_with()
    player.notify_playback_never_started.assert_not_called()
    cleared.assert_called_once_with(JACKTORR_STATUS_KEY)
