import time
from datetime import date
from json import dumps as json_dumps
from json import loads
from threading import Thread
from typing import Optional
from uuid import uuid4

import xbmc
from xbmc import getCondVisibility as get_visibility
from xbmcgui import Dialog, ListItem
from xbmcplugin import setResolvedUrl

from lib.api.nuvio import NuvioClient, is_nuvio_progress_sync_enabled
from lib.api.simkl import SimklClient, is_simkl_scrobbling_enabled
from lib.api.trakt.trakt import TraktAPI, TraktLists, TraktScrobble
from lib.api.trakt.trakt_utils import is_trakt_auth
from lib.clients.floppy import FloppyClient, is_floppy_scrobbling_enabled
from lib.clients.subtitle.utils import get_language_code
from lib.clients.tmdb.utils.utils import get_movie_keywords, tmdb_get
from lib.db.cached import cache
from lib.gui.pause_info_overlay import (
    PauseInfoOverlay,
    build_overlay_lines,
    get_current_streams,
    get_file_size,
)
from lib.torrent_playback.routes import (
    RESOLUTION_STATUS_PREFIX,
    is_playback_url,
    redirect_cached_playback_url,
)
from lib.utils.general.utils import (
    make_listing,
    set_watched_file,
)
from lib.utils.kodi.settings import subtitle_automation_enabled
from lib.utils.kodi.utils import (
    PLAYLIST,
    action_url_run,
    build_url,
    clear_property,
    close_all_dialog,
    close_busy_dialog,
    execute_builtin,
    get_addon_handle,
    get_property,
    get_property_no_fallback,
    get_setting,
    kodilog,
    notification,
    set_property,
    sleep,
    translation,
)
from lib.utils.player.timing import PlaybackTiming
from lib.utils.player.utils import (
    autoscrape_next_episode,
    build_elementum_pack_next_playback,
    get_autoscrape_cache_key,
    get_autoscrape_results_cache_key,
)

AUTOPLAY_CONTEXT_NEXT_EPISODE = 1
ACTIVE_PLAYER_SESSION_PROPERTY = "jacktook_active_player_session"
ELEMENTUM_RESOLUTION_STATUS_PREFIX = "plugin.video.elementum.resolution_status."
# Legacy protocol for explicitly supplied JackTorr URLs; cached Jacktook routes
# are converted to our own playback URL before scoping their resolution signal.
JACKTORR_RESOLUTION_STATUS_PREFIX = "plugin.video.jacktorr.resolution_status."
# Plugin URL prefix -> window property prefix used to report failed/cancelled
# resolution back to Jacktook via the `resolution_token` query parameter.
RESOLUTION_SIGNAL_ADDONS = (
    ("plugin://plugin.video.elementum/play", ELEMENTUM_RESOLUTION_STATUS_PREFIX),
    ("plugin://plugin.video.jacktorr/", JACKTORR_RESOLUTION_STATUS_PREFIX),
)
PLAYNEXT_ACTION_PROPERTY = "jacktook_next_dialog_action"
total_time_errors = ("0.0", "", 0.0, None)
video_fullscreen_check = "Window.IsActive(fullscreenvideo)"
SKIP_SEGMENT_LABEL_IDS = {"intro": 90160, "recap": 90161, "outro": 90169}
# Only a closed busy dialog after this wait counts as a failed plugin:// start.
PLUGIN_START_FAILURE_TIMEOUT_MS = 15000
PLUGIN_START_POLL_INTERVAL_MS = 100
# A visible loading dialog means the client itself is still working: TorrServer
# buffers behind a DialogProgress, Kodi itself shows busydialog while opening a
# stream. This is an explicit "I am working" signal, so it is trusted for as long
# as it is shown: a cold torrent can legitimately take minutes.
PLUGIN_START_DIALOG_CONDITIONS = (
    "Window.IsVisible(busydialog)",
    "Window.IsVisible(busydialognocancel)",
    "Window.IsVisible(progressdialog)",
    "Window.IsVisible(extendedprogressdialog)",
)
# Player.HasMedia only proves the file was opened, not that it is progressing.
# Give Kodi a bounded grace period to start decoding before calling it stuck.
PLUGIN_START_MEDIA_GRACE_MS = 30000


class JacktookPLayer(xbmc.Player):
    _nextep_queue: list = []

    def __init__(self, on_started=None, on_error=None):
        xbmc.Player.__init__(self)
        self.url = None
        self.playback_percent = 0.0
        self.playing_filename = ""
        self.media_marked = False
        self.cancel_all_playback = False
        self.kodi_monitor = xbmc.Monitor()
        self.next_dialog = get_setting("playnext_dialog_enabled")
        self.playing_next_time = int(get_setting("playnext_time", 50))
        self.PLAYLIST = PLAYLIST
        self.data = {}
        self.notification = notification
        self.lang_code = "en"
        self.subtitles_found = False
        self.on_started = on_started
        self.on_error = on_error
        self._is_trakt_scrobble_active = False
        self._is_simkl_scrobble_active = False
        self._is_floppy_scrobble_active = False
        self._playback_was_paused = False
        self._yamtrack_stop_attempted = False
        self._simkl_resume_applied = False
        self._simkl_resume_playback_observed = False
        self._simkl_playback_delete_attempted = False
        self._trakt_resume_applied = False
        self._trakt_resume_playback_observed = False
        self._trakt_playback_delete_attempted = False
        self.playback_session_id = ""
        self._was_superseded = False
        self.pause_overlay_enabled = False
        self.pause_overlay = PauseInfoOverlay()
        self.media_size = 0
        self._playback_error_detected = False

    def _activate_playback_session(self):
        self.playback_session_id = uuid4().hex
        self.data["playback_session_id"] = self.playback_session_id
        set_property(ACTIVE_PLAYER_SESSION_PROPERTY, self.playback_session_id)
        clear_property(PLAYNEXT_ACTION_PROPERTY)
        kodilog(f"[PLAYER] Activated playback session {self.playback_session_id[:8]}")

    def _scope_resolution_signal(self):
        self._resolution_status_property = None
        status_prefix = next(
            (
                prefix
                for url_prefix, prefix in RESOLUTION_SIGNAL_ADDONS
                if self.url and self.url.startswith(url_prefix)
            ),
            None,
        )
        if is_playback_url(self.url):
            status_prefix = RESOLUTION_STATUS_PREFIX
        if status_prefix is None:
            return

        session_id = getattr(self, "playback_session_id", "")
        if not session_id:
            kodilog("[PLAYER] Resolution signal has no playback session")
            return

        # Each playback gets its own failure property so late cleanup from an
        # older plugin player cannot overwrite a newer attempt.
        failure_property = f"{status_prefix}{session_id}"
        self._resolution_status_property = failure_property
        clear_property(failure_property)

        # A reused playback URL may already contain an older session
        # marker. Replace it rather than accumulating markers across handoffs.
        from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

        parsed = urlsplit(self.url)
        query = [
            (key, value)
            for key, value in parse_qsl(parsed.query, keep_blank_values=True)
            if key != "resolution_token"
        ]
        query.append(("resolution_token", session_id))

        self.url = urlunsplit(
            (
                parsed.scheme,
                parsed.netloc,
                parsed.path,
                urlencode(query),
                parsed.fragment,
            )
        )
        self.data["url"] = self.url

        kodilog(f"[PLAYER] Scoped plugin resolution to {session_id[:8]}")

    def _owns_playback_session(self) -> bool:
        return bool(self.playback_session_id) and (
            get_property(ACTIVE_PLAYER_SESSION_PROPERTY) == self.playback_session_id
        )

    def _consume_next_dialog_action(self) -> bool:
        raw_action = get_property(PLAYNEXT_ACTION_PROPERTY)
        if not raw_action:
            return False
        try:
            payload = loads(raw_action)
        except (TypeError, ValueError):
            kodilog(f"[PLAYNEXT] Ignoring unscoped action payload: {raw_action!r}")
            return False
        if not isinstance(payload, dict):
            return False
        if payload.get("action") != "next_episode":
            return False
        if payload.get("session_id") != self.playback_session_id:
            return False
        clear_property(PLAYNEXT_ACTION_PROPERTY)
        return True

    def _release_playback_session(self):
        if not self._owns_playback_session():
            return
        clear_property(PLAYNEXT_ACTION_PROPERTY)
        clear_property(ACTIVE_PLAYER_SESSION_PROPERTY)

    def run(self, data=None):
        if data is None:
            data = {}
        timing = self._startup_timing = PlaybackTiming("player")
        with timing.stage("player_setup"):
            self.set_constants(data)
            self._activate_playback_session()
            self._scope_resolution_signal()
            self.clear_playback_properties()
            if not self._is_trakt_tracking_excluded():
                self.add_external_trakt_scrolling()
            self.mark_watched(data)

        close_busy_dialog()
        kodilog("[PLAYER] run() started")

        try:
            with timing.stage("list_item"):
                self.list_item = make_listing(data)
                self.PLAYLIST.add(self.url, self.list_item)
            self.play_video(self.list_item)
        except Exception as e:
            self.run_error(e)

        if self._was_superseded:
            kodilog("[PLAYER] run() superseded; skipping PlayNext queue drain")
            return

        had_nextep = self._drain_nextep_queue()
        kodilog(f"[PLAYER] _drain_nextep_queue returned had_nextep={had_nextep}")
        kodilog("[PLAYER] run() completed")

    def _drain_nextep_queue(self) -> bool:
        """Process queued next episodes after current video has stopped"""
        from lib.utils.kodi.settings import auto_play_enabled as _auto_play_enabled

        if not JacktookPLayer._nextep_queue:
            return False

        while JacktookPLayer._nextep_queue:
            entry = JacktookPLayer._nextep_queue.pop(0)
            data = entry.get("data", {})
            results = entry.get("results")
            kodilog(
                f"[PLAYNEXT] _drain_nextep_queue: "
                f"title={data.get('title', '')}, "
                f"has_results={results is not None}, "
                f"queue_remaining={len(JacktookPLayer._nextep_queue)}"
            )

            if _auto_play_enabled() or results is None:
                # This is an internal handoff after the previous plugin action
                # has already finished resolving. setResolvedUrl() no longer has
                # a pending Kodi request to answer, so mark the new playback for
                # an explicit Player.play() call.
                handoff_data = dict(data)
                handoff_data["direct_playback_handoff"] = True
                player = JacktookPLayer()
                player.run(data=handoff_data)
                del player
            else:
                # Manual: show source select (safe context — no video playing)
                from lib.search import show_source_select as _show_source_select

                resolved = _show_source_select(
                    results,
                    mode=data.get("mode", "tv"),
                    ids=data.get("ids", {}),
                    tv_data=data.get("tv_data", {}),
                    query=data.get("query", ""),
                    media_type=data.get("media_type", ""),
                    rescrape=False,
                    direct=False,
                    autoplay_context=str(AUTOPLAY_CONTEXT_NEXT_EPISODE),
                )
                kodilog(f"[PLAYNEXT] source_select returned resolved={resolved}")
                if not resolved:
                    kodilog("[PLAYNEXT] source_select cancelled; cleanup only")
                    close_busy_dialog()
                    close_all_dialog()
                    clear_property("jacktook_next_dialog_action")
                    try:
                        self.PLAYLIST.clear()
                    except Exception as e:
                        kodilog(f"[PLAYNEXT] failed clearing playlist after cancel: {e}")

        return True

    def play_video(self, list_item):
        timing = getattr(self, "_startup_timing", None)
        if timing is None or timing.finished:
            timing = self._startup_timing = PlaybackTiming("player")
        close_busy_dialog()

        with timing.stage("volume_check"):
            volume_ok = self._check_volume()
        if not volume_ok:
            timing.finish("cancelled")
            self.cancel_playback()
            return

        try:
            with timing.stage("trakt"):
                self._handle_trakt_scrobble(list_item)
            with timing.stage("simkl_queue"):
                self._handle_simkl_scrobble()
            with timing.stage("floppy_queue"):
                self._handle_floppy_scrobble()
            with timing.stage("subtitles"):
                self.handle_subtitles(list_item)
            if self.url.startswith(("http://", "https://", "file://")):
                list_item.setPath(self.url)
            timing.mark("handoff_begin")
            with timing.stage("kodi_handoff"):
                if self.data.get("direct_playback_handoff"):
                    # Internal PlayNext handoff has no pending plugin request.
                    kodilog(
                        "[PLAYER] play_video: calling Player.play for explicit playback handoff"
                    )
                    self.play(self.url, list_item)
                else:
                    # Answer the plugin request once; do not also call Player.play().
                    setResolvedUrl(get_addon_handle(), True, list_item)
                    kodilog("[PLAYER] play_video: calling setResolvedUrl only")
            self.monitor()
            timing.finish("not_started")
            kodilog("[PLAYER] play_video: monitor() returned")
        except Exception as e:
            timing.finish("error")
            kodilog(f"Error during play_video: {e}")
            self.run_error(e)

    def _check_volume(self):
        try:
            if not get_setting("volume_check_enabled") or get_visibility("Player.Muted"):
                return True

            threshold = int(get_setting("volume_check_threshold", 50))

            request = {
                "jsonrpc": "2.0",
                "method": "Application.GetProperties",
                "params": {"properties": ["volume"]},
                "id": 1,
            }
            json_query = xbmc.executeJSONRPC(json_dumps(request))
            response = loads(json_query)

            volume = response.get("result", {}).get("volume", 0)
            if volume > threshold:
                execute_builtin(f"SetVolume({threshold})")
                notification(
                    translation(90221) % threshold,
                    heading=translation(90220),
                    time=3000,
                )

            return True
        except Exception as e:
            kodilog(f"Error checking volume: {e}")
            return True

    def _handle_trakt_scrobble(self, list_item):
        if self._is_trakt_tracking_excluded():
            return
        if is_trakt_auth() and get_setting("trakt_scrobbling_enabled") and self.data.get("ids"):
            try:
                last_position = TraktAPI().scrobble.trakt_get_last_tracked_position(self.data)
            except Exception as e:
                self._log_trakt_playback_failure("resume lookup", e)
                last_position = 0
            if last_position > 0:
                list_item.setProperty("StartPercent", str(last_position))
                self.playback_started_properly = True
            try:
                TraktAPI().scrobble.trakt_start_scrobble(self.data)
                self._is_trakt_scrobble_active = True
            except Exception as e:
                self._log_trakt_playback_failure("start scrobble", e)

    def _is_trakt_scrobble_enabled(self):
        return (
            not self._is_trakt_tracking_excluded()
            and self._is_trakt_scrobble_active
            and is_trakt_auth()
            and get_setting("trakt_scrobbling_enabled")
        )

    def _handle_simkl_scrobble(self):
        try:
            if self._is_simkl_tracking_excluded() or not is_simkl_scrobbling_enabled():
                return
            self._is_simkl_scrobble_active = self._queue_simkl_scrobble("start")
        except Exception as error:
            self._is_simkl_scrobble_active = False
            kodilog(f"[SIMKL] start setup failed; continuing playback ({type(error).__name__})")

    def _is_simkl_scrobble_enabled(self):
        try:
            return (
                getattr(self, "_is_simkl_scrobble_active", False)
                and not self._is_simkl_tracking_excluded()
                and is_simkl_scrobbling_enabled()
            )
        except Exception as error:
            kodilog(f"[SIMKL] state check failed; continuing playback ({type(error).__name__})")
            return False

    def _queue_simkl_scrobble(self, action):
        try:
            data = {
                "mode": self.data.get("mode"),
                "ids": dict(self.data.get("ids") or {}),
                "tv_data": dict(self.data.get("tv_data") or {}),
                "progress": self.data.get("progress", 0),
            }
            thread = Thread(target=self._send_simkl_scrobble, args=(action, data))
            thread.daemon = True
            thread.start()
            return True
        except Exception as error:
            kodilog(f"[SIMKL] {action} queue failed; continuing playback ({type(error).__name__})")
            return False

    @staticmethod
    def _send_simkl_scrobble(action, data):
        try:
            SimklClient().scrobble(action, data)
        except Exception as error:
            kodilog(f"[SIMKL] {action} failed; continuing playback ({type(error).__name__})")

    def _handle_floppy_scrobble(self):
        try:
            if self._is_floppy_tracking_excluded() or not is_floppy_scrobbling_enabled():
                return
            self._is_floppy_scrobble_active = self._queue_floppy_scrobble("start")
        except Exception as error:
            self._is_floppy_scrobble_active = False
            kodilog(f"[FLOPPY] start setup failed; continuing playback ({type(error).__name__})")

    def _is_floppy_scrobble_enabled(self):
        try:
            return (
                getattr(self, "_is_floppy_scrobble_active", False)
                and not self._is_floppy_tracking_excluded()
                and is_floppy_scrobbling_enabled()
            )
        except Exception as error:
            kodilog(f"[FLOPPY] state check failed; continuing playback ({type(error).__name__})")
            return False

    def _queue_floppy_scrobble(self, action):
        try:
            data = {
                "mode": self.data.get("mode"),
                "ids": dict(self.data.get("ids") or {}),
                "tv_data": dict(self.data.get("tv_data") or {}),
                "query": self.data.get("query"),
                "title": self.data.get("title"),
                "progress": self.data.get("progress", 0),
                "current_time": self.data.get("current_time", 0)
                or getattr(self, "current_time", 0),
                "total_time": self.data.get("total_time", 0)
                or getattr(self, "total_time", 0),
            }
            thread = Thread(target=self._send_floppy_scrobble, args=(action, data))
            thread.daemon = True
            thread.start()
            return True
        except Exception as error:
            kodilog(f"[FLOPPY] {action} queue failed; continuing playback ({type(error).__name__})")
            return False

    @staticmethod
    def _send_floppy_scrobble(action, data):
        try:
            FloppyClient().scrobble(action, data)
        except Exception as error:
            kodilog(f"[FLOPPY] {action} failed; continuing playback ({type(error).__name__})")

    def handle_trakt_pause_resume(self):
        is_paused = bool(get_visibility("Player.Paused"))
        if is_paused and not self._playback_was_paused:
            if self._is_trakt_scrobble_enabled():
                try:
                    TraktAPI().scrobble.trakt_pause_scrobble(self.data)
                except Exception as e:
                    self._log_trakt_playback_failure("pause scrobble", e)
            if self._is_simkl_scrobble_enabled():
                self._queue_simkl_scrobble("pause")
            if self._is_floppy_scrobble_enabled():
                self._queue_floppy_scrobble("pause")
        elif self._playback_was_paused and not is_paused:
            if self._is_trakt_scrobble_enabled():
                try:
                    TraktAPI().scrobble.trakt_start_scrobble(self.data)
                except Exception as e:
                    self._log_trakt_playback_failure("resume scrobble", e)
            if self._is_simkl_scrobble_enabled():
                self._queue_simkl_scrobble("start")
            if self._is_floppy_scrobble_enabled():
                self._queue_floppy_scrobble("start")

        self._playback_was_paused = is_paused

    def onPlayBackError(self):
        self._playback_error_detected = True
        kodilog("[PLAYER] Kodi reported playback error while resolving")

    def monitor(self):
        timing = getattr(self, "_startup_timing", None)
        ensure_dialog_closed = False
        plugin_start_wait_ms = 0
        start_failure_notified = False
        kodilog("[PLAYER] monitor() entered")

        try:
            if timing is not None:
                timing.mark("kodi_wait_begin")
            while not self.isPlayingVideo():
                if not self._owns_playback_session():
                    self._was_superseded = True
                    kodilog("[PLAYER] monitor superseded while waiting for playback")
                    return
                if self.kodi_monitor.abortRequested():
                    kodilog("[PLAYER] monitor: abort requested while waiting for video to start")
                    return
                status_property = getattr(self, "_resolution_status_property", None)
                if status_property and get_property_no_fallback(status_property) == "failed":
                    clear_property(status_property)
                    kodilog("[PLAYER] Addon reported failed/cancelled resolution")
                    self.handle_playback_failure()
                    return

                if self._playback_error_detected:
                    kodilog("[PLAYER] monitor detected failed playback resolution")
                    self.handle_playback_failure()
                    return
                if get_visibility("Window.IsTopMost(okdialog)"):
                    execute_builtin("SendClick(okdialog, 11)")
                    if self._is_queued_plugin_url():
                        self.notify_playback_never_started()
                    return
                plugin_start_wait_ms += PLUGIN_START_POLL_INTERVAL_MS
                if not start_failure_notified and self._plugin_start_failure_detected(
                    plugin_start_wait_ms
                ):
                    start_failure_notified = True
                    kodilog(
                        f"[PLAYER] playback did not start within "
                        f"{PLUGIN_START_FAILURE_TIMEOUT_MS}ms and no resolution is in progress",
                        level=xbmc.LOGWARNING,
                    )
                    self.notify_playback_never_started()
                sleep(PLUGIN_START_POLL_INTERVAL_MS)
            kodilog("[PLAYER] monitor: video started playing, entering main loop")
            if timing is not None:
                timing.mark("kodi_playing")
                timing.finish("playing")

            # Once playing, initialize streams and subtitles
            self.select_audio_stream()
            self.handle_subtitle_selection()
            self.handle_playback_start()

            if self.pause_overlay_enabled:
                size_thread = Thread(target=self._resolve_media_size)
                size_thread.daemon = True
                size_thread.start()

            # Fetch IntroDB segments in background if enabled
            if self.skip_intro_enabled and self.data.get("mode") == "tv":
                introdb_thread = Thread(target=self.fetch_introdb_segments)
                introdb_thread.daemon = True
                introdb_thread.start()
            else:
                kodilog(
                    "Skip intro: background fetch not started "
                    f"(enabled={self.skip_intro_enabled}, mode={self.data.get('mode')})",
                    level=xbmc.LOGINFO,
                )

            # Fetch stinger info in background if enabled
            if get_setting("stinger_notifications_enabled") and self.data.get("mode") == "movies":
                stinger_thread = Thread(target=self.fetch_stinger_info)
                stinger_thread.daemon = True
                stinger_thread.start()

            # Monitor loop
            while self.isPlayingVideo():
                if not self._owns_playback_session():
                    self._was_superseded = True
                    kodilog("[PLAYER] monitor superseded by a newer playback session")
                    return
                self.update_playback_progress()
                self.handle_trakt_pause_resume()
                self.update_pause_overlay()
                self.check_autoscrape_threshold()

                if not ensure_dialog_closed:
                    ensure_dialog_closed = True
                    self.playback_close_dialogs()

                self.check_next_dialog()
                self.check_skip_intro()
                self.check_stinger_notification()

                # Handle pending next-episode action from dialog
                if self._consume_next_dialog_action():
                    self._handle_next_dialog_action()

                sleep(1000)

            self.handle_playback_stop()
            kodilog("[PLAYER] monitor: main loop exited, handle_playback_stop completed")

        except Exception:
            self.kill_dialog()
        finally:
            self.pause_overlay.hide()
            if timing is not None:
                timing.finish("not_started")
            if self._owns_playback_session():
                kodilog("[PLAYER] monitor: owner cleanup for playback session")
                self.clear_playback_properties()
                self._release_playback_session()
            else:
                kodilog("[PLAYER] monitor: superseded session; skipping global cleanup")
        kodilog("[PLAYER] monitor: exiting")

    def handle_subtitles(self, list_item):
        # Skip subtitle handling during autoplay unless subtitles can be handled without dialogs.
        if self.data.get("autoplay") and not self.data.get("stream_subtitles"):
            kodilog("Autoplay mode: skipping subtitle handling")
            return

        self.subtitles_found = False
        subtitles_path = self.data.get("subtitles_path", [])
        if subtitles_path or get_property("search_subtitles"):
            list_item.setSubtitles(subtitles_path)
            self.setSubtitleStream(0)
            self.subtitles_found = True
        elif get_setting("stremio_subtitle_enabled"):
            try:
                from lib.clients.subtitle.submanager import SubtitleManager

                auto_select = self.data.get("autoplay") or subtitle_automation_enabled()
                subtitle_manager = SubtitleManager(self.data, self.notification)
                subs_paths = subtitle_manager.fetch_subtitles(auto_select=auto_select)
                if not subs_paths:
                    kodilog("No subtitles found, skipping subtitle loading")
                    self.subtitles_found = False
                    return
                list_item.setSubtitles(subs_paths)
                self.setSubtitleStream(0)
                self.subtitles_found = True
            except Exception as e:
                kodilog(f"Error loading subtitles: {e}")
                self.subtitles_found = False
        elif subtitle_automation_enabled():
            sub_language = str(get_setting("subtitle_language"))
            if sub_language and sub_language.lower() != "None":
                self.lang_code = get_language_code(sub_language)
        else:
            kodilog("No subtitle handling method selected, skipping subtitle loading")

    def handle_subtitle_selection(self):
        """
        Handles subtitle activation and selection logic after playback starts.
        """
        auto_select_enabled = subtitle_automation_enabled()
        stremio_subtitle_enabled = get_setting("stremio_subtitle_enabled")
        search_subtitles = get_property("search_subtitles")
        if self.subtitles_found or stremio_subtitle_enabled or search_subtitles:
            self.showSubtitles(True)
            if self.subtitles_found:
                self.notification(translation(90257), time=2000)
                clear_property("search_subtitles")

                # Auto-select subtitle by language if enabled (runs BEFORE return)
                if auto_select_enabled:
                    _, _, subtitles = self.get_player_streams()
                    kodilog(f"Available subtitles: {subtitles}", level=xbmc.LOGDEBUG)
                    for sub in subtitles:
                        if self.lang_code == sub.get("language") and sub.get("isforced") is False:
                            self.setSubtitleStream(sub["index"])
                            self.showSubtitles(True)
                            break

            return

        if auto_select_enabled:
            _, _, subtitles = self.get_player_streams()
            kodilog(f"Available subtitles: {subtitles}", level=xbmc.LOGDEBUG)
            for sub in subtitles:
                if self.lang_code == sub.get("language") and sub.get("isforced") is False:
                    self.setSubtitleStream(sub["index"])
                    self.showSubtitles(True)
                    break

        elif not (stremio_subtitle_enabled or auto_select_enabled):
            kodilog("Auto subtitle selection disabled")
            self.showSubtitles(False)

    def select_audio_stream(self):
        """
        Handles automatic audio stream selection based on user settings.
        """
        auto_audio_enabled = get_setting("auto_audio")
        auto_audio_language = str(get_setting("auto_audio_language"))
        if auto_audio_enabled and auto_audio_language and auto_audio_language.lower() != "none":
            sleep(500)
            audio_streams = self.getAvailableAudioStreams()
            if audio_streams or len(audio_streams) > 0:
                lang_code = get_language_code(auto_audio_language)
                for stream_lang in audio_streams:
                    if stream_lang == lang_code:
                        self.setAudioStream(audio_streams.index(stream_lang))
                        break

    def _is_queued_plugin_url(self) -> bool:
        return str(self.url or "").startswith("plugin://")

    def _plugin_start_failure_detected(self, wait_ms: int) -> bool:
        """Return True when a queued plugin:// URL has silently failed to start."""
        if not self._is_queued_plugin_url():
            return False
        if wait_ms < PLUGIN_START_FAILURE_TIMEOUT_MS:
            return False
        # The client declares it is working: trust it for as long as it says so.
        if any(get_visibility(condition) for condition in PLUGIN_START_DIALOG_CONDITIONS):
            return False
        # Kodi is really buffering, which is progress rather than a stuck open.
        if get_visibility("Player.Caching"):
            return False
        # HasMedia alone is ambiguous: give Kodi a bounded window to start decoding.
        media_within_grace = get_visibility("Player.HasMedia") and wait_ms < (
            PLUGIN_START_FAILURE_TIMEOUT_MS + PLUGIN_START_MEDIA_GRACE_MS
        )
        return not media_within_grace

    def notify_playback_never_started(self):
        try:
            notification(translation(91059), time=5000)
        except Exception as e:
            kodilog(f"Error notifying playback start failure: {e}")

    def handle_playback_failure(self):
        if self.on_error:
            # ResolverWindow owns its UI lifecycle. Let its error callback close
            # only the resolver so SourceSelect remains open underneath.
            self.on_error()
        else:
            self.kill_dialog()
        self.stop()

    def handle_playback_start(self):
        try:
            if self.getTotalTime() not in total_time_errors and get_visibility(
                video_fullscreen_check
            ):
                self._apply_simkl_resume()
                self._apply_trakt_resume()
                self._apply_nuvio_resume()
                self._apply_resume_percent()
                if self.on_started:
                    self.on_started()
        except Exception as e:
            kodilog(f"Error in handle_playback_start: {e}")

    def _resolve_media_size(self):
        try:
            size = get_file_size(self.getPlayingFile())
        except Exception as e:
            kodilog(f"Pause overlay: could not get playing file: {e}")
            size = 0
        if not size:
            # Stremio sources carry the exact file size; a torrent size only matches
            # the played file when the torrent isn't a pack.
            size = self.data.get("size") or (
                0 if self.data.get("is_pack") else self.data.get("source_size")
            )
        self.media_size = size or 0
        kodilog(f"Pause overlay: media size={self.media_size}")

    def update_pause_overlay(self):
        if not self.pause_overlay_enabled:
            return
        if not get_visibility("Player.Paused"):
            self.pause_overlay.hide()
            return
        if not self.pause_overlay.visible:
            video, audio = get_current_streams()
            self.pause_overlay.show(
                *build_overlay_lines(self.media_size, self.total_time, video, audio)
            )

    def update_playback_progress(self):
        try:
            self.total_time = self.getTotalTime()
            self.current_time = self.getTime()
            if self.total_time and self.total_time > 0:
                self.watched_percentage = round(float(self.current_time / self.total_time * 100), 1)
                self.data["progress"] = self.watched_percentage
                self.data["current_time"] = self.current_time
                self.data["total_time"] = self.total_time
                self._simkl_resume_playback_observed = True
                self._trakt_resume_playback_observed = True
        except Exception as e:
            kodilog(f"Error updating playback progress: {e}")

    def check_autoscrape_threshold(self):
        try:
            if not getattr(self, "total_time", None) or self.total_time < 60:
                return
            if not getattr(self, "current_time", None):
                return
            if getattr(self, "autoscrape_started", False) is not False:
                return
            if not get_setting("autoscrape_next_episode", False):
                return
            if self.data.get("mode") != "tv":
                return

            threshold = int(get_setting("autoscrape_threshold", 70))
            if self.current_time >= (self.total_time * threshold / 100):
                self.autoscrape_started = True
                next_tv_data = self._get_next_episode_data()
                if not next_tv_data:
                    return
                thread = Thread(target=autoscrape_next_episode, args=(self.data, next_tv_data))
                thread.daemon = True
                thread.start()
        except Exception as e:
            kodilog(f"Error in check_autoscrape_threshold: {e}")

    def _skip_segment_types(self):
        segment_types = ["recap", "intro"]
        if self.skip_credits_enabled:
            segment_types.append("outro")
        return segment_types

    def _skip_segment_window_active(self):
        """True while playback sits inside a skip segment window.

        With manual skip (auto off) the skip dialog owns the screen for the
        whole window, so end-of-episode dialogs must defer to it. All skip
        state is read defensively: players built outside ``set_constants``
        (tests, alternative constructors) never had skip state.
        """
        if getattr(self, "skip_intro_auto", True) or not getattr(self, "skip_intro_segments", None):
            return False
        handled = getattr(self, "skip_intro_handled", None) or {}
        segments = self.skip_intro_segments

        current_ms = int((getattr(self, "current_time", 0) or 0) * 1000)
        if not current_ms:
            return False

        segment_types = ["recap", "intro"]
        if getattr(self, "skip_credits_enabled", False):
            segment_types.append("outro")

        for segment_type in segment_types:
            if handled.get(segment_type):
                continue

            segment = segments.get(segment_type)
            if not segment:
                continue

            start_ms = segment.get("start_ms") or 0
            end_ms = segment.get("end_ms")
            if end_ms is None:
                total_time = getattr(self, "total_time", 0) or 0
                if total_time <= 0:
                    continue
                end_ms = int(total_time * 1000)

            if start_ms <= current_ms <= end_ms:
                return True

        return False

    def check_next_dialog(self):
        try:
            # Only show PlayNext for TV series, never for movies
            if self.data.get("mode") != "tv":
                return

            if not getattr(self, "total_time", None) or self.total_time < 60:
                return
            if not getattr(self, "current_time", None):
                return
            if not getattr(self, "playback_started_properly", False):
                if self.current_time < 10:
                    self.playback_started_properly = True
                else:
                    return
            if self.current_time < (self.total_time * 0.5):
                return
            if self._skip_segment_window_active():
                # The skip dialog owns the screen while its window is active;
                # PlayNext fires once the window resolves (skip clicked,
                # auto-closed or passed).
                return

            use_percentage = get_setting("playnext_use_percentage", False)
            if use_percentage:
                percentage = int(get_setting("playnext_percentage", 95))
                if self.next_dialog and self.watched_percentage >= percentage:
                    self._open_next_dialog()
            else:
                time_left = int(self.total_time) - int(self.current_time)
                if self.next_dialog and time_left <= self.playing_next_time:
                    self._open_next_dialog()
        except Exception as e:
            kodilog(f"Error in check_next_dialog: {e}")

    def _open_next_dialog(self):
        """Open PlayNext with one resolved next episode payload."""
        try:
            next_tv_data = self._get_next_episode_data()
        except Exception as e:
            kodilog(f"[PLAYNEXT] Failed resolving next_tv_data for dialog: {e}")
            next_tv_data = None
        item_info = dict(self.data)
        if self._is_valid_next_tv_data(next_tv_data):
            self.data["next_tv_data"] = next_tv_data
            item_info["next_tv_data"] = next_tv_data
        xbmc.executebuiltin(action_url_run(name="run_next_dialog", item_info=item_info))
        self.next_dialog = False

    def _is_valid_next_tv_data(self, next_tv_data) -> bool:
        """Return True when next_tv_data identifies a positive non-current episode."""
        if not isinstance(next_tv_data, dict):
            return False
        try:
            season = int(next_tv_data.get("season"))
            episode = int(next_tv_data.get("episode"))
        except (TypeError, ValueError):
            return False
        if season <= 0 or episode <= 0:
            return False

        current_tv_data = self.data.get("tv_data") or {}
        try:
            current_season = int(current_tv_data.get("season"))
            current_episode = int(current_tv_data.get("episode"))
        except (TypeError, ValueError):
            return True
        return (season, episode) != (current_season, current_episode)

    def _authoritative_next_tv_data(self):
        """Prefer dialog/player next_tv_data, falling back to recalculation."""
        next_tv_data = self.data.get("next_tv_data")
        if self._is_valid_next_tv_data(next_tv_data):
            kodilog(f"[PLAYNEXT] Using authoritative next_tv_data {next_tv_data}")
            return next_tv_data

        next_tv_data = self._get_next_episode_data()
        kodilog(f"[PLAYNEXT] _get_next_episode_data returned {next_tv_data}")
        if self._is_valid_next_tv_data(next_tv_data):
            self.data["next_tv_data"] = next_tv_data
            return next_tv_data
        return None

    def _check_still_watching_threshold(self) -> bool:
        """Check consecutive autoplay count and prompt 'Still Watching?' dialog.

        Returns True if the user stopped (caller should abort), False to continue.
        """
        threshold = int(get_setting("playnext_threshold", 0))
        if threshold <= 0:
            return False

        count_str = get_property("jacktook_consecutive_autoplays")
        try:
            count = int(count_str) if count_str else 1
        except (ValueError, TypeError):
            count = 1

        if count >= threshold:
            from xbmcgui import Dialog

            confirmed = Dialog().yesno(
                "Still watching?",
                "You've watched several episodes in a row. Continue?",
                yeslabel="Continue",
                nolabel="Stop",
            )
            if not confirmed:
                clear_property("jacktook_consecutive_autoplays")
                clear_property("jacktook_next_dialog_action")
                return True
            count = 1
        else:
            count += 1

        set_property("jacktook_consecutive_autoplays", str(count))
        return False

    def _queue_elementum_pack_next(self, next_tv_data: dict) -> bool:
        """Queue the next episode from the currently selected Elementum pack."""
        next_data = build_elementum_pack_next_playback(self.data, next_tv_data)
        if not next_data:
            return False

        JacktookPLayer._nextep_queue.append({"data": next_data})
        kodilog(
            f"[PLAYNEXT] Queued same Elementum pack for "
            f"S{next_tv_data.get('season')}E{next_tv_data.get('episode')}"
        )
        self.stop()
        clear_property("jacktook_next_dialog_action")
        return True

    def _queue_from_autoscrape_cache(self, next_tv_data: dict, ids: dict) -> bool:
        """Queue resolved autoplay data or raw results for manual selection."""
        id_value = ids.get("original_id") or ids.get("imdb_id") or ids.get("tmdb_id")
        if id_value is None:
            return False

        cache_key = get_autoscrape_cache_key(
            id_value, next_tv_data.get("season"), next_tv_data.get("episode")
        )
        results_cache_key = get_autoscrape_results_cache_key(
            id_value, next_tv_data.get("season"), next_tv_data.get("episode")
        )

        from lib.utils.kodi.settings import auto_play_enabled

        if auto_play_enabled():
            cached_data = cache.get(cache_key)
            if not cached_data:
                kodilog(f"[PLAYNEXT] Autoscrape resolved cache MISS for key={cache_key}")
                return False

            entry_data = dict(cached_data)
            entry_data["autoplay"] = True
            entry_data["playnext_context"] = True
            JacktookPLayer._nextep_queue.append({"data": entry_data})
            kodilog("[PLAYNEXT] Queued autoplay from cache, stopping player")
        else:
            cached_results = cache.get(results_cache_key)
            if not cached_results:
                kodilog(f"[PLAYNEXT] Autoscrape results cache MISS for key={results_cache_key}")
                return False

            entry_data = {
                "mode": self.data.get("mode", "tv"),
                "ids": ids,
                "tv_data": next_tv_data,
                "return_tv_data": self.data.get("tv_data", {}),
                "query": self.data.get("title", ""),
                "media_type": self.data.get("media_type", ""),
                "playnext_context": True,
            }
            JacktookPLayer._nextep_queue.append(
                {
                    "data": entry_data,
                    "results": cached_results,
                }
            )
            kodilog(
                f"[PLAYNEXT] Queued manual source select from cache "
                f"({len(cached_results)} sources), stopping player"
            )

        self.stop()
        clear_property("jacktook_next_dialog_action")
        return True

    def _handle_next_dialog_action(self):
        """Handle PlayNext using the dialog's logical next episode as authority.

        Kodi's PLAYLIST may still exist for playback mechanics, but it must not
        decide the PlayNext target here: a stale playlist item can drift from
        the `next_tv_data` shown by the dialog. Resolve the logical next episode
        first, then queue it from cache or via the silent background search.
        """
        kodilog(
            f"[PLAYNEXT] _handle_next_dialog_action:"
            f" tv_data={self.data.get('tv_data')},"
            f" ids={self.data.get('ids')}"
        )

        if self._check_still_watching_threshold():
            return

        next_tv_data = self._authoritative_next_tv_data()
        if not next_tv_data:
            clear_property("jacktook_next_dialog_action")
            return

        ids = self.data.get("ids", {})

        # An explicit PlayNext click may reuse the exact pack selected by the
        # user. This is intentionally independent from global autoplay.
        if self._queue_elementum_pack_next(next_tv_data):
            return

        # Prefer the logical PlayNext queue paths over Kodi PLAYLIST advance.
        # PLAYLIST fallback is intentionally not consulted before next_tv_data.
        if self._queue_from_autoscrape_cache(next_tv_data, ids):
            return  # Cache hit → queued → player.stop() called

        # No cache: fire silent background search thread for the same target.
        kodilog("[PLAYNEXT] No cache, firing silent background search")
        item_data = {
            "ids": ids,
            "title": self.data.get("title", ""),
            "mode": self.data.get("mode", ""),
            "media_type": self.data.get("media_type", ""),
        }
        Thread(target=self._background_search_and_queue, args=(item_data, next_tv_data)).start()
        clear_property("jacktook_next_dialog_action")

    def _background_search_and_queue(self, item_data: dict, next_tv_data: dict) -> None:
        """Search silently in background, queue result, then stop player"""
        from lib.utils.player.utils import autoscrape_next_episode

        try:
            kodilog("[PLAYNEXT] Background search starting (silent)")
            autoscrape_next_episode(item_data, next_tv_data, force=True)
            kodilog("[PLAYNEXT] Background search complete, checking cache")

            ids = item_data.get("ids", {})
            # Check cache again — autoscrape_next_episode populates it
            self._queue_from_autoscrape_cache(next_tv_data, ids)
        except Exception as e:
            kodilog(f"[PLAYNEXT] Background search error: {e}")

    def _validate_next_episode_inputs(self):
        """Validate that we have the data needed to find the next episode.

        Returns (tmdb_id, season, episode) or None.
        """
        if self.data.get("mode") != "tv":
            return None

        ids = self.data.get("ids") or {}
        tmdb_id = ids.get("tmdb_id")
        if not tmdb_id:
            return None

        tv_data = self.data.get("tv_data") or {}
        season = tv_data.get("season")
        episode = tv_data.get("episode")
        if season is None or episode is None:
            return None

        try:
            season = int(season)
            episode = int(episode)
        except (TypeError, ValueError):
            return None

        return tmdb_id, season, episode

    def _fetch_season_episodes(self, tmdb_id: str, season: int) -> Optional[list]:
        """Fetch episode list for a given season from TMDB. Returns list or None."""
        season_details = tmdb_get("season_details", {"id": tmdb_id, "season": season})
        if not season_details or not hasattr(season_details, "episodes"):
            return None
        episodes = getattr(season_details, "episodes", [])
        return episodes or None

    def _advance_across_season_boundary(
        self, tmdb_id: str, season: int, episode: int, episodes: list, tv_details
    ) -> Optional[tuple]:
        """Calculate the next episode position, crossing season boundary if needed.

        Returns (next_season, next_episode, search_episodes) or None if at series end.
        """
        max_episode = max(
            (getattr(ep, "episode_number", 0) for ep in episodes),
            default=0,
        )

        next_season = season
        next_episode = episode + 1

        if episode < max_episode:
            return next_season, next_episode, episodes

        # Season boundary: advance to next season
        # TMDB's number_of_seasons INCLUDES season 0 (specials), so we count
        # only seasons with season_number > 0 from the seasons list instead.
        all_seasons = getattr(tv_details, "seasons", None)
        if all_seasons:
            real_seasons = {
                s.season_number for s in all_seasons if getattr(s, "season_number", 0) > 0
            }
            max_season = max(real_seasons) if real_seasons else 1
        else:
            max_season = getattr(tv_details, "number_of_seasons", 1) or 1
        if season >= max_season:
            return None

        next_season = season + 1
        next_episode = 1
        next_episodes = self._fetch_season_episodes(tmdb_id, next_season)
        if not next_episodes:
            return None

        return next_season, next_episode, next_episodes

    def _find_next_episode_by_number(self, episodes: list, target_episode: int):
        """Find episode by number, checking air_date is not in the future.

        Returns the episode object or None.
        """
        for ep in episodes:
            if getattr(ep, "episode_number", 0) != target_episode:
                continue
            air_date = getattr(ep, "air_date", None)
            if air_date:
                try:
                    parts = air_date.split("-")
                    ep_date = date(int(parts[0]), int(parts[1]), int(parts[2]))
                    if date.today() < ep_date:
                        return None
                except (ValueError, IndexError):
                    pass
            return ep
        return None

    def _get_next_episode_data(self):
        """Return next_tv_data dict for the next aired episode, or None."""
        kodilog(
            f"[PLAYNEXT] _get_next_episode_data: mode={self.data.get('mode')}, "
            f"tv_data={self.data.get('tv_data')}, ids={self.data.get('ids')}"
        )

        inputs = self._validate_next_episode_inputs()
        if not inputs:
            kodilog("[PLAYNEXT] _get_next_episode_data: missing required inputs, returning None")
            return None
        tmdb_id, season, episode = inputs
        kodilog(
            f"[PLAYNEXT] _get_next_episode_data: tmdb_id={tmdb_id},"
            f" season={season}, episode={episode}"
        )

        tv_details = tmdb_get("tv_details", tmdb_id)
        if not tv_details:
            kodilog("[PLAYNEXT] _get_next_episode_data: tv_details fetch failed, returning None")
            return None

        episodes = self._fetch_season_episodes(tmdb_id, season)
        if not episodes:
            kodilog(
                "[PLAYNEXT] _get_next_episode_data: no episodes found for"
                " current season, returning None"
            )
            return None

        pos = self._advance_across_season_boundary(tmdb_id, season, episode, episodes, tv_details)
        if not pos:
            kodilog(
                "[PLAYNEXT] _get_next_episode_data: at series end or"
                " boundary fetch failed, returning None"
            )
            return None
        next_season, next_episode, search_episodes = pos

        next_ep = self._find_next_episode_by_number(search_episodes, next_episode)
        if not next_ep:
            kodilog(
                "[PLAYNEXT] _get_next_episode_data: next episode not found"
                " or not yet aired, returning None"
            )
            return None

        result = {
            "name": getattr(next_ep, "name", ""),
            "episode": next_episode,
            "season": next_season,
        }
        kodilog(f"[PLAYNEXT] _get_next_episode_data returning: {result}")
        return result

    def handle_playback_stop(self):
        kodilog("[PLAYER] handle_playback_stop entered")
        self._sync_yamtrack_watched()
        self._queue_nuvio_progress_sync()
        if self._is_trakt_scrobble_enabled():
            try:
                TraktAPI().scrobble.trakt_stop_scrobble(self.data)
            except Exception as e:
                self._log_trakt_playback_failure("stop scrobble", e)
            self._is_trakt_scrobble_active = False
        if getattr(self, "_is_simkl_scrobble_active", False):
            if self._is_simkl_scrobble_enabled():
                self._queue_simkl_scrobble("stop")
            self._is_simkl_scrobble_active = False
        if getattr(self, "_is_floppy_scrobble_active", False):
            if self._is_floppy_scrobble_enabled():
                self._queue_floppy_scrobble("stop")
            self._is_floppy_scrobble_active = False
        self._delete_completed_simkl_playback()
        self._delete_completed_trakt_playback()

        if not self._is_trakt_tracking_excluded():
            set_watched_file(self.data)

        close_busy_dialog()
        clear_property("jacktook_next_dialog_action")
        kodilog("[PLAYER] handle_playback_stop completed")

    def _queue_nuvio_progress_sync(self):
        try:
            if not is_nuvio_progress_sync_enabled():
                return
            data = dict(self.data)
            data["ids"] = dict(self.data.get("ids") or {})
            data["tv_data"] = dict(self.data.get("tv_data") or {})
            thread = Thread(target=self._send_nuvio_progress, args=(data,))
            thread.daemon = True
            thread.start()
        except Exception as error:
            kodilog(
                f"[NUVIO] playback sync queue failed; continuing playback ({type(error).__name__})"
            )

    @staticmethod
    def _send_nuvio_progress(data):
        try:
            NuvioClient().push_watch_progress(data)
        except Exception as error:
            kodilog(f"[NUVIO] playback sync failed; continuing playback ({type(error).__name__})")

    def _apply_nuvio_resume(self):
        if getattr(self, "_nuvio_resume_applied", False):
            return
        try:
            progress = float(self.data.get("nuvio_resume_percent"))
            total_time = float(self.getTotalTime())
        except (TypeError, ValueError):
            return
        if progress <= 0 or progress >= 95 or total_time <= 0:
            return
        try:
            self.seekTime(total_time * progress / 100)
            self.playback_started_properly = True
            self._nuvio_resume_applied = True
        except Exception as error:
            kodilog(f"[NUVIO] resume seek failed; continuing playback ({type(error).__name__})")

    def _apply_resume_percent(self):
        if getattr(self, "_resume_percent_applied", False):
            return
        try:
            progress = float(self.data.get("resume_percent"))
            total_time = float(self.getTotalTime())
        except (TypeError, ValueError):
            return
        if progress <= 0 or progress >= 95 or total_time <= 0:
            return
        try:
            self.seekTime(total_time * progress / 100)
            self.playback_started_properly = True
            self._resume_percent_applied = True
        except Exception as error:
            kodilog(f"[FLOPPY] resume seek failed; continuing playback ({type(error).__name__})")

    def _apply_simkl_resume(self):
        if getattr(self, "_simkl_resume_applied", False):
            return
        try:
            progress = float(self.data.get("simkl_resume_progress"))
            total_time = float(self.getTotalTime())
        except (TypeError, ValueError):
            return
        if progress <= 0 or progress >= 100 or total_time <= 0:
            return
        try:
            self.seekTime(total_time * progress / 100)
            self.playback_started_properly = True
            self._simkl_resume_applied = True
        except Exception as error:
            kodilog(f"[SIMKL] resume seek failed; continuing playback ({type(error).__name__})")

    def _delete_completed_simkl_playback(self):
        if getattr(self, "_simkl_playback_delete_attempted", False):
            return
        if not getattr(self, "_simkl_resume_playback_observed", False):
            return
        session_id = SimklClient._positive_integer(self.data.get("simkl_session_id"))
        try:
            completed = float(self.data.get("progress", 0)) >= 90
        except (TypeError, ValueError):
            completed = False
        if not session_id or not completed:
            return
        self._simkl_playback_delete_attempted = True
        thread = Thread(target=self._delete_simkl_playback, args=(session_id,))
        thread.daemon = True
        thread.start()

    @staticmethod
    def _delete_simkl_playback(session_id):
        try:
            SimklClient().delete_playback(session_id)
        except Exception as error:
            kodilog(f"[SIMKL] playback deletion failed; preserving resume ({type(error).__name__})")

    def _apply_trakt_resume(self):
        if getattr(self, "_trakt_resume_applied", False):
            return
        try:
            progress = float(self.data.get("trakt_resume_progress"))
            total_time = float(self.getTotalTime())
        except (TypeError, ValueError):
            return
        if progress <= 0 or progress >= 80 or total_time <= 0:
            return
        try:
            self.seekTime(total_time * progress / 100)
            self.playback_started_properly = True
            self._trakt_resume_applied = True
        except Exception as error:
            kodilog(f"Trakt resume seek failed; continuing playback ({type(error).__name__})")

    def _delete_completed_trakt_playback(self):
        if getattr(self, "_trakt_playback_delete_attempted", False):
            return
        if not getattr(self, "_trakt_resume_playback_observed", False):
            return
        playback_id = TraktScrobble._playback_positive_integer(self.data.get("trakt_playback_id"))
        try:
            completed = float(self.data.get("progress", 0)) >= 80
        except (TypeError, ValueError):
            completed = False
        if not playback_id or not completed:
            return
        self._trakt_playback_delete_attempted = True
        thread = Thread(target=self._delete_trakt_playback, args=(playback_id,))
        thread.daemon = True
        thread.start()

    @staticmethod
    def _delete_trakt_playback(playback_id):
        try:
            TraktAPI().scrobble.delete_playback(playback_id)
        except Exception as error:
            kodilog(f"Trakt playback deletion failed; preserving resume ({type(error).__name__})")

    def _sync_yamtrack_watched(self):
        if getattr(self, "_yamtrack_stop_attempted", False):
            return
        if self._is_live_tv() or self.data.get("is_informational_placeholder"):
            return
        try:
            progress = float(self.data.get("progress") or 0)
        except (TypeError, ValueError):
            return
        if progress < 90:
            return

        self._yamtrack_stop_attempted = True
        try:
            from lib.clients.yamtrack import send_watched_state

            send_watched_state(self.data)
        except Exception as error:
            kodilog(f"[YAMTRACK] Playback sync failed ({type(error).__name__})")

    def build_playlist(self):
        next_tv_data = self._get_next_episode_data()
        kodilog(f"[PLAYNEXT] build_playlist: next_tv_data={next_tv_data}")
        if not next_tv_data:
            return

        ids = self.data.get("ids") or {}
        episode_name = next_tv_data.get("name", "")
        label = f"{next_tv_data.get('season')}x{next_tv_data.get('episode')}. {episode_name}"
        query = self.data.get("title", "")

        if get_setting("autoscrape_next_episode", False):
            url = build_url(
                "play_autoscraped",
                mode=self.data["mode"],
                query=query,
                ids=ids,
                tv_data=next_tv_data,
                preferred_group=self.preferred_group,
                autoplay_context=str(AUTOPLAY_CONTEXT_NEXT_EPISODE),
            )
        else:
            url = build_url(
                "search",
                mode=self.data["mode"],
                query=query,
                ids=ids,
                tv_data=next_tv_data,
                rescrape=True,
                preferred_group=self.preferred_group,
                autoplay_context=str(AUTOPLAY_CONTEXT_NEXT_EPISODE),
                skip_cancel_on_back=True,
            )

        # Deduplication: Check if this URL is already in the playlist
        for i in range(self.PLAYLIST.size()):
            if self.PLAYLIST[i].getPath() == url:
                kodilog(f"[PLAYNEXT] build_playlist: duplicate URL, skipping: {url}")
                return

        kodilog(f"[PLAYNEXT] build_playlist: adding to PLAYLIST label={label}, url={url}")

        list_item = ListItem(label=label)
        list_item.setPath(url)
        list_item.setProperty("IsPlayable", "true")

        self.PLAYLIST.add(url=url, listitem=list_item)

    def kill_dialog(self):
        close_all_dialog()

    def playback_close_dialogs(self):
        close_all_dialog()

    def set_constants(self, data):
        self.PLAYLIST.clear()
        if not (data.get("playnext_context") or data.get("autoplay")):
            clear_property("jacktook_consecutive_autoplays")
        self.data = data
        self.url = self.data["url"] = redirect_cached_playback_url(self.data["url"])
        self.watched_percentage = self.data.get("progress", 0.0)
        self.total_time = 0
        self.current_time = 0
        self.playback_started_properly = False
        self.autoscrape_started = False
        self.next_dialog = get_setting("playnext_dialog_enabled")
        self._is_trakt_scrobble_active = False
        self._is_simkl_scrobble_active = False
        self._is_floppy_scrobble_active = False
        self._playback_was_paused = False
        self._yamtrack_stop_attempted = False
        self._simkl_resume_applied = False
        self._simkl_resume_playback_observed = False
        self._simkl_playback_delete_attempted = False
        self._was_superseded = False
        self._playback_error_detected = False
        self._resolution_status_property = None
        from lib.utils.general.utils import extract_release_group

        self.preferred_group = extract_release_group(self.data.get("title", ""))

        # Skip intro state
        self.skip_intro_enabled = get_setting("skip_intro_enabled")
        self.skip_intro_auto = get_setting("skip_intro_auto")
        self.skip_credits_enabled = get_setting("skip_credits_enabled")
        self.skip_intro_segments = None
        self.skip_intro_handled = {"intro": False, "recap": False, "outro": False}

        # Pause bitrate overlay state
        self.pause_overlay_enabled = get_setting("pause_bitrate_overlay", True)
        self.pause_overlay = PauseInfoOverlay()
        self.media_size = 0

        # Stinger notification state
        self.stinger_notified = False
        self.stinger_keywords = []
        self.has_stinger = False

    def fetch_introdb_segments(self):
        """Fetch segment data from IntroDB in a background thread."""
        try:
            ids = self.data.get("ids", {}) or {}
            tv_data = self.data.get("tv_data", {})
            season = tv_data.get("season")
            episode = tv_data.get("episode")

            if not any(ids.get(key) for key in ("tmdb_id", "tvdb_id", "imdb_id")):
                kodilog("Skip intro: Missing media IDs for IntroDB lookup", level=xbmc.LOGINFO)
                return
            if not season or not episode:
                kodilog("Skip intro: Missing season or episode", level=xbmc.LOGINFO)
                return

            from lib.clients.introdb import get_segments

            self.skip_intro_segments = get_segments(ids, season, episode)
            kodilog(f"IntroDB segments: {self.skip_intro_segments}", level=xbmc.LOGINFO)
            self._merge_aniskip_segments(ids, season, episode)
        except Exception as e:
            kodilog(f"Error fetching IntroDB segments: {e}")

    def _merge_aniskip_segments(self, ids, season, episode):
        """Fetch and merge AniSkip intervals into the segments of an anime playback.

        The anime signal is carried in the playback data by the search entry, so
        non-anime playbacks never resolve an anime route. AniSkip needs the real
        episode runtime in seconds (its API filters intervals by proximity to
        it), so the fetch waits bounded for the player duration; without it the
        IntroDB segments stand. Every step is best-effort: a failure keeps the
        IntroDB result untouched and never touches playback.
        """
        try:
            from lib.utils.general.utils import truthy_param

            if not truthy_param(self.data.get("anime")):
                return

            from lib.anime.stream_target import resolve_anime_route

            route = resolve_anime_route(ids, season, episode)
            mal_id = getattr(route, "mal_id", None)
            absolute = getattr(route, "absolute", None)
            try:
                mal_number = int(mal_id)
                absolute_episode = int(absolute)
            except (TypeError, ValueError):
                mal_number, absolute_episode = 0, 0
            if mal_number <= 0 or absolute_episode <= 0:
                kodilog(
                    "AniSkip: no usable anime route, keeping IntroDB segments",
                    level=xbmc.LOGINFO,
                )
                return

            total_time = 0.0
            for _ in range(20):
                total_time = getattr(self, "total_time", 0) or 0
                if total_time > 0:
                    break
                time.sleep(1)
            if total_time <= 0:
                kodilog(
                    "AniSkip: duration never known, keeping IntroDB segments",
                    level=xbmc.LOGINFO,
                )
                return

            from lib.anime.providers.aniskip import get_skip_times, merge_skip_segments

            aniskip_segments = get_skip_times(mal_number, absolute_episode, int(total_time))
            if not aniskip_segments:
                return

            merged = merge_skip_segments(self.skip_intro_segments, aniskip_segments)
            self.skip_intro_segments = merged
            kodilog(f"AniSkip merged segments: {sorted(merged)}", level=xbmc.LOGINFO)
        except Exception as e:
            kodilog(f"AniSkip merge failed: {e}")

    def check_skip_intro(self):
        try:
            if not self.skip_intro_enabled or not self.skip_intro_segments:
                return
            if not getattr(self, "current_time", None):
                return

            current_ms = int(self.current_time * 1000)

            segment_types = self._skip_segment_types()

            for segment_type in segment_types:
                if self.skip_intro_handled.get(segment_type):
                    continue

                segment = self.skip_intro_segments.get(segment_type)
                if not segment:
                    continue

                start_ms = segment.get("start_ms") or 0
                end_ms = segment.get("end_ms")

                # v3 open boundary: a null end_ms means "until the end of the
                # video"; resolve it against the runtime duration.
                if end_ms is None:
                    total_time = getattr(self, "total_time", 0) or 0
                    if total_time <= 0:
                        # Duration not known yet; retry on the next cycle.
                        continue
                    end_ms = int(total_time * 1000)

                end_sec = end_ms / 1000.0

                if start_ms <= current_ms <= end_ms:
                    self.skip_intro_handled[segment_type] = True

                    if self.skip_intro_auto:
                        kodilog(
                            f"Skip intro: auto-skipping {segment_type} at "
                            f"{current_ms / 1000:.1f}s "
                            f"(segment {start_ms / 1000:.1f}-{end_ms / 1000:.1f}s)",
                            level=xbmc.LOGINFO,
                        )
                        self.seekTime(end_sec)
                    else:
                        kodilog(
                            f"Skip intro: showing {segment_type} skip dialog at "
                            f"{current_ms / 1000:.1f}s "
                            f"(segment {start_ms / 1000:.1f}-{end_ms / 1000:.1f}s)",
                            level=xbmc.LOGINFO,
                        )
                        label = translation(SKIP_SEGMENT_LABEL_IDS.get(segment_type, 90160))
                        resolved_segment = dict(segment)
                        resolved_segment["end_ms"] = end_ms
                        resolved_segment["end_sec"] = end_sec
                        xbmc.executebuiltin(
                            action_url_run(
                                name="run_skip_intro_dialog",
                                segment_data=json_dumps(resolved_segment),
                                skip_label=label,
                            )
                        )
                # Deliberate: no "window already passed" lock. A playback that
                # resumes past a segment must be able to re-arm its button
                # when the user seeks back into the window; interactions that
                # consume the window (skip, dismiss, auto-seek) already mark
                # it handled above.
        except Exception as e:
            kodilog(f"Error in check_skip_intro: {e}")

    def fetch_stinger_info(self):
        """Fetch stinger keywords from TMDB in a background thread."""
        try:
            if not get_setting("stinger_notifications_enabled"):
                return
            if self.data.get("mode") != "movies":
                return

            ids = self.data.get("ids", {})
            tmdb_id = ids.get("tmdb_id")
            if not tmdb_id:
                kodilog("Stinger: Missing TMDB ID")
                return

            self.stinger_keywords = get_movie_keywords(tmdb_id)
            self.has_stinger = any(
                k.lower() in ("aftercreditsstinger", "duringcreditsstinger")
                for k in self.stinger_keywords
            )
            kodilog(f"Stinger keywords: {self.stinger_keywords}, has_stinger: {self.has_stinger}")
        except Exception as e:
            kodilog(f"Error fetching stinger info: {e}")

    def check_stinger_notification(self):
        try:
            if not get_setting("stinger_notifications_enabled"):
                return
            if not self.has_stinger or self.stinger_notified:
                return
            if not getattr(self, "total_time", None) or self.total_time < 60:
                return
            if not getattr(self, "current_time", None):
                return

            time_left = int(self.total_time) - int(self.current_time)
            stinger_notification_time = int(get_setting("stinger_notification_time", 180))

            if time_left <= stinger_notification_time:
                notification(translation(90183), time=5000)
                self.stinger_notified = True
        except Exception as e:
            kodilog(f"Error in check_stinger_notification: {e}")

    def clear_playback_properties(self):
        clear_property("script.trakt.ids")

    def add_external_trakt_scrolling(self):
        if self._is_trakt_tracking_excluded():
            return
        try:
            ids = self.data.get("ids", {})
            mode = self.data.get("mode")
            title = self.data.get("title", "")

            trakt_ids = {
                "tmdb": ids.get("tmdb_id"),
                "imdb": ids.get("imdb_id"),
                "slug": TraktLists().make_trakt_slug(title),
            }
            if mode == "tv":
                trakt_ids["tvdb"] = ids.get("tvdb_id")
            set_property("script.trakt.ids", json_dumps(trakt_ids))
        except Exception as e:
            self._log_trakt_playback_failure("metadata setup", e)

    def get_player_streams(self):
        activePlayers = '{"jsonrpc": "2.0", "method": "Player.GetActivePlayers", "id": 1}'
        json_query = xbmc.executeJSONRPC(activePlayers)
        json_response = loads(json_query)
        result = json_response.get("result")
        if not result or not isinstance(result, list) or not result:
            return None, {}, []
        playerid = result[0].get("playerid")
        if playerid is None:
            return None, {}, []
        details_query = {
            "jsonrpc": "2.0",
            "method": "Player.GetProperties",
            "params": {
                "properties": ["currentsubtitle", "subtitles"],
                "playerid": playerid,
            },
            "id": 1,
        }
        json_query = xbmc.executeJSONRPC(json_dumps(details_query))
        details = loads(json_query).get("result", {})
        return (
            playerid,
            details.get("currentsubtitle", {}),
            details.get("subtitles", []),
        )

    def ask_user_retry(self):
        dialog = Dialog()
        choice = dialog.yesno(
            translation(90629),
            translation(90630),
            yeslabel=translation(90631),
            nolabel=translation(90242),
        )
        if choice:
            try:
                self.play_video(make_listing(self.data))
            except Exception as e:
                kodilog(f"Retry failed: {e}")
                self.run_error(e)
        else:
            self.cancel_playback()
            notification("Playback Cancelled", time=2000)

    def mark_watched(self, data):
        if self._is_trakt_tracking_excluded():
            return
        set_watched_file(data)

    def _is_live_tv(self):
        return bool(self.data.get("is_live_tv"))

    def _is_trakt_tracking_excluded(self):
        return (
            self._is_live_tv()
            or bool(self.data.get("is_informational_placeholder"))
            or not self._has_trakt_tracking_identity()
        )

    def _has_trakt_tracking_identity(self):
        ids = self.data.get("ids")
        if not isinstance(ids, dict) or not self._is_positive_integer(ids.get("tmdb_id")):
            return False

        mode = self.data.get("mode")
        if mode == "movies":
            return True
        if mode != "tv":
            return False

        tv_data = self.data.get("tv_data")
        return isinstance(tv_data, dict) and all(
            self._is_positive_integer(tv_data.get(key)) for key in ("season", "episode")
        )

    def _is_simkl_tracking_excluded(self):
        return (
            self._is_live_tv()
            or bool(self.data.get("is_informational_placeholder"))
            or not self._has_simkl_tracking_identity()
        )

    def _has_simkl_tracking_identity(self):
        ids = self.data.get("ids")
        if not isinstance(ids, dict) or not self._is_positive_integer(ids.get("tmdb_id")):
            return False
        mode = self.data.get("mode")
        if mode == "movies":
            return True
        if mode != "tv":
            return False
        tv_data = self.data.get("tv_data")
        return (
            isinstance(tv_data, dict)
            and self._is_non_negative_integer(tv_data.get("season"))
            and self._is_positive_integer(tv_data.get("episode"))
        )

    def _is_floppy_tracking_excluded(self):
        return (
            self._is_live_tv()
            or bool(self.data.get("is_informational_placeholder"))
            or not self._has_floppy_tracking_identity()
        )

    def _has_floppy_tracking_identity(self):
        ids = self.data.get("ids")
        if not isinstance(ids, dict) or not self._is_positive_integer(ids.get("tmdb_id")):
            return False
        mode = self.data.get("mode")
        if mode == "movies":
            return True
        if mode != "tv":
            return False
        tv_data = self.data.get("tv_data")
        return (
            isinstance(tv_data, dict)
            and self._is_non_negative_integer(tv_data.get("season"))
            and self._is_positive_integer(tv_data.get("episode"))
        )

    @staticmethod
    def _is_positive_integer(value):
        if isinstance(value, bool):
            return False
        if isinstance(value, int):
            return value > 0
        return isinstance(value, str) and value.strip().isdigit() and int(value.strip()) > 0

    @staticmethod
    def _is_non_negative_integer(value):
        if isinstance(value, bool):
            return False
        if isinstance(value, int):
            return value >= 0
        return isinstance(value, str) and value.strip().isdigit()

    def _log_trakt_playback_failure(self, action, error):
        ids = self.data.get("ids") or {}
        kodilog(
            f"[TRAKT] {action} failed; continuing playback "
            f"(mode={self.data.get('mode')!r}, tmdb_id={ids.get('tmdb_id')!r}): {error}"
        )

    def cancel_playback(self):
        kodilog("[PLAYER] cancel_playback called")
        self._cleanup_playback_session()
        try:
            setResolvedUrl(get_addon_handle(), False, ListItem(offscreen=True))
        except Exception as e:
            kodilog(
                f"setResolvedUrl failed in cancel_playback (expected when using direct play): {e}"
            )
        self.stop()

    def _cleanup_playback_session(self):
        kodilog("[PLAYER] _cleanup_playback_session: clearing PLAYLIST, closing dialogs")
        self.PLAYLIST.clear()
        close_busy_dialog()
        close_all_dialog()

    def run_error(self, e: Exception):
        notification("Playback Failed", time=3500)
        if self.on_error:
            self.on_error()
        self.cancel_playback()
        self.clear_playback_properties()
