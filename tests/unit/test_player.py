import importlib
import re
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, call

import pytest
import requests

PLAYER_PATH = Path(__file__).resolve().parents[2] / "lib" / "player.py"


@pytest.fixture(autouse=True)
def _restore_kodi_player_stub():
    original_player = sys.modules["xbmc"].Player
    original_player_class = getattr(sys.modules.get("lib.player"), "JacktookPLayer", None)
    yield
    sys.modules["xbmc"].Player = original_player
    if "lib.player" in sys.modules and original_player_class is not None:
        sys.modules["lib.player"].JacktookPLayer = original_player_class


def test_monitor_finally_uses_non_destructive_cleanup():
    source = PLAYER_PATH.read_text()
    monitor_match = re.search(
        r"def monitor\(self\):(?P<body>.*?)def handle_subtitles", source, re.S
    )

    assert monitor_match is not None

    monitor_body = monitor_match.group("body")
    finally_match = re.search(r"finally:\n(?P<body>(?:\s+.*\n)+)", monitor_body)

    assert finally_match is not None

    finally_body = finally_match.group("body")
    assert "self.cancel_playback()" not in finally_body


def test_cancel_playback_signals_kodi_and_stops_player():
    source = PLAYER_PATH.read_text()
    cancel_match = re.search(
        r"def cancel_playback\(self\):(?P<body>.*?)def _cleanup_playback_session",
        source,
        re.S,
    )

    assert cancel_match is not None

    cancel_body = cancel_match.group("body")
    assert "self._cleanup_playback_session()" in cancel_body
    # Must signal Kodi to avoid spinners (setResolvedUrl with False)
    assert "setResolvedUrl(get_addon_handle(), False, ListItem(offscreen=True))" in cancel_body
    # Must actually stop playback started by Player.play()
    assert "self.stop()" in cancel_body


@pytest.mark.parametrize("url", ["http://stream", "https://stream", "file:///video.mkv"])
def test_play_video_resolves_direct_url_without_a_second_launch(monkeypatch, url):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.url = url
    test_player.play = MagicMock()
    test_player.monitor = MagicMock()
    test_player.cancel_playback = MagicMock()
    test_player._check_volume = MagicMock(return_value=True)
    test_player._handle_trakt_scrobble = MagicMock()
    test_player.handle_subtitles = MagicMock()
    list_item = MagicMock()
    set_resolved_url = MagicMock()
    monkeypatch.setattr(player_module, "setResolvedUrl", set_resolved_url)

    events = []
    list_item.setPath.side_effect = lambda path: events.append(("setPath", path))
    set_resolved_url.side_effect = lambda *_args, **_kwargs: events.append("setResolvedUrl")

    test_player.play_video(list_item)

    assert events == [("setPath", url), "setResolvedUrl"]
    set_resolved_url.assert_called_once_with(player_module.get_addon_handle(), True, list_item)
    test_player.play.assert_not_called()
    test_player.monitor.assert_called_once_with()


def test_failed_trakt_scrobble_keeps_direct_playback(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.url = "http://stream"
    test_player.play = MagicMock()
    test_player.monitor = MagicMock()
    test_player.cancel_playback = MagicMock()
    test_player._check_volume = MagicMock(return_value=True)
    test_player.handle_subtitles = MagicMock()
    trakt_api = MagicMock()
    trakt_api.return_value.scrobble.trakt_get_last_tracked_position.return_value = 0
    trakt_api.return_value.scrobble.trakt_start_scrobble.side_effect = RuntimeError("network down")
    monkeypatch.setattr(player_module, "is_trakt_auth", lambda: True)
    monkeypatch.setattr(player_module, "get_setting", lambda _key: True)
    monkeypatch.setattr(player_module, "TraktAPI", trakt_api)
    monkeypatch.setattr(player_module, "kodilog", MagicMock())
    list_item = MagicMock()

    test_player.play_video(list_item)

    test_player.play.assert_not_called()
    test_player.monitor.assert_called_once_with()
    test_player.cancel_playback.assert_not_called()
    assert any(
        "start scrobble failed; continuing playback" in str(call)
        for call in player_module.kodilog.call_args_list
    )


def test_play_video_keeps_plugin_url_on_resolved_url_path(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.url = "plugin://plugin.video.example/play"
    test_player.play = MagicMock()
    test_player.monitor = MagicMock()
    test_player.cancel_playback = MagicMock()
    test_player._check_volume = MagicMock(return_value=True)
    test_player._handle_trakt_scrobble = MagicMock()
    test_player.handle_subtitles = MagicMock()
    list_item = MagicMock()
    set_resolved_url = MagicMock()
    monkeypatch.setattr(player_module, "setResolvedUrl", set_resolved_url)

    test_player.play_video(list_item)

    list_item.setPath.assert_not_called()
    set_resolved_url.assert_called_once_with(player_module.get_addon_handle(), True, list_item)
    test_player.play.assert_not_called()
    test_player.monitor.assert_called_once_with()


def test_failed_trakt_metadata_setup_does_not_abort_tracking_setup(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    trakt_lists = MagicMock()
    trakt_lists.return_value.make_trakt_slug.side_effect = RuntimeError("network down")
    monkeypatch.setattr(player_module, "TraktLists", trakt_lists)
    monkeypatch.setattr(player_module, "kodilog", MagicMock())
    monkeypatch.setattr(player_module, "set_property", MagicMock())

    test_player.add_external_trakt_scrolling()

    player_module.set_property.assert_not_called()
    assert any(
        "metadata setup failed; continuing playback" in str(call)
        for call in player_module.kodilog.call_args_list
    )


def test_live_tv_skips_authenticated_trakt_scrobbling_and_resume(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.data["is_live_tv"] = True
    test_player._is_trakt_scrobble_active = False
    trakt_api = MagicMock()
    monkeypatch.setattr(player_module, "is_trakt_auth", lambda: True)
    monkeypatch.setattr(player_module, "get_setting", lambda _key: True)
    monkeypatch.setattr(player_module, "TraktAPI", trakt_api)
    monkeypatch.setattr(player_module, "set_watched_file", MagicMock())
    monkeypatch.setattr(player_module, "set_property", MagicMock())

    test_player._handle_trakt_scrobble(MagicMock())
    test_player.add_external_trakt_scrolling()
    test_player.mark_watched(test_player.data)
    test_player.handle_playback_stop()

    trakt_api.assert_not_called()
    player_module.set_property.assert_not_called()
    player_module.set_watched_file.assert_not_called()
    assert test_player._is_trakt_scrobble_active is False


@pytest.mark.parametrize(
    "ids",
    (
        {"tmdb_id": "", "original_id": "ustv-1234"},
        {"tmdb_id": "ustv-1234"},
        {"original_id": "opaque-addon-id"},
        None,
    ),
)
def test_opaque_or_blank_ids_skip_trakt_tracking_without_live_tv_inference(monkeypatch, ids):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.data["ids"] = ids
    trakt_api = MagicMock()
    monkeypatch.setattr(player_module, "is_trakt_auth", lambda: True)
    monkeypatch.setattr(player_module, "get_setting", lambda _key: True)
    monkeypatch.setattr(player_module, "TraktAPI", trakt_api)

    test_player._handle_trakt_scrobble(MagicMock())

    assert test_player._is_live_tv() is False
    assert test_player._is_trakt_tracking_excluded() is True
    trakt_api.assert_not_called()


def test_informational_placeholder_skips_trakt_scrobbling_resume_and_history(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.data["is_informational_placeholder"] = True
    test_player._is_trakt_scrobble_active = False
    trakt_api = MagicMock()
    monkeypatch.setattr(player_module, "is_trakt_auth", lambda: True)
    monkeypatch.setattr(player_module, "get_setting", lambda _key: True)
    monkeypatch.setattr(player_module, "TraktAPI", trakt_api)
    monkeypatch.setattr(player_module, "set_watched_file", MagicMock())
    monkeypatch.setattr(player_module, "set_property", MagicMock())

    test_player._handle_trakt_scrobble(MagicMock())
    test_player.add_external_trakt_scrolling()
    test_player.mark_watched(test_player.data)
    test_player.handle_playback_stop()

    trakt_api.assert_not_called()
    player_module.set_property.assert_not_called()
    player_module.set_watched_file.assert_not_called()
    assert test_player._is_trakt_scrobble_active is False


@pytest.mark.parametrize(("progress", "expected_calls"), [(89.9, 0), (90, 1)])
def test_yamtrack_sync_uses_90_percent_boundary(monkeypatch, progress, expected_calls):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.data["progress"] = progress
    test_player._yamtrack_stop_attempted = False
    send = MagicMock()
    monkeypatch.setattr("lib.clients.yamtrack.send_watched_state", send)

    test_player._sync_yamtrack_watched()

    assert send.call_count == expected_calls


def test_yamtrack_sync_attempts_only_once_per_playback(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.data["progress"] = 100
    test_player._yamtrack_stop_attempted = False
    send = MagicMock(return_value=False)
    monkeypatch.setattr("lib.clients.yamtrack.send_watched_state", send)

    test_player._sync_yamtrack_watched()
    test_player._sync_yamtrack_watched()

    send.assert_called_once_with(test_player.data)


@pytest.mark.parametrize("flag", ["is_live_tv", "is_informational_placeholder"])
def test_yamtrack_sync_skips_live_and_placeholder(monkeypatch, flag):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.data.update({"progress": 100, flag: True})
    test_player._yamtrack_stop_attempted = False
    send = MagicMock()
    monkeypatch.setattr("lib.clients.yamtrack.send_watched_state", send)

    test_player._sync_yamtrack_watched()

    send.assert_not_called()


def test_yamtrack_failure_does_not_break_trakt_or_local_cleanup(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.data["progress"] = 100
    test_player._yamtrack_stop_attempted = False
    test_player._is_trakt_scrobble_active = True
    send = MagicMock(side_effect=RuntimeError("secret webhook URL"))
    trakt_api = MagicMock()
    monkeypatch.setattr("lib.clients.yamtrack.send_watched_state", send)
    monkeypatch.setattr(player_module, "TraktAPI", trakt_api)
    monkeypatch.setattr(player_module, "is_trakt_auth", lambda: True)
    monkeypatch.setattr(player_module, "get_setting", lambda _key: True)
    monkeypatch.setattr(player_module, "set_watched_file", MagicMock())
    monkeypatch.setattr(player_module, "close_busy_dialog", MagicMock())
    monkeypatch.setattr(player_module, "clear_property", MagicMock())
    log = MagicMock()
    monkeypatch.setattr(player_module, "kodilog", log)

    test_player.handle_playback_stop()

    trakt_api.return_value.scrobble.trakt_stop_scrobble.assert_called_once_with(test_player.data)
    player_module.set_watched_file.assert_called_once_with(test_player.data)
    assert "secret webhook URL" not in " ".join(str(item) for item in log.call_args_list)


def test_duplicate_trakt_stop_conflict_does_not_interrupt_player_cleanup(monkeypatch):
    import lib.api.trakt.trakt as trakt_module

    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.data["progress"] = 100
    test_player._is_trakt_scrobble_active = True
    scrobble = trakt_module.TraktScrobble()
    duplicate = MagicMock(status_code=409, headers={}, text="duplicate")
    duplicate.raise_for_status.side_effect = requests.HTTPError(response=duplicate)
    scrobble._send_request = MagicMock(return_value=duplicate)
    notification = MagicMock()

    monkeypatch.setattr(player_module, "TraktAPI", lambda: SimpleNamespace(scrobble=scrobble))
    monkeypatch.setattr(player_module, "is_trakt_auth", lambda: True)
    monkeypatch.setattr(player_module, "get_setting", lambda _key: True)
    monkeypatch.setattr(player_module, "set_watched_file", MagicMock())
    monkeypatch.setattr(player_module, "close_busy_dialog", MagicMock())
    monkeypatch.setattr(player_module, "clear_property", MagicMock())
    monkeypatch.setattr(test_player, "_sync_yamtrack_watched", MagicMock())
    monkeypatch.setattr(trakt_module, "trakt_client", lambda: "client-id")
    monkeypatch.setattr(
        trakt_module,
        "get_property",
        lambda key: "access-token" if key == "trakt_token" else "",
    )
    monkeypatch.setattr(trakt_module, "notification", notification)

    test_player.handle_playback_stop()

    notification.assert_not_called()
    player_module.set_watched_file.assert_called_once_with(test_player.data)
    player_module.close_busy_dialog.assert_called_once_with()
    assert test_player._is_trakt_scrobble_active is False


def test_non_live_tv_keeps_authenticated_trakt_scrobbling(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player._is_trakt_scrobble_active = False
    trakt_api = MagicMock()
    trakt_api.return_value.scrobble.trakt_get_last_tracked_position.return_value = 25
    monkeypatch.setattr(player_module, "is_trakt_auth", lambda: True)
    monkeypatch.setattr(player_module, "get_setting", lambda _key: True)
    monkeypatch.setattr(player_module, "TraktAPI", trakt_api)
    list_item = MagicMock()

    test_player._handle_trakt_scrobble(list_item)

    trakt_api.return_value.scrobble.trakt_get_last_tracked_position.assert_called_once_with(
        test_player.data
    )
    trakt_api.return_value.scrobble.trakt_start_scrobble.assert_called_once_with(test_player.data)
    list_item.setProperty.assert_called_once_with("StartPercent", "25")
    assert test_player._is_trakt_scrobble_active is True


def test_valid_movie_keeps_authenticated_trakt_scrobbling(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.data = {"mode": "movies", "ids": {"tmdb_id": "123"}}
    trakt_api = MagicMock()
    trakt_api.return_value.scrobble.trakt_get_last_tracked_position.return_value = 0
    monkeypatch.setattr(player_module, "is_trakt_auth", lambda: True)
    monkeypatch.setattr(player_module, "get_setting", lambda _key: True)
    monkeypatch.setattr(player_module, "TraktAPI", trakt_api)

    test_player._handle_trakt_scrobble(MagicMock())

    trakt_api.return_value.scrobble.trakt_get_last_tracked_position.assert_called_once_with(
        test_player.data
    )
    trakt_api.return_value.scrobble.trakt_start_scrobble.assert_called_once_with(test_player.data)
    assert test_player._is_trakt_scrobble_active is True


def test_simkl_scrobbling_queues_start_pause_resume_and_stop(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player._is_simkl_scrobble_active = False
    test_player._is_trakt_scrobble_active = False
    test_player._playback_was_paused = False
    queued = MagicMock(return_value=True)
    monkeypatch.setattr(player_module, "is_simkl_scrobbling_enabled", lambda: True)
    monkeypatch.setattr(test_player, "_queue_simkl_scrobble", queued)

    test_player._handle_simkl_scrobble()
    monkeypatch.setattr(player_module, "get_visibility", lambda _condition: True)
    test_player.handle_trakt_pause_resume()
    monkeypatch.setattr(player_module, "get_visibility", lambda _condition: False)
    test_player.handle_trakt_pause_resume()
    monkeypatch.setattr(test_player, "_sync_yamtrack_watched", MagicMock())
    monkeypatch.setattr(player_module, "set_watched_file", MagicMock())
    monkeypatch.setattr(player_module, "close_busy_dialog", MagicMock())
    monkeypatch.setattr(player_module, "clear_property", MagicMock())
    test_player.handle_playback_stop()

    assert [item.args[0] for item in queued.call_args_list] == ["start", "pause", "start", "stop"]
    assert test_player._is_simkl_scrobble_active is False


def test_nuvio_progress_sync_is_queued_only_from_playback_stop(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.data.update({"current_time": 30, "total_time": 60})
    test_player._is_trakt_scrobble_active = False
    test_player._is_simkl_scrobble_active = False
    queued = MagicMock()
    monkeypatch.setattr(test_player, "_sync_yamtrack_watched", MagicMock())
    monkeypatch.setattr(test_player, "_queue_nuvio_progress_sync", queued)
    monkeypatch.setattr(player_module, "set_watched_file", MagicMock())
    monkeypatch.setattr(player_module, "close_busy_dialog", MagicMock())
    monkeypatch.setattr(player_module, "clear_property", MagicMock())

    test_player.handle_playback_stop()

    queued.assert_called_once_with()


def test_nuvio_progress_sync_uses_a_daemon_worker_and_snapshot(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.data.update({"current_time": 30, "total_time": 60})
    thread = MagicMock()
    monkeypatch.setattr(player_module, "is_nuvio_progress_sync_enabled", lambda: True)
    monkeypatch.setattr(player_module, "Thread", MagicMock(return_value=thread))

    test_player._queue_nuvio_progress_sync()

    snapshot = player_module.Thread.call_args.kwargs["args"][0]
    assert snapshot == test_player.data
    assert snapshot is not test_player.data
    assert snapshot["ids"] is not test_player.data["ids"]
    assert thread.daemon is True
    thread.start.assert_called_once_with()


@pytest.mark.parametrize(
    "data",
    [
        {
            "mode": "tv",
            "ids": {"tmdb_id": "opaque-id"},
            "tv_data": {"season": 1, "episode": 2},
        },
        {
            "mode": "tv",
            "ids": {"tmdb_id": 123},
            "tv_data": {"season": 1, "episode": 2},
            "is_live_tv": True,
        },
        {
            "mode": "tv",
            "ids": {"tmdb_id": 123},
            "tv_data": {"season": 1, "episode": 2},
            "is_informational_placeholder": True,
        },
    ],
)
def test_simkl_skips_noncanonical_live_and_placeholder_items(monkeypatch, data):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.data = data
    test_player._is_simkl_scrobble_active = False
    queued = MagicMock()
    monkeypatch.setattr(player_module, "is_simkl_scrobbling_enabled", lambda: True)
    monkeypatch.setattr(test_player, "_queue_simkl_scrobble", queued)

    test_player._handle_simkl_scrobble()

    queued.assert_not_called()
    assert test_player._is_simkl_scrobble_active is False


def test_simkl_tracks_season_zero_special_without_relaxing_trakt(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module, season=0, episode=1)
    test_player._is_simkl_scrobble_active = False
    queued = MagicMock(return_value=True)
    monkeypatch.setattr(player_module, "is_simkl_scrobbling_enabled", lambda: True)
    monkeypatch.setattr(test_player, "_queue_simkl_scrobble", queued)

    test_player._handle_simkl_scrobble()

    queued.assert_called_once_with("start")
    assert test_player._is_simkl_scrobble_active is True
    assert test_player._is_trakt_tracking_excluded() is True


def test_simkl_worker_failure_is_contained(monkeypatch):
    player_module = _player_module(monkeypatch)
    simkl = MagicMock(side_effect=RuntimeError("network down"))
    log = MagicMock()
    monkeypatch.setattr(player_module, "SimklClient", simkl)
    monkeypatch.setattr(player_module, "kodilog", log)

    player_module.JacktookPLayer._send_simkl_scrobble("start", {"progress": 0})

    assert any("continuing playback" in str(item) for item in log.call_args_list)


def test_simkl_resume_seeks_once_after_playback_is_ready(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.data.update({"simkl_resume_progress": 25, "simkl_session_id": 9})
    test_player._simkl_resume_applied = False
    test_player.getTotalTime = MagicMock(return_value=200)
    test_player.seekTime = MagicMock()

    test_player._apply_simkl_resume()
    test_player._apply_simkl_resume()

    test_player.seekTime.assert_called_once_with(50)


def test_simkl_completed_resume_deletes_only_after_observed_terminal_progress(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.data.update({"simkl_session_id": 9, "progress": 95})
    test_player._simkl_resume_playback_observed = True
    test_player._simkl_playback_delete_attempted = False
    thread = MagicMock()
    monkeypatch.setattr(player_module, "Thread", MagicMock(return_value=thread))

    test_player._delete_completed_simkl_playback()

    player_module.Thread.assert_called_once_with(
        target=test_player._delete_simkl_playback, args=(9,)
    )
    assert thread.daemon is True
    thread.start.assert_called_once_with()


def test_simkl_failed_resume_attempt_does_not_delete_remote_session(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.data.update({"simkl_session_id": 9, "progress": 95})
    test_player._simkl_resume_playback_observed = False
    test_player._simkl_playback_delete_attempted = False
    thread = MagicMock()
    monkeypatch.setattr(player_module, "Thread", thread)

    test_player._delete_completed_simkl_playback()

    thread.assert_not_called()


def test_trakt_resume_seeks_once_after_playback_is_ready(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.data.update({"trakt_resume_progress": 25, "trakt_playback_id": 9})
    test_player._trakt_resume_applied = False
    test_player.getTotalTime = MagicMock(return_value=200)
    test_player.seekTime = MagicMock()

    test_player._apply_trakt_resume()
    test_player._apply_trakt_resume()

    test_player.seekTime.assert_called_once_with(50)


def test_trakt_completed_resume_deletes_only_after_observed_terminal_progress(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.data.update({"trakt_playback_id": 9, "progress": 80})
    test_player._trakt_resume_playback_observed = True
    test_player._trakt_playback_delete_attempted = False
    thread = MagicMock()
    monkeypatch.setattr(player_module, "Thread", MagicMock(return_value=thread))

    test_player._delete_completed_trakt_playback()

    player_module.Thread.assert_called_once_with(
        target=test_player._delete_trakt_playback, args=(9,)
    )
    assert thread.daemon is True
    thread.start.assert_called_once_with()


def test_trakt_failed_resume_attempt_does_not_delete_remote_session(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.data.update({"trakt_playback_id": 9, "progress": 80})
    test_player._trakt_resume_playback_observed = False
    test_player._trakt_playback_delete_attempted = False
    thread = MagicMock()
    monkeypatch.setattr(player_module, "Thread", thread)

    test_player._delete_completed_trakt_playback()

    thread.assert_not_called()


def test_run_does_not_add_next_episode_to_kodi_playlist():
    source = PLAYER_PATH.read_text()
    run_match = re.search(
        r"def run\(self, data=None\):(?P<body>.*?)def _drain_nextep_queue", source, re.S
    )

    assert run_match is not None

    run_body = run_match.group("body")
    assert "self.build_playlist()" not in run_body


def _episode(number, name="Episode", air_date="2020-01-01"):
    return SimpleNamespace(episode_number=number, name=name, air_date=air_date)


def _player_module(monkeypatch):
    class FakeXbmcPlayer:
        pass

    monkeypatch.setattr(sys.modules["xbmc"], "Player", FakeXbmcPlayer)
    from lib import player as player_module

    return importlib.reload(player_module)


def _player_for_episode(player_module, season=1, episode=1):
    JacktookPLayer = player_module.JacktookPLayer

    player = JacktookPLayer.__new__(JacktookPLayer)
    player.data = {
        "mode": "tv",
        "title": "Test Show",
        "ids": {"tmdb_id": 123, "imdb_id": "tt123"},
        "tv_data": {"season": season, "episode": episode},
    }
    return player


def _player_instance(monkeypatch):
    JacktookPLayer = _player_module(monkeypatch).JacktookPLayer
    player = object.__new__(JacktookPLayer)
    player.data = {
        "mode": "tv",
        "title": "Show",
        "ids": {"tmdb_id": "123"},
        "tv_data": {"season": 1, "episode": 1},
    }
    player.playnext = MagicMock()
    player.play = MagicMock()
    player.run = MagicMock()
    player.PLAYLIST = MagicMock()
    return player


class FakeThread:
    def __init__(self, *args, **kwargs):
        self.target = kwargs.get("target")
        self.args = kwargs.get("args", ())
        self.daemon = False

    def start(self):
        pass


def test_get_next_episode_data_same_season(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module, season=1, episode=1)
    details = SimpleNamespace(number_of_seasons=1)
    season_details = SimpleNamespace(episodes=[_episode(1, "Pilot"), _episode(2, "Second")])

    def fake_tmdb_get(path, params=None):
        if path == "tv_details":
            return details
        if path == "season_details":
            return season_details
        return None

    monkeypatch.setattr(player_module, "tmdb_get", fake_tmdb_get)

    assert test_player._get_next_episode_data() == {
        "name": "Second",
        "episode": 2,
        "season": 1,
    }


def test_get_next_episode_data_season_boundary(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module, season=1, episode=10)
    details = SimpleNamespace(number_of_seasons=2)
    season_one = SimpleNamespace(episodes=[_episode(number) for number in range(1, 11)])
    season_two = SimpleNamespace(episodes=[_episode(1, "Season Two Premiere")])

    def fake_tmdb_get(path, params=None):
        if path == "tv_details":
            return details
        if path == "season_details" and params["season"] == 1:
            return season_one
        if path == "season_details" and params["season"] == 2:
            return season_two
        return None

    monkeypatch.setattr(player_module, "tmdb_get", fake_tmdb_get)

    assert test_player._get_next_episode_data() == {
        "name": "Season Two Premiere",
        "episode": 1,
        "season": 2,
    }


def test_get_next_episode_data_accepts_string_season_episode(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module, season="1", episode="1")
    details = SimpleNamespace(number_of_seasons=1)
    season_details = SimpleNamespace(episodes=[_episode(1, "Pilot"), _episode(2, "Second")])

    def fake_tmdb_get(path, params=None):
        if path == "tv_details":
            return details
        if path == "season_details":
            assert params["season"] == 1
            return season_details
        return None

    monkeypatch.setattr(player_module, "tmdb_get", fake_tmdb_get)

    assert test_player._get_next_episode_data() == {
        "name": "Second",
        "episode": 2,
        "season": 1,
    }


def _make_fake_date(fixed_today):
    """Create a fake date module with a fixed today() for deterministic testing."""

    class FakeDate(date):
        @classmethod
        def today(cls):
            return fixed_today

    # Replace date's __new__ to return FakeDate instances for specific dates
    # while keeping date() construction working normally
    original_new = date.__new__

    class PatchedDate(FakeDate):
        def __new__(cls, year, month, day):
            return original_new(cls, year, month, day)

    return PatchedDate


def test_get_next_episode_data_future_air_date_returns_none(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module, season=1, episode=1)
    details = SimpleNamespace(number_of_seasons=1)
    season_details = SimpleNamespace(
        episodes=[_episode(1, "Pilot"), _episode(2, "Future", "2999-01-01")]
    )

    def fake_tmdb_get(path, params=None):
        if path == "tv_details":
            return details
        if path == "season_details":
            return season_details
        return None

    monkeypatch.setattr(player_module, "tmdb_get", fake_tmdb_get)
    monkeypatch.setattr(player_module, "date", _make_fake_date(date(2020, 6, 15)))

    assert test_player._get_next_episode_data() is None


def test_get_next_episode_data_past_air_date_returns_episode(monkeypatch):
    """Task 2.6: Past air date returns episode with mocked today()."""
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module, season=1, episode=1)
    details = SimpleNamespace(number_of_seasons=1)
    season_details = SimpleNamespace(
        episodes=[_episode(1, "Pilot", "2020-01-01"), _episode(2, "Aired", "2020-01-15")]
    )

    def fake_tmdb_get(path, params=None):
        if path == "tv_details":
            return details
        if path == "season_details":
            return season_details
        return None

    monkeypatch.setattr(player_module, "tmdb_get", fake_tmdb_get)
    monkeypatch.setattr(player_module, "date", _make_fake_date(date(2020, 6, 15)))

    assert test_player._get_next_episode_data() == {
        "name": "Aired",
        "episode": 2,
        "season": 1,
    }


def test_queue_from_autoscrape_cache_missing_id_returns_false(monkeypatch):
    """Missing id_value returns False early."""
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    ids = {}
    next_tv_data = {"season": 1, "episode": 2}

    result = test_player._queue_from_autoscrape_cache(next_tv_data, ids)

    assert result is False


def test_queue_from_autoscrape_cache_cache_miss_returns_false(monkeypatch):
    """Cache miss returns False."""
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    ids = {"tmdb_id": 123}
    next_tv_data = {"season": 1, "episode": 2}

    monkeypatch.setattr(player_module.cache, "get", lambda key: None)

    result = test_player._queue_from_autoscrape_cache(next_tv_data, ids)

    assert result is False


def test_queue_from_autoscrape_cache_cache_hit_autoplay_enabled(monkeypatch):
    """Cache hit with autoplay enabled: queues data, stops player, returns True."""
    player_module = _player_module(monkeypatch)
    player_module.JacktookPLayer._nextep_queue.clear()
    test_player = _player_for_episode(player_module)
    ids = {"tmdb_id": 123}
    next_tv_data = {"season": 1, "episode": 2}
    cached_data = {"url": "http://cached", "title": "Cached Ep"}
    test_player.stop = MagicMock()

    monkeypatch.setattr(player_module.cache, "get", lambda key: cached_data)
    monkeypatch.setattr("lib.utils.kodi.settings.auto_play_enabled", lambda: True)
    clear_mock = MagicMock()
    monkeypatch.setattr(player_module, "clear_property", clear_mock)

    result = test_player._queue_from_autoscrape_cache(next_tv_data, ids)

    assert result is True
    assert len(player_module.JacktookPLayer._nextep_queue) == 1
    entry = player_module.JacktookPLayer._nextep_queue[0]
    assert entry["data"]["autoplay"] is True
    assert entry["data"]["playnext_context"] is True
    test_player.stop.assert_called_once_with()
    clear_mock.assert_called_once_with("jacktook_next_dialog_action")
    player_module.JacktookPLayer._nextep_queue.clear()


def test_queue_from_autoscrape_cache_cache_hit_autoplay_disabled(monkeypatch):
    """Cache hit with autoplay disabled: queues with results, stops player, returns True."""
    player_module = _player_module(monkeypatch)
    player_module.JacktookPLayer._nextep_queue.clear()
    test_player = _player_for_episode(player_module)
    ids = {"tmdb_id": 123}
    next_tv_data = {"season": 1, "episode": 2}
    cached_data = {"url": "http://cached", "title": "Cached Ep"}
    test_player.stop = MagicMock()

    monkeypatch.setattr(player_module.cache, "get", lambda key: cached_data)
    monkeypatch.setattr("lib.utils.kodi.settings.auto_play_enabled", lambda: False)
    clear_mock = MagicMock()
    monkeypatch.setattr(player_module, "clear_property", clear_mock)

    result = test_player._queue_from_autoscrape_cache(next_tv_data, ids)

    assert result is True
    assert len(player_module.JacktookPLayer._nextep_queue) == 1
    test_player.stop.assert_called_once_with()
    clear_mock.assert_called_once_with("jacktook_next_dialog_action")
    player_module.JacktookPLayer._nextep_queue.clear()


def test_drain_nextep_queue_clears_empty_queue(monkeypatch):
    """Empty queue is handled without error."""
    player_module = _player_module(monkeypatch)
    player_module.JacktookPLayer._nextep_queue.clear()
    test_player = _player_for_episode(player_module)

    test_player._drain_nextep_queue()  # Should not raise or hang


def test_check_still_watching_threshold_disabled(monkeypatch):
    """Task 2.2: Threshold is zero skips dialog immediately."""
    player = _player_instance(monkeypatch)
    JacktookPLayer = type(player)
    monkeypatch.setattr("lib.player.get_setting", lambda key, default=None: 0)

    result = JacktookPLayer._check_still_watching_threshold(player)

    assert result is False


def test_check_still_watching_threshold_below_threshold(monkeypatch):
    """Task 2.2: Count below threshold increments counter."""
    player = _player_instance(monkeypatch)
    JacktookPLayer = type(player)
    set_property_mock = MagicMock()

    monkeypatch.setattr("lib.player.get_setting", lambda key, default=None: 3)
    monkeypatch.setattr("lib.player.get_property", lambda key: "1")
    monkeypatch.setattr("lib.player.set_property", set_property_mock)

    result = JacktookPLayer._check_still_watching_threshold(player)

    assert result is False
    set_property_mock.assert_called_once_with("jacktook_consecutive_autoplays", "2")


def test_check_still_watching_threshold_reached_user_continues(monkeypatch):
    """Task 2.2: Count reaches threshold, user continues, resets to 1."""
    import xbmcgui

    player = _player_instance(monkeypatch)
    JacktookPLayer = type(player)
    set_property_mock = MagicMock()
    clear_property_mock = MagicMock()
    dialog = MagicMock()
    dialog.yesno.return_value = True

    monkeypatch.setattr("lib.player.get_setting", lambda key, default=None: 3)
    monkeypatch.setattr("lib.player.get_property", lambda key: "3")
    monkeypatch.setattr("lib.player.set_property", set_property_mock)
    monkeypatch.setattr("lib.player.clear_property", clear_property_mock)
    monkeypatch.setattr(xbmcgui, "Dialog", lambda: dialog)

    result = JacktookPLayer._check_still_watching_threshold(player)

    assert result is False
    set_property_mock.assert_called_once_with("jacktook_consecutive_autoplays", "1")


def test_check_still_watching_threshold_reached_user_stops(monkeypatch):
    """Task 2.2: Count reaches threshold, user stops, returns True."""
    import xbmcgui

    player = _player_instance(monkeypatch)
    JacktookPLayer = type(player)
    set_property_mock = MagicMock()
    clear_property_mock = MagicMock()
    dialog = MagicMock()
    dialog.yesno.return_value = False

    monkeypatch.setattr("lib.player.get_setting", lambda key, default=None: 3)
    monkeypatch.setattr("lib.player.get_property", lambda key: "3")
    monkeypatch.setattr("lib.player.set_property", set_property_mock)
    monkeypatch.setattr("lib.player.clear_property", clear_property_mock)
    monkeypatch.setattr(xbmcgui, "Dialog", lambda: dialog)

    result = JacktookPLayer._check_still_watching_threshold(player)

    assert result is True
    set_property_mock.assert_not_called()
    assert clear_property_mock.call_args_list == [
        call("jacktook_consecutive_autoplays"),
        call("jacktook_next_dialog_action"),
    ]


def test_check_still_watching_threshold_invalid_count_str(monkeypatch):
    """Task 2.2: Invalid count_str defaults to 1, increments correctly."""
    player = _player_instance(monkeypatch)
    JacktookPLayer = type(player)
    set_property_mock = MagicMock()

    monkeypatch.setattr("lib.player.get_setting", lambda key, default=None: 2)
    monkeypatch.setattr("lib.player.get_property", lambda key: "abc")
    monkeypatch.setattr("lib.player.set_property", set_property_mock)

    result = JacktookPLayer._check_still_watching_threshold(player)

    assert result is False
    set_property_mock.assert_called_once_with("jacktook_consecutive_autoplays", "2")


def test_build_playlist_adds_next_episode(monkeypatch):
    """Task 2.3: Has next episode data adds to PLAYLIST."""
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.preferred_group = "GRP"
    next_data = {"name": "Next Ep", "episode": 2, "season": 1}

    monkeypatch.setattr(test_player, "_get_next_episode_data", lambda: next_data)
    monkeypatch.setattr(
        player_module,
        "get_setting",
        lambda key, default=None: True if key == "autoscrape_next_episode" else default,
    )
    monkeypatch.setattr(
        player_module,
        "build_url",
        lambda action, **kw: "plugin://play_autoscraped",
    )
    playlist = MagicMock()
    playlist.size.return_value = 0
    test_player.PLAYLIST = playlist

    test_player.build_playlist()

    playlist.add.assert_called_once()
    call_url = playlist.add.call_args[1]["url"]
    assert call_url == "plugin://play_autoscraped"


def test_build_playlist_no_next_episode(monkeypatch):
    """Task 2.3: No next episode data returns early."""
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.preferred_group = "GRP"

    monkeypatch.setattr(test_player, "_get_next_episode_data", lambda: None)
    playlist = MagicMock()
    test_player.PLAYLIST = playlist

    test_player.build_playlist()

    playlist.add.assert_not_called()


def test_build_playlist_deduplicates(monkeypatch):
    """Task 2.3: Duplicate URL in playlist is skipped."""
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.preferred_group = "GRP"
    next_data = {"name": "Next Ep", "episode": 2, "season": 1}

    monkeypatch.setattr(test_player, "_get_next_episode_data", lambda: next_data)
    monkeypatch.setattr(
        player_module,
        "get_setting",
        lambda key, default=None: True if key == "autoscrape_next_episode" else default,
    )
    monkeypatch.setattr(
        player_module,
        "build_url",
        lambda action, **kw: "plugin://play_autoscraped",
    )
    # Playlist already has the URL
    mock_item = MagicMock()
    mock_item.getPath.return_value = "plugin://play_autoscraped"
    playlist = MagicMock()
    playlist.size.return_value = 1
    playlist.__getitem__.return_value = mock_item
    test_player.PLAYLIST = playlist

    test_player.build_playlist()

    playlist.add.assert_not_called()


def test_build_playlist_search_fallback(monkeypatch):
    """Task 2.3: Uses search URL format when autoscrape disabled."""
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.preferred_group = "GRP"
    next_data = {"name": "Next Ep", "episode": 2, "season": 1}

    monkeypatch.setattr(test_player, "_get_next_episode_data", lambda: next_data)
    monkeypatch.setattr(
        player_module,
        "get_setting",
        lambda key, default=None: False if key == "autoscrape_next_episode" else default,
    )
    monkeypatch.setattr(
        player_module,
        "build_url",
        lambda action, **kw: "plugin://search",
    )
    playlist = MagicMock()
    playlist.size.return_value = 0
    test_player.PLAYLIST = playlist

    test_player.build_playlist()

    playlist.add.assert_called_once()
    call_url = playlist.add.call_args[1]["url"]
    assert call_url == "plugin://search"


def test_handle_subtitles_skips_on_autoplay(monkeypatch):
    """Task 2.4: Autoplay flag set skips subtitle handling."""
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.data["autoplay"] = True
    test_player.showSubtitles = MagicMock()

    list_item = MagicMock()
    test_player.handle_subtitles(list_item)

    test_player.showSubtitles.assert_not_called()


def test_handle_subtitles_autoplay_stream_subtitles_attach_returned_subtitles(monkeypatch):
    player_module = _player_module(monkeypatch)
    from lib.clients.subtitle import submanager

    test_player = _player_for_episode(player_module)
    test_player.data["autoplay"] = True
    test_player.data["stream_subtitles"] = [
        {"url": "https://example.com/sub.en.srt", "lang": "eng"}
    ]
    test_player.notification = MagicMock()
    test_player.setSubtitleStream = MagicMock()

    class FakeSubtitleManager:
        def __init__(self, data, notification):
            assert data is test_player.data
            assert notification is test_player.notification

        def fetch_subtitles(self, auto_select=False):
            assert auto_select is True
            return ["/path/to/embedded.srt"]

    monkeypatch.setattr(submanager, "SubtitleManager", FakeSubtitleManager)
    monkeypatch.setattr(
        player_module,
        "get_setting",
        lambda key, default=None: True if key == "stremio_subtitle_enabled" else default,
    )
    monkeypatch.setattr(player_module, "get_property", lambda key: "")

    list_item = MagicMock()
    test_player.handle_subtitles(list_item)

    list_item.setSubtitles.assert_called_once_with(["/path/to/embedded.srt"])
    test_player.setSubtitleStream.assert_called_once_with(0)
    assert test_player.subtitles_found is True


def test_handle_subtitles_uses_unified_automation_setting(monkeypatch):
    player_module = _player_module(monkeypatch)
    from lib.clients.subtitle import submanager

    test_player = _player_for_episode(player_module)
    test_player.notification = MagicMock()
    test_player.setSubtitleStream = MagicMock()

    class FakeSubtitleManager:
        def __init__(self, *_args):
            pass

        def fetch_subtitles(self, auto_select=False):
            assert auto_select is True
            return ["/path/to/automatic.srt"]

    monkeypatch.setattr(submanager, "SubtitleManager", FakeSubtitleManager)
    monkeypatch.setattr(player_module, "subtitle_automation_enabled", lambda: True)
    monkeypatch.setattr(
        player_module,
        "get_setting",
        lambda key, default=None: True if key == "stremio_subtitle_enabled" else default,
    )
    monkeypatch.setattr(player_module, "get_property", lambda _key: "")

    list_item = MagicMock()
    test_player.handle_subtitles(list_item)

    list_item.setSubtitles.assert_called_once_with(["/path/to/automatic.srt"])
    test_player.setSubtitleStream.assert_called_once_with(0)


def test_handle_subtitles_preserves_manual_selection_when_automation_disabled(monkeypatch):
    player_module = _player_module(monkeypatch)
    from lib.clients.subtitle import submanager

    test_player = _player_for_episode(player_module)
    test_player.notification = MagicMock()
    test_player.setSubtitleStream = MagicMock()

    class FakeSubtitleManager:
        def __init__(self, *_args):
            pass

        def fetch_subtitles(self, auto_select=False):
            assert auto_select is False
            return ["/path/to/manual.srt"]

    monkeypatch.setattr(submanager, "SubtitleManager", FakeSubtitleManager)
    monkeypatch.setattr(player_module, "subtitle_automation_enabled", lambda: False)
    monkeypatch.setattr(
        player_module,
        "get_setting",
        lambda key, default=None: True if key == "stremio_subtitle_enabled" else default,
    )
    monkeypatch.setattr(player_module, "get_property", lambda _key: "")

    list_item = MagicMock()
    test_player.handle_subtitles(list_item)

    list_item.setSubtitles.assert_called_once_with(["/path/to/manual.srt"])
    test_player.setSubtitleStream.assert_called_once_with(0)


@pytest.mark.parametrize(
    ("unified_enabled", "expected_auto_select"),
    [(True, True), (False, False)],
)
def test_handle_subtitles_migrates_with_kodi_strings_before_subtitle_lookup(
    monkeypatch, unified_enabled, expected_auto_select
):
    player_module = _player_module(monkeypatch)
    from lib.clients.subtitle import submanager
    from lib.utils.kodi import settings

    test_player = _player_for_episode(player_module)
    test_player.notification = MagicMock()
    test_player.setSubtitleStream = MagicMock()
    values = {
        "subtitle_automation_migrated": False,
        "subtitle_automation": unified_enabled,
        "auto_subtitle_selection": False,
        "auto_subtitle_download": False,
    }
    writes = []

    def kodi_set_setting(key, value):
        assert isinstance(value, str)
        writes.append((key, value))
        values[key] = value

    class FakeSubtitleManager:
        def __init__(self, *_args):
            pass

        def fetch_subtitles(self, auto_select=False):
            assert auto_select is expected_auto_select
            return ["/path/to/subtitle.srt"]

    monkeypatch.setattr(settings, "get_setting", lambda key, default=None: values.get(key, default))
    monkeypatch.setattr(settings, "set_setting", kodi_set_setting)
    monkeypatch.setattr(
        player_module, "subtitle_automation_enabled", settings.subtitle_automation_enabled
    )
    monkeypatch.setattr(submanager, "SubtitleManager", FakeSubtitleManager)
    monkeypatch.setattr(
        player_module,
        "get_setting",
        lambda key, default=None: True if key == "stremio_subtitle_enabled" else default,
    )
    monkeypatch.setattr(player_module, "get_property", lambda _key: "")

    list_item = MagicMock()
    test_player.handle_subtitles(list_item)

    assert writes == [
        ("subtitle_automation", "true" if unified_enabled else "false"),
        ("subtitle_automation_migrated", "true"),
    ]
    list_item.setSubtitles.assert_called_once_with(["/path/to/subtitle.srt"])


def test_advance_across_season_boundary_series_end(monkeypatch):
    """Task 2.5: At series end (last ep of last season) returns None."""
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    episodes = [SimpleNamespace(episode_number=10)]
    tv_details = SimpleNamespace(number_of_seasons=3)

    result = test_player._advance_across_season_boundary(
        "123", season=3, episode=10, episodes=episodes, tv_details=tv_details
    )

    assert result is None


def test_advance_across_season_boundary_single_season(monkeypatch):
    """Task 2.5: Single season show advances within season."""
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    episodes = [
        SimpleNamespace(episode_number=1),
        SimpleNamespace(episode_number=2),
        SimpleNamespace(episode_number=3),
    ]
    tv_details = SimpleNamespace(number_of_seasons=1)

    result = test_player._advance_across_season_boundary(
        "123", season=1, episode=1, episodes=episodes, tv_details=tv_details
    )

    assert result == (1, 2, episodes)


def test_advance_across_season_boundary_crosses_season(monkeypatch):
    """Task 2.5: Season boundary crossing fetches next season episodes."""
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    current_episodes = [SimpleNamespace(episode_number=8)]
    next_episodes = [SimpleNamespace(episode_number=1)]
    tv_details = SimpleNamespace(number_of_seasons=2)

    monkeypatch.setattr(
        test_player,
        "_fetch_season_episodes",
        lambda tmdb_id, season: next_episodes,
    )

    result = test_player._advance_across_season_boundary(
        "123",
        season=1,
        episode=8,
        episodes=current_episodes,
        tv_details=tv_details,
    )

    assert result == (2, 1, next_episodes)


def test_advance_across_season_boundary_fetch_fails(monkeypatch):
    """Task 2.5: Next season episodes fetch fails returns None."""
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    current_episodes = [SimpleNamespace(episode_number=8)]
    tv_details = SimpleNamespace(number_of_seasons=2)

    monkeypatch.setattr(
        test_player,
        "_fetch_season_episodes",
        lambda tmdb_id, season: None,
    )

    result = test_player._advance_across_season_boundary(
        "123",
        season=1,
        episode=8,
        episodes=current_episodes,
        tv_details=tv_details,
    )

    assert result is None


def test_handle_next_dialog_action_fallback_uses_season_boundary_episode(monkeypatch):
    """Without cache, fires background search thread with season-crossing TV data."""
    player_module = _player_module(monkeypatch)
    player_module.JacktookPLayer._nextep_queue.clear()

    class FakePlaylist:
        def size(self):
            return -1

        def getposition(self):
            return -1

        def clear(self):
            self.cleared = True

    test_player = _player_for_episode(player_module, season=1, episode=10)
    test_player.PLAYLIST = FakePlaylist()
    threads = []

    class CapturingThread(FakeThread):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            threads.append(self)

    monkeypatch.setattr(player_module, "Thread", CapturingThread)

    def fake_get_setting(key, default=None):
        if key == "playnext_threshold":
            return 0
        return default

    monkeypatch.setattr(player_module, "get_setting", fake_get_setting)
    monkeypatch.setattr(player_module, "get_property", lambda key: "")
    monkeypatch.setattr(player_module, "clear_property", lambda key: None)
    monkeypatch.setattr(player_module.cache, "get", lambda key: None)
    monkeypatch.setattr(
        test_player,
        "_get_next_episode_data",
        lambda: {"name": "Season Two Premiere", "episode": 1, "season": 2},
    )

    test_player._handle_next_dialog_action()

    assert len(threads) == 1
    target, args = threads[0].target, threads[0].args
    assert target == test_player._background_search_and_queue
    item_data, next_tv_data = args
    assert item_data["mode"] == "tv"
    assert next_tv_data == {"name": "Season Two Premiere", "episode": 1, "season": 2}


# --- skip intro/outro segment handling --------------------------------------


def _player_for_skip_segments(player_module):
    test_player = _player_for_episode(player_module)
    test_player.skip_intro_enabled = True
    test_player.skip_intro_auto = True
    test_player.skip_credits_enabled = True
    test_player.skip_intro_segments = None
    test_player.skip_intro_handled = {"intro": False, "recap": False, "outro": False}
    test_player.current_time = 0
    test_player.total_time = 0
    test_player.seekTime = MagicMock()
    return test_player


def test_check_skip_intro_resolves_open_ended_outro_to_total_duration(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_skip_segments(player_module)
    test_player.skip_intro_segments = {
        "outro": {"start_ms": 1746000, "end_ms": None, "start_sec": 1746.0, "end_sec": None}
    }
    test_player.current_time = 1747.0
    test_player.total_time = 1800.0

    test_player.check_skip_intro()

    test_player.seekTime.assert_called_once_with(1800.0)
    assert test_player.skip_intro_handled["outro"] is True


def test_check_skip_intro_waits_for_duration_before_open_ended_trigger(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_skip_segments(player_module)
    test_player.skip_intro_segments = {
        "outro": {"start_ms": 1746000, "end_ms": None, "start_sec": 1746.0, "end_sec": None}
    }
    test_player.current_time = 1747.0
    test_player.total_time = 0

    test_player.check_skip_intro()

    test_player.seekTime.assert_not_called()
    assert test_player.skip_intro_handled["outro"] is False


def test_check_skip_intro_passes_resolved_open_end_to_the_dialog(monkeypatch):
    import json as test_json

    player_module = _player_module(monkeypatch)
    test_player = _player_for_skip_segments(player_module)
    test_player.skip_intro_auto = False
    test_player.skip_intro_segments = {
        "outro": {"start_ms": 1746000, "end_ms": None, "start_sec": 1746.0, "end_sec": None}
    }
    test_player.current_time = 1747.0
    test_player.total_time = 1800.0
    monkeypatch.setattr(player_module, "translation", lambda _id: "Skip Credits")
    monkeypatch.setattr(player_module, "action_url_run", lambda **kwargs: kwargs)
    execute_builtin = MagicMock()
    monkeypatch.setattr(player_module.xbmc, "executebuiltin", execute_builtin)

    test_player.check_skip_intro()

    assert execute_builtin.call_count == 1
    payload = execute_builtin.call_args[0][0]
    segment_data = test_json.loads(payload["segment_data"])
    assert segment_data["end_ms"] == 1800000
    assert segment_data["end_sec"] == 1800.0
    assert payload["skip_label"] == "Skip Credits"


def test_check_skip_intro_skips_closed_intro_window_normally(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_skip_segments(player_module)
    test_player.skip_intro_segments = {
        "intro": {"start_ms": 228664, "end_ms": 246143, "start_sec": 228.664, "end_sec": 246.143}
    }
    test_player.current_time = 100.0
    test_player.total_time = 1800.0

    test_player.check_skip_intro()

    test_player.seekTime.assert_not_called()
    assert test_player.skip_intro_handled["intro"] is False


def test_check_next_dialog_defers_while_skip_window_is_active(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_skip_segments(player_module)
    test_player.data["mode"] = "tv"
    test_player.total_time = 2900.0
    test_player.current_time = 2860.0
    test_player.playback_started_properly = True
    test_player.watched_percentage = 98.0
    test_player.next_dialog = True
    test_player.playing_next_time = 50
    test_player.skip_intro_segments = {
        "outro": {"start_ms": 2806000, "end_ms": 2866900, "start_sec": 2806.0, "end_sec": 2866.9}
    }
    test_player.skip_intro_auto = False
    open_next = MagicMock()
    monkeypatch.setattr(test_player, "_open_next_dialog", open_next)
    monkeypatch.setattr(player_module, "get_setting", lambda *_args, **_kw: "")

    test_player.check_next_dialog()

    open_next.assert_not_called()


def test_check_next_dialog_opens_after_skip_window_resolves(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_skip_segments(player_module)
    test_player.data["mode"] = "tv"
    test_player.total_time = 2900.0
    test_player.current_time = 2870.0
    test_player.playback_started_properly = True
    test_player.watched_percentage = 99.0
    test_player.next_dialog = True
    test_player.playing_next_time = 50
    test_player.skip_intro_segments = {
        "outro": {"start_ms": 2806000, "end_ms": 2866900, "start_sec": 2806.0, "end_sec": 2866.9}
    }
    test_player.skip_intro_handled["outro"] = True
    test_player.skip_intro_auto = False
    open_next = MagicMock()
    monkeypatch.setattr(test_player, "_open_next_dialog", open_next)
    monkeypatch.setattr(player_module, "get_setting", lambda *_args, **_kw: "")

    test_player.check_next_dialog()

    open_next.assert_called_once()


def test_check_next_dialog_does_not_defer_in_auto_skip_mode(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_skip_segments(player_module)
    test_player.data["mode"] = "tv"
    test_player.total_time = 2900.0
    test_player.current_time = 2860.0
    test_player.playback_started_properly = True
    test_player.watched_percentage = 98.0
    test_player.next_dialog = True
    test_player.playing_next_time = 50
    test_player.skip_intro_segments = {
        "outro": {"start_ms": 2806000, "end_ms": 2866900, "start_sec": 2806.0, "end_sec": 2866.9}
    }
    test_player.skip_intro_auto = True
    open_next = MagicMock()
    monkeypatch.setattr(test_player, "_open_next_dialog", open_next)
    monkeypatch.setattr(player_module, "get_setting", lambda *_args, **_kw: "")

    test_player.check_next_dialog()

    open_next.assert_called_once()


def test_check_skip_intro_rearms_window_after_resume_past_it(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_skip_segments(player_module)
    test_player.skip_intro_segments = {
        "intro": {"start_ms": 152199, "end_ms": 243468, "start_sec": 152.199, "end_sec": 243.468}
    }
    # Resume at 28:11: the intro window is long gone, nothing must fire and
    # the segment must stay re-armable.
    test_player.current_time = 1691.0
    test_player.total_time = 2900.0

    test_player.check_skip_intro()

    assert test_player.skip_intro_handled["intro"] is False

    # Seeking back into the window must (re)arm the skip dialog.
    test_player.skip_intro_auto = False
    monkeypatch.setattr(player_module, "translation", lambda _id: "Skip Intro")
    monkeypatch.setattr(player_module, "action_url_run", lambda **kwargs: kwargs)
    execute_builtin = MagicMock()
    monkeypatch.setattr(player_module.xbmc, "executebuiltin", execute_builtin)
    test_player.current_time = 200.0

    test_player.check_skip_intro()

    assert test_player.skip_intro_handled["intro"] is True
    assert execute_builtin.call_count == 1
    assert execute_builtin.call_args[0][0]["skip_label"] == "Skip Intro"


# ---------------------------------------------------------------------------
# Playback never started: notification paths (missing torrent client feedback)
# ---------------------------------------------------------------------------


def _bare_player(player_module):
    player = object.__new__(player_module.JacktookPLayer)
    player.url = ""
    return player


def test_cached_jacktorr_playback_is_redirected_and_reports_native_failure(monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    from lib.utils.kodi import utils

    player_module = _player_module(monkeypatch)
    player = _bare_player(player_module)
    player.PLAYLIST = MagicMock()
    cleared = MagicMock()
    monkeypatch.setattr(player_module, "clear_property", cleared)
    monkeypatch.setattr(utils, "ADDON_ID", "plugin.video.jacktook")
    player.playback_session_id = "new-session"
    player.set_constants({
        "url": "plugin://plugin.video.jacktorr/play_url?url=https%3A%2F%2Fexample.com%2Ffile.torrent"
        "&resolution_token=stale",
        "trakt_resume_progress": "50",
    })
    player._scope_resolution_signal()

    parsed = urlsplit(player.url)
    assert parsed.netloc == "plugin.video.jacktook"
    assert parse_qs(parsed.query) == {
        "action": ["torrserver_play_url"],
        "url": ["https://example.com/file.torrent"],
        "resolution_token": ["new-session"],
    }
    assert player.data["url"] == player.url
    assert player.data["trakt_resume_progress"] == "50"
    assert player._resolution_status_property == (
        "plugin.video.jacktook.torrserver.resolution_status.new-session"
    )
    cleared.assert_any_call(player._resolution_status_property)


def test_plugin_start_failure_ignored_for_direct_urls(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _bare_player(player_module)
    test_player.url = "https://example.com/stream.m3u8"
    monkeypatch.setattr(player_module, "get_visibility", lambda _cond: False)

    assert (
        test_player._plugin_start_failure_detected(
            player_module.PLUGIN_START_FAILURE_TIMEOUT_MS + 1000
        )
        is False
    )


def test_plugin_start_failure_ignored_within_timeout(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _bare_player(player_module)
    test_player.url = "plugin://plugin.video.elementum/play?uri=x"
    monkeypatch.setattr(player_module, "get_visibility", lambda _cond: False)

    assert (
        test_player._plugin_start_failure_detected(
            player_module.PLUGIN_START_FAILURE_TIMEOUT_MS - 100
        )
        is False
    )


@pytest.mark.parametrize(
    "dialog_condition",
    [
        "Window.IsVisible(busydialog)",
        "Window.IsVisible(busydialognocancel)",
        # Jacktorr buffers behind a DialogProgress.
        "Window.IsVisible(progressdialog)",
        "Window.IsVisible(extendedprogressdialog)",
    ],
)
def test_plugin_start_failure_ignored_while_client_dialog_visible(monkeypatch, dialog_condition):
    player_module = _player_module(monkeypatch)
    test_player = _bare_player(player_module)
    test_player.url = "plugin://plugin.video.jacktorr/play_magnet?magnet=x"
    monkeypatch.setattr(player_module, "get_visibility", lambda cond: cond == dialog_condition)

    assert (
        test_player._plugin_start_failure_detected(
            player_module.PLUGIN_START_FAILURE_TIMEOUT_MS + 1000
        )
        is False
    )


def test_plugin_start_failure_ignored_for_a_slow_torrent_without_any_ceiling(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _bare_player(player_module)
    test_player.url = "plugin://plugin.video.jacktorr/play_magnet?magnet=x"
    monkeypatch.setattr(
        player_module,
        "get_visibility",
        lambda cond: cond == "Window.IsVisible(progressdialog)",
    )

    # A cold torrent can buffer for minutes: the dialog is the client saying it works.
    assert test_player._plugin_start_failure_detected(10 * 60 * 1000) is False


def test_plugin_start_failure_ignored_while_kodi_is_caching(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _bare_player(player_module)
    test_player.url = "plugin://plugin.video.jacktorr/play_magnet?magnet=x"
    monkeypatch.setattr(player_module, "get_visibility", lambda cond: cond == "Player.Caching")

    assert test_player._plugin_start_failure_detected(10 * 60 * 1000) is False


def test_plugin_start_failure_ignored_during_media_grace(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _bare_player(player_module)
    test_player.url = "plugin://plugin.video.jacktorr/play_magnet?magnet=x"
    monkeypatch.setattr(player_module, "get_visibility", lambda cond: cond == "Player.HasMedia")

    grace_deadline = (
        player_module.PLUGIN_START_FAILURE_TIMEOUT_MS + player_module.PLUGIN_START_MEDIA_GRACE_MS
    )

    assert test_player._plugin_start_failure_detected(grace_deadline - 1000) is False


def test_plugin_start_failure_detected_when_media_never_starts(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _bare_player(player_module)
    test_player.url = "plugin://plugin.video.jacktorr/play_magnet?magnet=x"
    monkeypatch.setattr(player_module, "get_visibility", lambda cond: cond == "Player.HasMedia")

    grace_deadline = (
        player_module.PLUGIN_START_FAILURE_TIMEOUT_MS + player_module.PLUGIN_START_MEDIA_GRACE_MS
    )

    assert test_player._plugin_start_failure_detected(grace_deadline + 1000) is True


def test_plugin_start_failure_detected_when_resolution_gave_up(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _bare_player(player_module)
    test_player.url = "plugin://plugin.video.elementum/play?uri=x"
    monkeypatch.setattr(player_module, "get_visibility", lambda _cond: False)

    assert (
        test_player._plugin_start_failure_detected(
            player_module.PLUGIN_START_FAILURE_TIMEOUT_MS + 1000
        )
        is True
    )


def test_notify_playback_never_started_uses_localized_notification(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _bare_player(player_module)
    notifications = []
    monkeypatch.setattr(
        player_module, "notification", lambda *a, **kw: notifications.append((a, kw))
    )
    monkeypatch.setattr(player_module, "translation", lambda i: f"string-{i}")

    test_player.notify_playback_never_started()

    assert notifications and notifications[0][0][0] == "string-91059"


def test_notify_playback_never_started_swallows_errors(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _bare_player(player_module)

    def boom(*_a, **_kw):
        raise RuntimeError("no UI in this context")

    monkeypatch.setattr(player_module, "notification", boom)

    test_player.notify_playback_never_started()


def _monitor_player(player_module):
    """Bare player wired so monitor() runs its wait loop without Kodi."""
    test_player = object.__new__(player_module.JacktookPLayer)
    test_player.url = "plugin://plugin.video.elementum/play?uri=x"
    test_player.data = {}
    test_player.skip_intro_enabled = False
    test_player.pause_overlay_enabled = False
    test_player.pause_overlay = MagicMock()
    test_player._playback_error_detected = False
    test_player.playback_session_id = ""
    test_player.kodi_monitor = MagicMock(abortRequested=MagicMock(return_value=False))
    for name in (
        "_owns_playback_session",
        "select_audio_stream",
        "handle_subtitle_selection",
        "handle_playback_start",
        "handle_playback_stop",
        "clear_playback_properties",
        "_release_playback_session",
    ):
        setattr(test_player, name, MagicMock(return_value=True))
    return test_player


def _record_notifications(monkeypatch, player_module):
    notifications = []
    monkeypatch.setattr(
        player_module, "notification", lambda *a, **kw: notifications.append((a, kw))
    )
    monkeypatch.setattr(player_module, "translation", lambda i: f"string-{i}")
    monkeypatch.setattr(player_module, "sleep", MagicMock())
    monkeypatch.setattr(player_module, "get_setting", lambda *_a, **_kw: False)
    # monitor() polls the Elementum resolution signal on every wait iteration.
    monkeypatch.setattr(player_module, "get_property_no_fallback", lambda *_a, **_kw: None)
    return notifications


def test_monitor_okdialog_dismissal_notifies_exactly_once(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _monitor_player(player_module)
    test_player.isPlayingVideo = MagicMock(return_value=False)
    builtins = []
    monkeypatch.setattr(player_module, "execute_builtin", lambda *a, **kw: builtins.append(a))
    monkeypatch.setattr(
        player_module, "get_visibility", lambda cond: cond == "Window.IsTopMost(okdialog)"
    )
    notifications = _record_notifications(monkeypatch, player_module)

    test_player.monitor()

    assert [args[0] for args in builtins] == ["SendClick(okdialog, 11)"]
    assert len(notifications) == 1
    assert notifications[0][0][0] == "string-91059"
    assert notifications[0][1] == {"time": 5000}
    # A dismissed start dialog ends the wait loop, so monitoring must not fall
    # through into playback handling (and must not notify a second time).
    test_player.handle_playback_start.assert_not_called()


def test_monitor_timeout_notifies_exactly_once_and_keeps_monitoring(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _monitor_player(player_module)
    timeout_polls = (
        player_module.PLUGIN_START_FAILURE_TIMEOUT_MS // player_module.PLUGIN_START_POLL_INTERVAL_MS
    )
    # Polling crosses the 15 s threshold and keeps running afterwards; the final
    # True enters playback handling and the trailing False exits the main loop.
    test_player.isPlayingVideo = MagicMock(
        side_effect=[False] * (timeout_polls + 5) + [True, False]
    )
    monkeypatch.setattr(player_module, "get_visibility", lambda _cond: False)
    notifications = _record_notifications(monkeypatch, player_module)

    test_player.monitor()

    assert len(notifications) == 1
    assert notifications[0][0][0] == "string-91059"
    # Monitoring continued past the notification into playback handling.
    test_player.handle_playback_start.assert_called_once_with()


def test_update_pause_overlay_shows_on_pause_and_hides_on_resume(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = object.__new__(player_module.JacktookPLayer)
    test_player.pause_overlay_enabled = True
    test_player.pause_overlay = MagicMock(visible=False)
    test_player.media_size = 9_000_000_000
    test_player.total_time = 7200
    monkeypatch.setattr(player_module, "get_current_streams", lambda: ({}, {}))
    monkeypatch.setattr(
        player_module,
        "build_overlay_lines",
        lambda size, duration, v, a: (f"{size}/{duration}", ""),
    )

    monkeypatch.setattr(player_module, "get_visibility", lambda cond: cond == "Player.Paused")
    test_player.update_pause_overlay()
    test_player.pause_overlay.show.assert_called_once_with("9000000000/7200", "")

    monkeypatch.setattr(player_module, "get_visibility", lambda cond: False)
    test_player.update_pause_overlay()
    test_player.pause_overlay.hide.assert_called_once()


def test_resolve_media_size_falls_back_to_source_size_for_single_files(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = object.__new__(player_module.JacktookPLayer)
    test_player.getPlayingFile = MagicMock(return_value="plugin://plugin.video.elementum/play")
    monkeypatch.setattr(player_module, "get_file_size", lambda path: 0)

    test_player.data = {"source_size": 4_000_000_000, "is_pack": False}
    test_player._resolve_media_size()
    assert test_player.media_size == 4_000_000_000

    test_player.data = {"source_size": 40_000_000_000, "is_pack": True}
    test_player._resolve_media_size()
    assert test_player.media_size == 0


@pytest.mark.parametrize("internal_handoff", [False, True])
def test_startup_timing_separates_preparation_handoff_and_kodi_wait(monkeypatch, internal_handoff):
    player_module = _player_module(monkeypatch)
    test_player = _monitor_player(player_module)
    test_player.url = "https://private.invalid/video?token=secret-token"
    test_player.data = {"direct_playback_handoff": internal_handoff, "title": "PRIVATE_TITLE"}
    test_player._handle_floppy_scrobble = MagicMock()
    test_player.isPlayingVideo = MagicMock(side_effect=[False, True, False])
    test_player.play = MagicMock()
    for name in ("_handle_trakt_scrobble", "_handle_simkl_scrobble", "handle_subtitles"):
        setattr(test_player, name, MagicMock())
    test_player._check_volume = MagicMock(return_value=True)
    monkeypatch.setattr(player_module, "get_visibility", lambda _cond: False)
    _record_notifications(monkeypatch, player_module)
    logger = MagicMock()
    monkeypatch.setattr(player_module.xbmc, "log", logger)
    set_resolved = MagicMock()
    monkeypatch.setattr(player_module, "setResolvedUrl", set_resolved)

    test_player.play_video(MagicMock())

    lines = [item.args[0] for item in logger.call_args_list if "[PLAYBACK-TIMING]" in item.args[0]]
    stages = [re.search(r"stage=(\w+)", line).group(1) for line in lines]
    assert stages == [
        "volume_check",
        "trakt",
        "simkl_queue",
        "floppy_queue",
        "subtitles",
        "handoff_begin",
        "kodi_handoff",
        "kodi_wait_begin",
        "kodi_playing",
        "startup_total",
    ]
    assert len({re.search(r"trace=(\w+)", line).group(1) for line in lines}) == 1
    assert all("elapsed_ms=" in line and "total_ms=" in line for line in lines)
    assert all(
        item.args[1] == player_module.xbmc.LOGINFO
        for item in logger.call_args_list
        if "[PLAYBACK-TIMING]" in item.args[0]
    )
    assert not any(
        secret in "\n".join(lines)
        for secret in ("private.invalid", "secret-token", "PRIVATE_TITLE")
    )
    test_player._handle_floppy_scrobble.assert_called_once_with()
    assert test_player.play.call_count == int(internal_handoff)
    assert set_resolved.call_count == int(not internal_handoff)


def test_startup_timing_does_not_report_playing_when_kodi_aborts(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _monitor_player(player_module)
    test_player.url = "https://stream"
    test_player.isPlayingVideo = MagicMock(return_value=False)
    test_player.kodi_monitor.abortRequested.return_value = True
    test_player._check_volume = MagicMock(return_value=True)
    for name in ("_handle_trakt_scrobble", "_handle_simkl_scrobble", "handle_subtitles"):
        setattr(test_player, name, MagicMock())
    monkeypatch.setattr(player_module, "setResolvedUrl", MagicMock())
    logger = MagicMock()
    monkeypatch.setattr(player_module.xbmc, "log", logger)

    test_player.play_video(MagicMock())

    lines = [item.args[0] for item in logger.call_args_list if "[PLAYBACK-TIMING]" in item.args[0]]
    assert any("stage=startup_total" in line and "outcome=not_started" in line for line in lines)
    assert not any("stage=kodi_playing" in line for line in lines)


def test_player_run_does_not_log_private_url_fragment(monkeypatch):
    player_module = _player_module(monkeypatch)
    test_player = _player_for_episode(player_module)
    test_player.url = "https://private.invalid/video?token=secret-token"
    test_player.PLAYLIST = MagicMock()
    test_player._was_superseded = False
    for name in (
        "set_constants",
        "_activate_playback_session",
        "clear_playback_properties",
        "mark_watched",
        "play_video",
    ):
        setattr(test_player, name, MagicMock())
    test_player._is_trakt_tracking_excluded = MagicMock(return_value=True)
    test_player._drain_nextep_queue = MagicMock(return_value=False)
    monkeypatch.setattr(player_module, "make_listing", MagicMock())
    logger = MagicMock()
    monkeypatch.setattr(player_module.xbmc, "log", logger)

    test_player.run({"mode": "tv", "title": "PRIVATE_TITLE"})

    output = "\n".join(item.args[0] for item in logger.call_args_list)
    assert "private.invalid" not in output
    assert "secret-token" not in output
    assert "PRIVATE_TITLE" not in output
