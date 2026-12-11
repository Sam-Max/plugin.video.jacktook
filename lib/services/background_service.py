import os
from threading import Lock, Thread
from time import monotonic, time

import xbmc
import xbmcaddon
import xbmcvfs

from lib.api.nuvio_store import setup_nuvio_database
from lib.api.trakt.base_cache import setup_databases
from lib.services.maintenance import PAUSE_SERVICES_PROP, MaintenanceService
from lib.services.nuvio_sync import NuvioSyncService
from lib.services.preloader import StartupPreloader
from lib.services.simkl_sync import SimklSyncService
from lib.services.trakt_sync import TraktSyncService
from lib.torrent_library.daemon_settings import sync_daemon_settings
from lib.torrserver_builtin import BuiltinTorrServer, platform_key
from lib.updater import updates_check_addon
from lib.utils.general.utils import (
    builtin_torrserver_enabled,
    get_builtin_torrserver_port,
    migrate_jacktorr_connection,
)
from lib.utils.kodi.settings import update_delay
from lib.utils.kodi.utils import (
    ADDON,
    ADDON_PROFILE_PATH,
    ADDON_VERSION,
    clear_cached_settings,
    clear_property,
    dialog_ok,
    get_kodi_version,
    get_property_no_fallback,
    get_setting,
    kodilog,
    notification,
    set_property_no_fallback,
    set_setting,
    translatePath,
    translation,
)

first_run_update_prop = "jacktook.first_run_update"
pause_services_prop = PAUSE_SERVICES_PROP

_BUILTIN_ECHO_INTERVAL = 5
_BUILTIN_STABLE_AFTER = 60
_BUILTIN_CRASH_LIMIT = 4
_BUILTIN_MAX_RETRY_DELAY = 4
_BUILTIN_ERROR_LOG_INTERVAL = 30


class CheckKodiVersion:
    def run(self):
        kodilog("Checking Kodi version...")
        if get_kodi_version() < 20:
            dialog_ok(
                heading=xbmcaddon.Addon().getAddonInfo("name"),
                line1=translation(90559),
            )


class DatabaseSetup:
    def run(self):
        setup_databases()
        setup_nuvio_database()


class UpdateCheck:
    def run(self):
        kodilog("Update Check Service Started...", level=xbmc.LOGINFO)
        if get_property_no_fallback(first_run_update_prop) == "true":
            kodilog("Update check already performed, skipping...", level=xbmc.LOGINFO)
            return

        try:
            end_pause = time() + update_delay()
            monitor = xbmc.Monitor()
            player = xbmc.Player()

            while not monitor.abortRequested():
                while time() < end_pause:
                    monitor.waitForAbort(1)
                while player.isPlayingVideo():
                    monitor.waitForAbort(1)
                set_property_no_fallback(first_run_update_prop, "true")
                updates_check_addon(automatic=True)
                break

            kodilog("Update Check Service Finished", level=xbmc.LOGINFO)
        except Exception as e:
            kodilog(e, level=xbmc.LOGERROR)


def TMDBHelperAutoInstall():
    jacktook_select_path = "special://home/addons/plugin.video.jacktook/jacktook.select.json"

    if not xbmcvfs.exists(jacktook_select_path):
        kodilog("jacktook.select.json file not found!", level=xbmc.LOGERROR)
        return

    target_addons = [
        "plugin.video.themoviedb.helper",
        "plugin.video.tmdb.bingie.helper",
    ]

    source_content = _read_text_file(jacktook_select_path)
    if source_content is None:
        kodilog("Unable to read bundled jacktook.select.json", level=xbmc.LOGERROR)
        return

    for addon_id in target_addons:
        try:
            _ = xbmcaddon.Addon(addon_id)
        except RuntimeError:
            kodilog(
                f"{addon_id} addon not found, skipping auto-install.",
                level=xbmc.LOGINFO,
            )
            continue

        tmdb_helper_path = (
            f"special://home/addons/{addon_id}/resources/players/jacktook.select.json"
        )

        target_content = _read_text_file(tmdb_helper_path)
        if target_content == source_content:
            continue

        target_dir = os.path.dirname(translatePath(tmdb_helper_path))
        if target_dir and not xbmcvfs.exists(target_dir):
            xbmcvfs.mkdirs(target_dir)

        if xbmcvfs.exists(tmdb_helper_path):
            xbmcvfs.delete(tmdb_helper_path)

        ok = xbmcvfs.copy(jacktook_select_path, tmdb_helper_path)
        if ok:
            kodilog(
                f"Installed or updated jacktook.select.json file for {addon_id}!",
                level=xbmc.LOGINFO,
            )
        else:
            kodilog(
                f"Error installing jacktook.select.json file for {addon_id}!",
                level=xbmc.LOGERROR,
            )


def _read_text_file(path):
    translated_path = translatePath(path)
    if not translated_path or not os.path.exists(translated_path):
        return None

    try:
        with open(translated_path, encoding="utf-8") as file_obj:
            return file_obj.read()
    except OSError as error:
        kodilog(f"Failed to read {path}: {error}", level=xbmc.LOGERROR)
        return None


class DownloaderSetup:
    def run(self):
        download_dir = get_setting("download_dir")
        translated_path = translatePath(download_dir)
        if not xbmcvfs.exists(translated_path):
            xbmcvfs.mkdir(translated_path)


class DebridExpirationCheck:
    def run(self):
        kodilog("Debrid Expiration Check Service Started...", level=xbmc.LOGINFO)
        if not get_setting("debrid_expiration_enabled"):
            return

        try:
            threshold = int(get_setting("debrid_expiration_threshold", 3))

            def notify_expiration(name, days):
                from lib.utils.kodi.utils import notification, translation

                if days == 0:
                    msg = translation(90231) % name
                else:
                    msg = translation(90230) % (name, days)
                notification(msg, time=5000)

            if get_setting("real_debrid_enabled") and get_setting("real_debrid_token"):
                from lib.api.debrid.realdebrid import RealDebrid

                rd = RealDebrid(str(get_setting("real_debrid_token", "")))
                days = rd.days_remaining()
                if days is not None and days <= threshold:
                    notify_expiration("Real-Debrid", days)

            alldebrid_token = get_setting("alldebrid_token")
            if get_setting("alldebrid_enabled") and alldebrid_token:
                from lib.api.debrid.alldebrid import AllDebrid

                ad = AllDebrid(str(alldebrid_token))
                days = ad.days_remaining()
                if days is not None and days <= threshold:
                    notify_expiration("AllDebrid", days)

            if get_setting("torbox_enabled") and get_setting("torbox_token"):
                from lib.api.debrid.torbox import Torbox

                tb = Torbox(get_setting("torbox_token"))
                days = tb.days_remaining()
                if days is not None and days <= threshold:
                    notify_expiration("Torbox", days)

            if get_setting("premiumize_enabled") and get_setting("premiumize_token"):
                from lib.api.debrid.premiumize import Premiumize

                pm = Premiumize(str(get_setting("premiumize_token", "")))
                days = pm.days_remaining()
                if days is not None and days <= threshold:
                    notify_expiration("Premiumize", days)

            if get_setting("debrider_enabled") and get_setting("debrider_token"):
                from lib.api.debrid.debrider import Debrider

                db = Debrider(get_setting("debrider_token"))
                days = db.days_remaining()
                if days is not None and days <= threshold:
                    notify_expiration("Debrider", days)

        except Exception as e:
            kodilog(f"Error in DebridExpirationCheck: {e}", level=xbmc.LOGERROR)


class JacktookMOnitor(xbmc.Monitor):
    def __init__(self):
        # super() resolves through this class's MRO (base captured at import)
        # instead of re-reading the xbmc module attribute at call time; on
        # Kodi 22 beta that attribute was observed corrupted at runtime.
        super().__init__()
        self._builtin_lock = Lock()
        self._builtin = None
        self._builtin_endpoint = None
        self._builtin_desired_endpoint = None
        self._builtin_failed = False
        self._builtin_crashes = 0
        self._builtin_retry_at = 0.0
        self._builtin_ready_at = 0.0
        self._builtin_probe_at = 0.0

    def run(self):
        try:
            migrate_jacktorr_connection()
        except Exception as error:
            kodilog(f"JackTorr connection migration failed: {error}", level=xbmc.LOGERROR)
        self.startServices()
        try:
            # Linux's parent-death signal follows the thread that started the
            # child. Reconcile here, never from a settings callback or worker.
            last_error = None
            log_again_at = 0.0
            while not self.abortRequested():
                try:
                    with self._builtin_lock:
                        self._sync_builtin_torrserver()
                    sync_daemon_settings(self._builtin)
                except Exception as error:
                    message = f"Built-in TorrServer reconciliation failed: {error}"
                    now = monotonic()
                    if message != last_error or now >= log_again_at:
                        kodilog(message, level=xbmc.LOGERROR)
                        last_error = message
                        log_again_at = now + _BUILTIN_ERROR_LOG_INTERVAL
                else:
                    last_error = None
                if self.abortRequested() or self.waitForAbort(1):
                    break
        finally:
            with self._builtin_lock:
                self._stop_builtin_torrserver()

    def _stop_builtin_torrserver(self):
        server = self._builtin
        if server is not None and server.started_by_us:
            server.stop()
            if server.started_by_us:
                # A failed stop must not orphan the owned server or allow
                # another one to start in parallel.
                return
        self._builtin = None
        self._builtin_endpoint = None

    def _desired_builtin_endpoint(self, platform):
        if platform is None or not builtin_torrserver_enabled():
            return None
        lan = (
            platform in {"android_arm", "android_arm64"}
            and ADDON.getSetting("builtin_torrserver_lan") == "true"
        )
        return get_builtin_torrserver_port(), lan

    def _record_builtin_crash(self):
        self._builtin_crashes += 1
        if self._builtin_crashes >= _BUILTIN_CRASH_LIMIT:
            self._builtin_failed = True
            message = "Built-in TorrServer: Linux child repeatedly exited"
            kodilog(message, level=xbmc.LOGERROR)
            notification(message)
            return
        delay = min(2 ** (self._builtin_crashes - 1), _BUILTIN_MAX_RETRY_DELAY)
        self._builtin_retry_at = monotonic() + delay
        kodilog(f"Built-in TorrServer: Linux child exited; retrying in {delay}s")

    def _sync_builtin_torrserver(self):
        platform = platform_key()
        endpoint = self._desired_builtin_endpoint(platform)
        if endpoint != self._builtin_desired_endpoint:
            self._builtin_desired_endpoint = endpoint
            self._builtin_failed = False
            self._builtin_crashes = 0
            self._builtin_retry_at = 0.0

        if endpoint is None or self._builtin_endpoint != endpoint:
            self._stop_builtin_torrserver()
        if endpoint is None:
            return

        now = monotonic()
        server = self._builtin
        if server is not None and self._builtin_endpoint == endpoint:
            if server.started_by_us:
                if server.owned_process_exited:
                    self._stop_builtin_torrserver()
                    if self._builtin is None and not self._builtin_failed:
                        self._record_builtin_crash()
                elif now - self._builtin_ready_at >= _BUILTIN_STABLE_AFTER:
                    self._builtin_crashes = 0
            elif now >= self._builtin_probe_at:
                self._builtin_probe_at = now + _BUILTIN_ECHO_INTERVAL
                if not server.is_running():
                    self._stop_builtin_torrserver()

        if self._builtin is not None or self._builtin_failed or now < self._builtin_retry_at:
            return
        self._start_builtin_torrserver(platform, endpoint)

    def _start_builtin_torrserver(self, platform, endpoint):
        port, lan = endpoint
        cancelled = False
        child_exited = False

        def abort_start():
            # Read settings directly; do not rely on the Kodi callback being
            # dispatched while this thread is busy downloading or probing.
            nonlocal cancelled
            cancelled = (
                cancelled or self.abortRequested()
                or self._desired_builtin_endpoint(platform) != endpoint
            )
            return cancelled

        def on_linux_exit():
            nonlocal child_exited
            child_exited = True

        data_dir = os.path.join(ADDON_PROFILE_PATH, "torrserver")
        try:
            server = BuiltinTorrServer(
                port=int(port),
                data_dir=data_dir,
                log_path=os.path.join(data_dir, "torrserver.log"),
                lan=lan,
                abort_requested=abort_start,
                on_linux_exit=on_linux_exit,
            )
        except ValueError as error:
            self._builtin_failed = True
            kodilog(f"Built-in TorrServer: {error}", level=xbmc.LOGERROR)
            return

        ready = False
        start_raised = False
        try:
            ready = server.start()
        except Exception as error:
            start_raised = True
            kodilog(f"Built-in TorrServer reconciliation failed: {error}", level=xbmc.LOGERROR)
        finally:
            if ready or server.started_by_us:
                # A failed start must not orphan a server that was launched.
                self._builtin = server
                self._builtin_endpoint = endpoint
        # A settings read may be what failed in start(); the next pass will
        # reconcile endpoint changes. Still honor cancellation and Kodi abort.
        aborted = self.abortRequested() if start_raised else abort_start()
        if cancelled or aborted:
            if self._builtin is server:
                self._stop_builtin_torrserver()
            return
        if start_raised and server.owned_process_exited:
            self._stop_builtin_torrserver()
            if self._builtin is not None:
                return  # Reconciliation will retry cleanup before counting the crash.
            child_exited = True
        if ready:
            self._builtin_ready_at = monotonic()
            self._builtin_probe_at = self._builtin_ready_at + _BUILTIN_ECHO_INTERVAL
            if not server.started_by_us:
                self._builtin_crashes = 0
        elif child_exited:
            self._record_builtin_crash()
        else:
            self._builtin_failed = True

    def startServices(self):
        set_setting("addon_version", ADDON_VERSION)
        CheckKodiVersion().run()
        DatabaseSetup().run()
        Thread(target=MaintenanceService().run, daemon=True).start()
        Thread(target=UpdateCheck().run).start()
        Thread(target=TraktSyncService().run).start()
        Thread(target=SimklSyncService().run).start()
        Thread(target=NuvioSyncService().run).start()
        Thread(target=DebridExpirationCheck().run).start()
        StartupPreloader().run()
        DownloaderSetup().run()
        TMDBHelperAutoInstall()
        try:
            from lib.services.autostart import AutoStartService

            AutoStartService().run()
        except Exception as e:
            kodilog(f"AutoStart failed: {e}", level=xbmc.LOGERROR)
        try:
            from lib.services.widget_refresh import WidgetRefreshService

            Thread(target=WidgetRefreshService().run).start()
        except Exception as e:
            kodilog(f"WidgetRefresh failed: {e}", level=xbmc.LOGERROR)

    def onScreensaverActivated(self):
        set_property_no_fallback(pause_services_prop, "true")
        kodilog("PAUSING Jacktook Services Due to Device Sleep", level=xbmc.LOGINFO)

    def onScreensaverDeactivated(self):
        clear_property(pause_services_prop)
        kodilog("UNPAUSING Jacktook Services Due to Device Awake", level=xbmc.LOGINFO)

    def onSettingsChanged(self):
        clear_cached_settings()
        from lib.utils.tmdb_init import ensure_tmdb_init

        ensure_tmdb_init()
        kodilog(
            "Cleared cached settings and refreshed TMDB language after Kodi settings change",
            level=xbmc.LOGINFO,
        )

    def onNotification(self, sender, method, data):
        if method == "System.OnSleep":
            set_property_no_fallback(pause_services_prop, "true")
            kodilog(
                "PAUSING Jacktook Services Due to Device Sleep",
                level=xbmc.LOGINFO,
            )
        elif method == "System.OnWake":
            clear_property(pause_services_prop)
            kodilog(
                "UNPAUSING Jacktook Services Due to Device Awake",
                level=xbmc.LOGINFO,
            )
