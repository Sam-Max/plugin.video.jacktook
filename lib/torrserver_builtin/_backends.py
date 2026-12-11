"""Android c-shared and Linux child-process backends."""

import ctypes
import os
import platform
import socket
import subprocess
import sys
import time
from pathlib import Path

from lib.utils.kodi import utils as kodi

LOOPBACK = "127.0.0.1"
# Go c-shared libraries cannot be unloaded. Keep one handle per private path.
_LOADED = {}


def platform_key():
    system = platform.system().lower()
    machine = platform.machine().lower()
    is_64_bit = sys.maxsize > 2**32
    if system == "android" or "ANDROID_STORAGE" in os.environ:
        if "arm" in machine or "aarch" in machine:
            return "android_arm64" if is_64_bit and "64" in machine else "android_arm"
    elif system == "linux" and is_64_bit and machine in {"x86_64", "amd64"}:
        return "linux_x64"
    return None


def echo_ok(port, timeout=0.5):
    """Probe loopback directly, without proxies or HTTP redirects."""
    deadline = time.monotonic() + timeout
    try:
        with socket.create_connection((LOOPBACK, port), timeout=timeout) as peer:
            peer.sendall(b"GET /echo HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n")
            head = b""
            while b"\r\n" not in head and len(head) < 64:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                peer.settimeout(remaining)
                chunk = peer.recv(64 - len(head))
                if not chunk:
                    break
                head += chunk
        status = head.split(b"\r\n", 1)[0].split()
        return (
            b"\r\n" in head
            and status[:1] in ([b"HTTP/1.0"], [b"HTTP/1.1"])
            and status[1:2] == [b"200"]
        )
    except OSError:
        return False


def _text(value):
    return value.decode("utf-8", "replace") if value else ""


def _load_library(path, digest):
    if path in _LOADED:
        loaded_digest, lib = _LOADED[path]
        if loaded_digest != digest:
            raise RuntimeError("restart Kodi to load the updated TorrServer library")
        return lib
    lib = ctypes.CDLL(str(path))
    lib.TSStart.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p]
    lib.TSStart.restype = ctypes.c_char_p
    if hasattr(lib, "TSStartAddr"):
        lib.TSStartAddr.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p]
        lib.TSStartAddr.restype = ctypes.c_char_p
    lib.TSStop.argtypes = []
    lib.TSStop.restype = ctypes.c_char_p
    lib.TSIsRunning.argtypes = []
    lib.TSIsRunning.restype = ctypes.c_int
    _LOADED[path] = (digest, lib)
    return lib


class AndroidBackend:
    def __init__(self, lan):
        self.listen_ip = b"0.0.0.0" if lan else b"127.0.0.1"
        self.lib = None

    @property
    def owned(self):
        return self.lib is not None

    def target(self, data_dir):
        xbmcbin = Path(kodi.translate_path("special://xbmcbin/"))
        return xbmcbin.parent.parent / "jacktook" / "libtorrserver.so"

    def launch(self, target, digest, port, data_dir, log_path):
        lib = _load_library(target, digest)
        args = (port, os.fsencode(data_dir), os.fsencode(log_path))
        if hasattr(lib, "TSStartAddr"):
            error = _text(lib.TSStartAddr(*args, self.listen_ip))
        elif self.listen_ip == b"127.0.0.1":
            error = _text(lib.TSStart(*args))
        else:
            raise RuntimeError("library is too old to allow LAN access")
        if error:
            raise RuntimeError(f"TSStart failed: {error}")
        self.lib = lib

    def is_running(self):
        return bool(self.lib.TSIsRunning())

    def stop(self):
        error = _text(self.lib.TSStop())
        if error:
            raise RuntimeError(f"TSStop failed: {error}")
        self.lib = None


class LinuxChildExitError(RuntimeError):
    """The owned Linux child died before completing startup."""


class LinuxBackend:
    def __init__(self):
        self.process = None

    @property
    def owned(self):
        return self.process is not None

    def target(self, data_dir):
        return data_dir / "TorrServer"

    def check_port(self, port):
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind((LOOPBACK, port))
            except OSError as exc:
                raise OSError(f"port {port} is already in use") from exc

    def launch(self, target, digest, port, data_dir, log_path):
        helper = Path(__file__).with_name("_linux_exec.py").resolve()
        # Kodi's sys.executable is not a Python interpreter. The helper arms
        # the parent-death signal without a preexec_fn in multithreaded Kodi.
        argv = [
            "/usr/bin/python3", "-I", str(helper), str(os.getpid()), str(target),
            "--ip", LOOPBACK, "--port", str(port), "--path", str(data_dir),
            "--logpath", str(log_path),
        ]
        env = {key: value for key, value in os.environ.items() if not key.startswith("TS_")}
        self.process = subprocess.Popen(
            argv, cwd=data_dir, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

    def check_child(self):
        code = self.process.poll()
        if code is not None:
            raise LinuxChildExitError(f"Linux TorrServer exited during startup ({code})")

    def is_running(self):
        return self.process.poll() is None

    def stop(self):
        if self.process.poll() is not None:
            # poll() has already reaped the child; just release ownership.
            self.process = None
            return
        self.process.terminate()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=2)
        self.process = None
