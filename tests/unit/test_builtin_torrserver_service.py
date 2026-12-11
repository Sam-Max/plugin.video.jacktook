"""Exercise the Kodi service entry point with a deterministic monitor loop."""

import runpy
from pathlib import Path
from threading import get_ident
from unittest.mock import Mock

import pytest
import xbmc

from lib import torrserver_builtin
from lib.utils.kodi import utils as kodi

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def service(monkeypatch):
    values = {"builtin_torrserver": "true", "builtin_torrserver_port": "5665"}
    monkeypatch.setattr(kodi.ADDON, "getSetting", lambda key: values.get(key, ""))
    monkeypatch.setattr(kodi, "JACKTORR_ADDON", None)

    steps = []
    calls = []

    class Monitor:
        aborted = False

        def abortRequested(self):
            return self.aborted

        def waitForAbort(self, timeout=None):
            calls.append(("wait", timeout))
            if not steps:
                self.aborted = True
                return True
            steps.pop(0)()
            return False

    monkeypatch.setattr(xbmc, "Monitor", Monitor)
    from lib.services import background_service

    monitor = background_service.JacktookMOnitor
    monkeypatch.setattr(monitor, "startServices", lambda self: None)
    monkeypatch.setattr(monitor, "waitForAbort", Monitor.waitForAbort)
    monkeypatch.setattr(monitor, "abortRequested", Monitor.abortRequested)
    monkeypatch.setattr(background_service, "platform_key", lambda: "linux_x64")
    monkeypatch.setattr(torrserver_builtin, "platform_key", lambda: background_service.platform_key())
    monkeypatch.setattr(background_service, "ADDON_PROFILE_PATH", str(ROOT / "unused-profile"))

    def launch(server):
        calls.append(("start", get_ident()))
        server._test_owned = True
        return True

    def stop(server):
        calls.append(("stop", server.port))
        server._test_owned = False

    monkeypatch.setattr(torrserver_builtin.BuiltinTorrServer, "start", launch)
    monkeypatch.setattr(torrserver_builtin.BuiltinTorrServer, "stop", stop)
    monkeypatch.setattr(
        torrserver_builtin.BuiltinTorrServer,
        "started_by_us",
        property(lambda self: getattr(self, "_test_owned", False)),
    )
    monkeypatch.setattr(torrserver_builtin.LinuxBackend, "is_running", lambda self: True)
    return values, steps, calls, background_service


def _run():
    runpy.run_path(str(ROOT / "service.py"))


@pytest.mark.parametrize("platform,enabled", [(None, "true"), ("linux_x64", "false")])
def test_service_does_not_start_if_unsupported_or_opted_out(
    service, monkeypatch, platform, enabled
):
    values, _, calls, background = service
    values["builtin_torrserver"] = enabled
    monkeypatch.setattr(background, "platform_key", lambda: platform)
    _run()
    assert calls == [("wait", 1)]


def test_service_starts_on_its_own_thread_restarts_on_port_change_and_stops_on_disable(service):
    values, steps, calls, _ = service
    steps.extend(
        [
            lambda: values.update(builtin_torrserver_port="5666"),
            lambda: values.update(builtin_torrserver="false"),
            lambda: values.update(builtin_torrserver="true"),
        ]
    )
    _run()
    assert calls == [
        ("start", get_ident()), ("wait", 1), ("stop", 5665),
        ("start", get_ident()), ("wait", 1), ("stop", 5666),
        ("wait", 1), ("start", get_ident()), ("wait", 1), ("stop", 5666),
    ]


def test_service_reuses_foreign_server_and_never_stops_it(service, monkeypatch):
    _, _, calls, _ = service
    monkeypatch.setattr(torrserver_builtin, "echo_ok", Mock(return_value=True))
    download = Mock()
    monkeypatch.setattr(torrserver_builtin, "prepare_binary", download)
    monkeypatch.setattr(torrserver_builtin.BuiltinTorrServer, "start", _REAL_START)
    monkeypatch.setattr(
        torrserver_builtin.BuiltinTorrServer, "started_by_us", _REAL_OWNERSHIP
    )
    _run()
    torrserver_builtin.echo_ok.assert_called_once_with(5665)
    download.assert_not_called()
    assert calls == [("wait", 1)]


def test_failed_start_latches_until_port_or_toggle_changes(service, monkeypatch):
    values, steps, calls, background = service
    monkeypatch.setattr(background, "platform_key", lambda: "android_arm64")
    monkeypatch.setattr(
        torrserver_builtin.BuiltinTorrServer, "start",
        lambda self: calls.append(("failed", self.port)) or False,
    )
    monkeypatch.setattr(
        torrserver_builtin.BuiltinTorrServer, "started_by_us", property(lambda self: False)
    )
    steps.extend([
        lambda: values.update(builtin_torrserver_lan="true"),
        lambda: values.update(torrserver_host="192.0.2.10"),
        lambda: values.update(builtin_torrserver_port="5666"),
        lambda: values.update(builtin_torrserver="false"),
        lambda: values.update(builtin_torrserver="true"),
    ])
    _run()
    assert [call for call in calls if call[0] != "wait"] == [
        ("failed", 5665), ("failed", 5666), ("failed", 5666)
    ]


@pytest.mark.parametrize("platform,expected_lan", [
    ("linux_x64", [False]), ("android_arm", [True, False]), ("android_arm64", [True, False])
])
def test_only_android_receives_lan_and_restarts_on_lan_change(
    service, monkeypatch, platform, expected_lan
):
    values, steps, _, background = service
    values["builtin_torrserver_lan"] = "true"
    steps.append(lambda: values.update(builtin_torrserver_lan="false"))
    monkeypatch.setattr(background, "platform_key", lambda: platform)
    real = torrserver_builtin.BuiltinTorrServer
    factory = Mock(wraps=real)
    monkeypatch.setattr(background, "BuiltinTorrServer", factory, raising=False)

    _run()
    assert [call.kwargs["lan"] for call in factory.call_args_list] == expected_lan


def test_dead_owned_linux_child_is_restarted(service, monkeypatch):
    _, steps, calls, _ = service
    running = True

    def dies():
        nonlocal running
        running = False

    monkeypatch.setattr(
        torrserver_builtin.LinuxBackend, "is_running", lambda self: running
    )
    steps.append(dies)
    _run()
    assert calls == [
        ("start", get_ident()), ("wait", 1), ("stop", 5665),
        ("start", get_ident()), ("wait", 1), ("stop", 5665),
    ]


def test_android_readiness_failure_keeps_owned_facade_until_abort(service, monkeypatch):
    _, steps, calls, background = service
    monkeypatch.setattr(background, "platform_key", lambda: "android_arm")

    def fail_readiness(server):
        calls.append(("failed", server.port))
        server._test_owned = True
        return False

    monkeypatch.setattr(torrserver_builtin.BuiltinTorrServer, "start", fail_readiness)
    steps.append(lambda: None)
    _run()
    assert calls == [("failed", 5665), ("wait", 1), ("wait", 1), ("stop", 5665)]


def test_abort_during_start_skips_wait_and_suppresses_failure_notification(service, monkeypatch):
    _, _, calls, background = service

    def abort_prepare(_platform, _target, _directory, abort_requested):
        assert not abort_requested()
        background.JacktookMOnitor.aborted = True
        assert abort_requested()
        raise InterruptedError("startup aborted")

    monkeypatch.setattr(background.JacktookMOnitor, "aborted", False)
    monkeypatch.setattr(torrserver_builtin.BuiltinTorrServer, "start", _REAL_START)
    monkeypatch.setattr(torrserver_builtin.BuiltinTorrServer, "stop", _REAL_STOP)
    monkeypatch.setattr(torrserver_builtin.BuiltinTorrServer, "started_by_us", _REAL_OWNERSHIP)
    monkeypatch.setattr(torrserver_builtin.LinuxBackend, "check_port", Mock())
    monkeypatch.setattr(torrserver_builtin.BuiltinTorrServer, "_profile_paths", lambda self: (
        ROOT / "unused-data", ROOT / "unused-log"
    ))
    monkeypatch.setattr(torrserver_builtin, "echo_ok", Mock(return_value=False))
    prepare = Mock(side_effect=abort_prepare)
    monkeypatch.setattr(torrserver_builtin, "prepare_binary", prepare)
    notify = Mock()
    monkeypatch.setattr(kodi, "notification", notify)

    _run()
    prepare.assert_called_once()
    notify.assert_not_called()
    assert not calls


_REAL_START = torrserver_builtin.BuiltinTorrServer.start
_REAL_STOP = torrserver_builtin.BuiltinTorrServer.stop
_REAL_OWNERSHIP = torrserver_builtin.BuiltinTorrServer.started_by_us
