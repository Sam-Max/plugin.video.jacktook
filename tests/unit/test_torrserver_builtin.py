"""Launcher contracts adapted from JackTorr's Android and Linux backend tests."""

import ctypes
import hashlib
import json
import platform
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
import requests

PAYLOAD = b"verified TorrServer"
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()


@pytest.fixture
def rig(tmp_path, monkeypatch):
    from lib.torrserver_builtin import BuiltinTorrServer
    from lib.utils.kodi import utils as kodi

    addon = tmp_path / "addon"
    profile = tmp_path / "profile"
    files = tmp_path / "files"
    monkeypatch.setattr(kodi, "ADDON_PATH", str(addon))
    monkeypatch.setattr(kodi, "ADDON_PROFILE_PATH", str(profile))
    monkeypatch.setattr(kodi, "translate_path", lambda _: str(files / "apk" / "assets") + "/")
    notify, log = Mock(), Mock()
    monkeypatch.setattr(kodi, "notification", notify)
    monkeypatch.setattr(kodi, "kodilog", log)
    monkeypatch.delenv("ANDROID_STORAGE", raising=False)
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(sys, "maxsize", 2**63 - 1)

    url = "https://example.test/torrserver/"
    manifest_path = addon / "resources" / "torrserver_embed.json"
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_text(json.dumps({
        "base_url": url,
        "files": {
            key: {"name": key, "sha256": DIGEST, "url": url + key, "size": len(PAYLOAD)}
            for key in ("android_arm", "android_arm64", "linux_x64")
        },
    }))
    response = MagicMock(status_code=200)
    response.iter_content.side_effect = lambda **_: iter([PAYLOAD])
    http = MagicMock()
    http.return_value.__enter__.return_value = response
    monkeypatch.setattr(requests, "get", http)

    state = SimpleNamespace(ready=False, foreign=False, aborted=False, become_ready=True)
    peer = MagicMock()

    def connect(address, timeout):
        assert address == ("127.0.0.1", 5665)
        assert 0 < timeout <= 1
        if not (state.ready or state.foreign):
            raise ConnectionRefusedError
        peer.__enter__.return_value.recv.return_value = b"HTTP/1.0 200 OK\r\n"
        return peer

    probe = Mock(side_effect=connect)
    monkeypatch.setattr(socket, "create_connection", probe)
    bind = MagicMock()
    monkeypatch.setattr(socket, "socket", bind)

    child = Mock()
    child.poll.return_value = None

    def start_native(*_):
        state.ready = state.become_ready
        return b""

    def stop_native():
        state.ready = False
        return b""

    def spawn_child(*_, **__):
        start_native()
        return child

    child.terminate.side_effect = stop_native
    spawn = Mock(side_effect=spawn_child)
    monkeypatch.setattr(subprocess, "Popen", spawn)
    lib = SimpleNamespace(
        TSStart=Mock(side_effect=start_native), TSStartAddr=Mock(side_effect=start_native),
        TSStop=Mock(side_effect=stop_native), TSIsRunning=Mock(side_effect=lambda: state.ready),
    )
    load = Mock(return_value=lib)
    monkeypatch.setattr(ctypes, "CDLL", load)

    data = profile / "torrserver"
    log_path = profile / "server.log"

    def make(key, **kwargs):
        if key.startswith("android_"):
            monkeypatch.setenv("ANDROID_STORAGE", "/storage")
            monkeypatch.setattr(platform, "machine", lambda: "aarch64")
            if key == "android_arm":
                monkeypatch.setattr(sys, "maxsize", 2**31 - 1)
        return BuiltinTorrServer(
            5665, kwargs.pop("data_dir", data), log_path,
            abort_requested=lambda: state.aborted, **kwargs,
        )

    def target(key):
        return (files / "jacktook" / "libtorrserver.so" if key.startswith("android_")
                else data / "TorrServer")

    return SimpleNamespace(**locals())


@pytest.mark.parametrize("key", ["android_arm", "linux_x64"])
@pytest.mark.parametrize("failure", ["SHA256 mismatch", "HTTP 404"])
def test_bad_download_never_loads_or_replaces_installed_copy(rig, key, failure, capsys):
    target = rig.target(key)
    target.parent.mkdir(parents=True)
    target.write_bytes(b"old version")
    if failure == "SHA256 mismatch":
        rig.response.iter_content.side_effect = lambda **_: iter([b"!" * len(PAYLOAD)])
        failure += f" (expected {DIGEST}, got {hashlib.sha256(b'!' * len(PAYLOAD)).hexdigest()})"
    else:
        rig.response.status_code = 404
    server = rig.make(key)
    assert server.start() is False
    assert not server.started_by_us and not server.is_running()
    rig.http.assert_called_once()
    rig.spawn.assert_not_called()
    rig.load.assert_not_called()
    assert target.read_bytes() == b"old version"
    assert list(target.parent.iterdir()) == [target]
    assert list(rig.profile.rglob("*.tmp")) == []
    message = f"Built-in TorrServer: {failure}"
    rig.notify.assert_called_once_with(message)
    rig.log.assert_called_once_with(f"Error: {message}")
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("key", ["android_arm64", "linux_x64"])
def test_download_only_and_reuse_unchanged_stamp(rig, key, monkeypatch):
    target = rig.target(key)
    bundled = rig.addon / "resources" / "bin" / key / target.name
    bundled.parent.mkdir(parents=True)
    bundled.write_bytes(b"must not be installed")
    original_is_file = Path.is_file

    def no_bundle_lookup(path):
        assert path != bundled
        return original_is_file(path)

    monkeypatch.setattr(Path, "is_file", no_bundle_lookup)
    server = rig.make(key)
    assert server.start()
    rig.http.assert_called_once_with(rig.url + key, stream=True, timeout=(5, 5))
    assert target.read_bytes() == PAYLOAD
    assert target.stat().st_mode & 0o777 == (0o755 if key.startswith("android_") else 0o700)
    stamp = target.with_name(target.name + ".stamp")
    assert json.loads(stamp.read_text()) == {
        "sha256": DIGEST, "mtime_ns": target.stat().st_mtime_ns, "size": len(PAYLOAD),
    }
    server.stop()
    before = target.stat().st_mtime_ns
    rig.http.reset_mock(side_effect=True)
    rig.http.side_effect = AssertionError("network requested despite matching stamp")
    original_open = Path.open

    def no_binary_read(path, *args, **kwargs):
        assert path != target
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", no_binary_read)
    second = rig.make(key)
    assert second.start()
    second.stop()
    assert target.stat().st_mtime_ns == before
    rig.http.assert_not_called()
    rig.notify.assert_not_called()


@pytest.mark.parametrize("key", ["android_arm", "linux_x64"])
def test_foreign_echo_is_reused_and_never_stopped(rig, key):
    rig.state.foreign = True
    server = rig.make(key)
    assert server.supported and server.start() and server.is_running()
    assert not server.started_by_us
    server.stop()
    assert server.is_running()
    rig.peer.__enter__.return_value.sendall.assert_called_with(
        b"GET /echo HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n"
    )
    rig.bind.assert_not_called()
    rig.http.assert_not_called()
    rig.load.assert_not_called()
    rig.lib.TSStop.assert_not_called()
    rig.spawn.assert_not_called()
    rig.notify.assert_not_called()
    assert not rig.profile.exists() and not rig.files.exists()


@pytest.mark.parametrize("system,machine", [("Windows", "AMD64"), ("Linux", "riscv64")])
def test_unsupported_platform_does_not_probe_install_or_start(rig, monkeypatch, system, machine):
    monkeypatch.setattr(platform, "system", lambda: system)
    monkeypatch.setattr(platform, "machine", lambda: machine)
    server = rig.make("other")
    assert not server.supported
    assert not server.start() and not server.is_running()
    server.stop()
    assert not server.started_by_us
    rig.probe.assert_not_called()
    rig.http.assert_not_called()
    rig.load.assert_not_called()
    rig.spawn.assert_not_called()
    rig.notify.assert_not_called()
    assert not rig.profile.exists() and not rig.files.exists()


@pytest.mark.parametrize("key,lan,legacy,ip", [
    ("android_arm", False, True, None),
    ("android_arm64", False, False, b"127.0.0.1"),
    ("android_arm64", True, False, b"0.0.0.0"),
    ("linux_x64", False, False, "127.0.0.1"),
    ("linux_x64", True, False, "127.0.0.1"),
])
def test_starts_and_stops_its_own_server_once(rig, monkeypatch, key, lan, legacy, ip):
    if legacy:
        del rig.lib.TSStartAddr
    monkeypatch.setenv("TS_IP", "0.0.0.0")
    server = rig.make(key, lan=lan)
    assert server.start() and server.started_by_us and server.is_running()
    assert server.start() and server.started_by_us  # Repeated start must not lose ownership.
    if key.startswith("android_"):
        rig.load.assert_called_once_with(str(rig.target(key)))
        args = (5665, str(rig.data).encode(), str(rig.log_path).encode())
        if legacy:
            rig.lib.TSStart.assert_called_once_with(*args)
        else:
            rig.lib.TSStartAddr.assert_called_once_with(*args, ip)
        rig.spawn.assert_not_called()
    else:
        rig.spawn.assert_called_once()
        argv = rig.spawn.call_args.args[0]
        assert argv[:2] == ["/usr/bin/python3", "-I"]
        assert Path(argv[2]).is_file()
        assert argv[4:] == [str(rig.target(key)), "--ip", ip, "--port", "5665",
                            "--path", str(rig.data), "--logpath", str(rig.log_path)]
        assert "TS_IP" not in rig.spawn.call_args.kwargs["env"]
        rig.load.assert_not_called()
    server.stop()
    server.stop()
    if key.startswith("android_"):
        rig.lib.TSStop.assert_called_once_with()
    else:
        rig.child.terminate.assert_called_once_with()
        rig.child.wait.assert_called_once_with(timeout=5)
    assert not server.started_by_us and not server.is_running()
    rig.notify.assert_not_called()


@pytest.mark.parametrize("key", ["android_arm", "linux_x64"])
def test_cancelled_download_leaves_no_asset_or_notification(rig, key):
    def chunks(**_):
        yield PAYLOAD[:1]
        rig.state.aborted = True
        yield PAYLOAD[1:]

    rig.response.iter_content.side_effect = chunks
    server = rig.make(key)
    assert not server.start()
    assert not server.started_by_us and not rig.target(key).exists()
    assert list(rig.profile.rglob("*.tmp")) == []
    rig.load.assert_not_called()
    rig.spawn.assert_not_called()
    rig.notify.assert_not_called()


@pytest.mark.parametrize("key", ["android_arm", "linux_x64"])
def test_download_deadline_rejects_late_payload(rig, key, monkeypatch):
    from lib.torrserver_builtin import _binary

    clock = SimpleNamespace(now=0)
    monkeypatch.setattr(_binary, "time", SimpleNamespace(monotonic=lambda: clock.now))

    def chunks(**_):
        clock.now = 301
        yield PAYLOAD

    rig.response.iter_content.side_effect = chunks
    server = rig.make(key)
    assert not server.start()
    assert not server.started_by_us and not rig.target(key).exists()
    assert list(rig.profile.rglob("*.tmp")) == []
    rig.load.assert_not_called()
    rig.spawn.assert_not_called()
    rig.notify.assert_called_once_with("Built-in TorrServer: download timed out")
    rig.log.assert_called_once_with("Error: Built-in TorrServer: download timed out")


def test_android_copy_must_also_match_the_pin(rig, monkeypatch):
    from lib.torrserver_builtin import _binary

    corrupt = b"corrupted during copy"
    monkeypatch.setattr(_binary.shutil, "copyfile", lambda src, dst: dst.write_bytes(corrupt))
    server = rig.make("android_arm")
    assert not server.start() and not server.started_by_us
    assert list(rig.target("android_arm").parent.iterdir()) == []
    assert list(rig.profile.rglob("*.tmp")) == []
    rig.load.assert_not_called()
    actual = hashlib.sha256(corrupt).hexdigest()
    message = f"Built-in TorrServer: SHA256 mismatch (expected {DIGEST}, got {actual})"
    rig.notify.assert_called_once_with(message)
    rig.log.assert_called_once_with(f"Error: {message}")


@pytest.mark.parametrize("key", ["android_arm64", "linux_x64"])
def test_readiness_timeout_can_stop_owned_server(rig, key):
    rig.state.become_ready = False
    server = rig.make(key)
    assert not server.start(timeout=0)
    rig.notify.assert_called_once_with("Built-in TorrServer: server did not become ready within 0s")
    server.stop()
    if key.startswith("android_"):
        rig.lib.TSStop.assert_called_once_with()
    else:
        rig.child.terminate.assert_called_once_with()
    assert not server.started_by_us


def test_data_path_cannot_escape_profile(rig):
    outside = rig.tmp_path / "outside"
    assert not rig.make("linux_x64", data_dir=outside).start()
    assert not outside.exists()
    rig.http.assert_not_called()
    rig.spawn.assert_not_called()
    rig.notify.assert_called_once_with("Built-in TorrServer: data and log paths must be inside the addon profile")
