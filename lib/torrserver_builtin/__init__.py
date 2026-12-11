"""Download-only TorrServer launcher, independent of service and settings wiring."""

import time
from pathlib import Path
from typing import Callable, Optional, Union

from lib.utils.kodi import utils as kodi

from ._backends import AndroidBackend, LinuxBackend, LinuxChildExitError, echo_ok, platform_key
from ._binary import prepare_binary

__all__ = ["BuiltinTorrServer", "platform_key"]


class BuiltinTorrServer:
    """One server lifecycle for the detected Kodi platform.

    Use a single instance to start and stop. ``data_dir`` and ``log_path`` are
    native paths inside Jacktook's addon profile. LAN binding is supported on
    Android only; Linux always binds to loopback. A failed Android readiness
    check may still leave an owned server: keep the instance and call ``stop``.
    ``on_linux_exit`` lets a caller handle early Linux child exits instead of
    having the launcher notify for each individual exit.
    """

    def __init__(
        self,
        port: int,
        data_dir: Union[str, Path],
        log_path: Union[str, Path],
        lan: bool = False,
        abort_requested: Optional[Callable[[], bool]] = None,
        on_linux_exit: Optional[Callable[[], None]] = None,
    ) -> None:
        self.port = int(port)
        self.data_dir = Path(data_dir)
        self.log_path = Path(log_path)
        self._abort_requested = abort_requested or (lambda: False)
        self._on_linux_exit = on_linux_exit
        self._platform = platform_key()
        if self._platform == "linux_x64":
            self._backend = LinuxBackend()
        elif self._platform in {"android_arm", "android_arm64"}:
            self._backend = AndroidBackend(lan)
        else:
            self._backend = None

    @property
    def supported(self) -> bool:
        """False when the caller must use an external TorrServer."""
        return self._backend is not None

    @property
    def started_by_us(self) -> bool:
        return self._backend is not None and self._backend.owned

    @property
    def owned_process_exited(self) -> bool:
        """Check child liveness without an HTTP probe or discarding ownership."""
        backend = self._backend
        return isinstance(backend, LinuxBackend) and self.started_by_us and not backend.is_running()

    def _profile_paths(self):
        profile = Path(kodi.ADDON_PROFILE_PATH).resolve()
        data_dir, log_path = self.data_dir.resolve(), self.log_path.resolve()
        if not (profile in data_dir.parents and profile in log_path.parents):
            raise ValueError("data and log paths must be inside the addon profile")
        return data_dir, log_path

    def start(self, timeout: Optional[float] = None) -> bool:
        """Reuse a server at /echo, or start our own and wait for readiness."""
        backend = self._backend
        if backend is None or self._abort_requested():
            return False
        linux = isinstance(backend, LinuxBackend)
        if timeout is None:
            timeout = 15 if linux else 30
        try:
            if not 1 <= self.port <= 65535:
                raise ValueError("invalid TorrServer port")
            if backend.owned:
                return self.is_running()  # Never discard ownership on repeated calls.
            if self._reuse_running():
                return True
            if linux:
                backend.check_port(self.port)
            data_dir, log_path = self._profile_paths()
            target = backend.target(data_dir)
            digest = prepare_binary(self._platform, target, data_dir, self._abort_requested)
            if self._abort_requested():
                return False
            # A different server could have bound the port during the download.
            if self._reuse_running():
                return True
            if linux:
                backend.check_port(self.port)
            data_dir.mkdir(parents=True, exist_ok=True)
            log_path.parent.mkdir(parents=True, exist_ok=True)
            if self._abort_requested():
                raise InterruptedError("startup aborted")
            backend.launch(target, digest, self.port, data_dir, log_path)
            return self._wait_ready(timeout, linux)
        except LinuxChildExitError as exc:
            self.stop()
            message = f"Built-in TorrServer: {exc}"
            kodi.kodilog(f"Error: {message}")
            if not self._abort_requested():
                # The service batches child exits into a single notification
                # after its retry budget; standalone callers still hear both.
                if self._on_linux_exit is None:
                    kodi.notification(message)
                else:
                    self._on_linux_exit()
            return False
        except InterruptedError:
            kodi.kodilog("Built-in TorrServer: startup aborted")
        except Exception as exc:
            message = f"Built-in TorrServer: {exc}"
            kodi.kodilog(f"Error: {message}")
            if not self._abort_requested():
                kodi.notification(message)
        if linux:
            self.stop()
        return False

    def _reuse_running(self):
        if not echo_ok(self.port):
            return False
        kodi.kodilog(f"Built-in TorrServer: reusing server on port {self.port}")
        return True

    def _wait_ready(self, timeout, linux):
        deadline = time.monotonic() + timeout
        while not self._abort_requested():
            if linux:
                self._backend.check_child()
            remaining = deadline - time.monotonic()
            if remaining > 0:
                ready = echo_ok(self.port, min(0.5, remaining))
                if self._abort_requested():
                    break
                if ready:
                    if linux:
                        self._backend.check_child()
                    return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"server did not become ready within {timeout}s")
            time.sleep(min(0.1 if linux else 0.25, remaining))
        raise InterruptedError("startup aborted")

    def is_running(self) -> bool:
        """Report our owned server, or probe a foreign server on loopback."""
        if not self.supported or not 1 <= self.port <= 65535:
            return False
        try:
            if self.started_by_us:
                if not self._backend.is_running():
                    return False
                if isinstance(self._backend, AndroidBackend):
                    return True
            return echo_ok(self.port)
        except Exception as exc:
            kodi.kodilog(f"Error: built-in TorrServer status: {exc}")
            return False

    def stop(self) -> None:
        """Stop only the library server or process that this instance launched."""
        if self.started_by_us:
            try:
                self._backend.stop()
            except Exception as exc:
                kodi.kodilog(f"Error: unable to stop built-in TorrServer: {exc}")
