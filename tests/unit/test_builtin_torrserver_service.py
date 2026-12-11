"""Exercise the Kodi service entry point with a deterministic monitor loop."""

import runpy
import subprocess
from pathlib import Path
from threading import get_ident
from types import SimpleNamespace
from unittest.mock import Mock, call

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
    clock = SimpleNamespace(now=0)

    class Monitor:
        aborted = False

        def abortRequested(self):
            return self.aborted

        def waitForAbort(self, timeout=None):
            calls.append(("wait", timeout))
            clock.now += timeout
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
    monkeypatch.setattr(background_service, "monotonic", lambda: clock.now, raising=False)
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


def test_failed_start_latches_until_port_lan_or_toggle_changes(service, monkeypatch):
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
    assert calls == [
        ("failed", 5665), ("wait", 1),  # Initial failure
        ("failed", 5665), ("wait", 1),  # LAN changed
        ("wait", 1),  # Unrelated setting did not clear the latch
        ("failed", 5666), ("wait", 1),  # Port changed
        ("wait", 1),  # Disabled
        ("failed", 5666), ("wait", 1),  # Re-enabled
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


def _restore_linux_lifecycle(monkeypatch):
    monkeypatch.setattr(torrserver_builtin.BuiltinTorrServer, "stop", _REAL_STOP)
    monkeypatch.setattr(torrserver_builtin.BuiltinTorrServer, "started_by_us", _REAL_OWNERSHIP)
    monkeypatch.setattr(torrserver_builtin.LinuxBackend, "is_running", _REAL_LINUX_RUNNING)


def test_dead_owned_linux_child_is_restarted(service, monkeypatch):
    _, steps, _, _ = service
    _restore_linux_lifecycle(monkeypatch)
    first, replacement = Mock(), Mock()
    first.poll.return_value = replacement.poll.return_value = None
    launches = []

    def launch(server):
        server._backend.process = first if not launches else replacement
        launches.append(server)
        return True

    monkeypatch.setattr(torrserver_builtin.BuiltinTorrServer, "start", launch)
    steps.extend([lambda: first.poll.configure_mock(return_value=1), lambda: None])
    _run()
    assert len(launches) == 2
    assert not any(server.started_by_us for server in launches)
    first.terminate.assert_not_called()
    first.kill.assert_not_called()
    first.wait.assert_not_called()  # poll() already reaped the child.
    replacement.terminate.assert_called_once_with()
    replacement.wait.assert_called_once_with(timeout=5)


def _use_real_linux_launcher(monkeypatch, background, tmp_path):
    _restore_linux_lifecycle(monkeypatch)
    profile = tmp_path / "profile"
    monkeypatch.setattr(background, "ADDON_PROFILE_PATH", str(profile))
    monkeypatch.setattr(kodi, "ADDON_PROFILE_PATH", str(profile))
    monkeypatch.setattr(torrserver_builtin.BuiltinTorrServer, "start", _REAL_START)
    monkeypatch.setattr(torrserver_builtin.LinuxBackend, "check_port", Mock())
    prepare = Mock(return_value="digest")
    monkeypatch.setattr(torrserver_builtin, "prepare_binary", prepare)
    return prepare


def test_crash_loop_backs_off_and_latches_after_four_exits(service, monkeypatch, tmp_path):
    _, steps, _, background = service
    _use_real_linux_launcher(monkeypatch, background, tmp_path)
    notify = Mock()
    monkeypatch.setattr(background, "notification", notify)
    monkeypatch.setattr(kodi, "notification", notify)
    launches = []
    children = []

    def spawn(*_args, **_kwargs):
        launches.append(background.monotonic())
        child = Mock()
        # One retry dies before readiness, the others fail after it.
        child.poll.return_value = 1 if len(launches) == 2 else None
        children.append(child)
        return child

    def echo(port, timeout=0.5):
        return bool(children) and children[-1].poll() is None

    def heartbeat():
        if children:
            children[-1].poll.return_value = 1

    monkeypatch.setattr(subprocess, "Popen", spawn)
    monkeypatch.setattr(torrserver_builtin, "echo_ok", echo)
    steps.extend([heartbeat] * 20)
    _run()
    assert launches == [0, 2, 4, 9]
    assert notify.call_args_list == [
        call("Built-in TorrServer: Linux TorrServer exited during startup (1)"),
        call("Built-in TorrServer: Linux child repeatedly exited"),
    ]
    for child in children:
        child.terminate.assert_not_called()
        child.wait.assert_not_called()


def test_foreign_server_is_probed_and_replaced_if_it_disappears(service, monkeypatch, tmp_path):
    _, steps, _, background = service
    prepare = _use_real_linux_launcher(monkeypatch, background, tmp_path)
    probes = []
    child = Mock()
    child.poll.return_value = None
    present = True

    def echo(port, timeout=0.5):
        probes.append((background.monotonic(), port))
        return present or child_spawned

    child_spawned = False

    def launch(backend, *_):
        nonlocal child_spawned
        child_spawned = True
        backend.process = child

    def disappear():
        nonlocal present
        present = False

    monkeypatch.setattr(torrserver_builtin, "echo_ok", echo)
    monkeypatch.setattr(torrserver_builtin.LinuxBackend, "launch", launch)
    steps.extend([lambda: None] * 5 + [disappear] + [lambda: None] * 4)
    _run()
    assert probes == [(0, 5665), (5, 5665)] + [(10, 5665)] * 4
    prepare.assert_called_once()
    child.terminate.assert_called_once_with()


def test_migration_exception_does_not_prevent_start_services_or_loop(service, monkeypatch, capsys):
    _, _, calls, background = service
    migration = Mock(side_effect=OSError("cannot read JackTorr settings"))
    log = Mock()
    monkeypatch.setattr(background, "migrate_jacktorr_connection", migration)
    monkeypatch.setattr(background, "kodilog", log)
    monkeypatch.setattr(
        background.JacktookMOnitor, "startServices", lambda self: calls.append(("services",))
    )
    _run()
    migration.assert_called_once_with()
    log.assert_called_once_with(
        "JackTorr connection migration failed: cannot read JackTorr settings", level=xbmc.LOGERROR
    )
    assert calls == [("services",), ("start", get_ident()), ("wait", 1), ("stop", 5665)]
    assert capsys.readouterr() == ("", "")


def test_reconciliation_exceptions_are_logged_and_loop_recovers(service, monkeypatch, capsys):
    _, steps, calls, background = service
    real_start = torrserver_builtin.BuiltinTorrServer.start
    real_platform = background.platform_key
    monkeypatch.setattr(background, "platform_key", Mock(side_effect=ValueError("bad setting")))
    monkeypatch.setattr(
        torrserver_builtin.BuiltinTorrServer, "start", Mock(side_effect=OSError("launch broke"))
    )
    log = Mock()
    monkeypatch.setattr(background, "kodilog", log)
    steps.extend([
        lambda: monkeypatch.setattr(background, "platform_key", real_platform),
        lambda: monkeypatch.setattr(torrserver_builtin.BuiltinTorrServer, "start", real_start),
    ])
    _run()
    assert [entry.args[0] for entry in log.call_args_list] == [
        "Built-in TorrServer reconciliation failed: bad setting",
        "Built-in TorrServer reconciliation failed: launch broke",
    ]
    assert all(entry.kwargs == {"level": xbmc.LOGERROR} for entry in log.call_args_list)
    assert calls == [("wait", 1), ("wait", 1), ("start", get_ident()), ("wait", 1), ("stop", 5665)]
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("change,expected_ports,expected_abort_checks", [
    ({"builtin_torrserver": "false"}, [5665], [False, True]),
    ({"builtin_torrserver_port": "5666"}, [5665, 5666], [False, True, False, False]),
])
def test_start_checks_for_settings_changes_mid_download(
    service, monkeypatch, change, expected_ports, expected_abort_checks
):
    values, steps, calls, background = service
    _restore_linux_lifecycle(monkeypatch)
    monkeypatch.setattr(torrserver_builtin.BuiltinTorrServer, "start", _REAL_START)
    check_port = Mock()
    monkeypatch.setattr(torrserver_builtin.LinuxBackend, "check_port", check_port)
    monkeypatch.setattr(torrserver_builtin.BuiltinTorrServer, "_profile_paths", lambda self: (
        ROOT / "unused-data", ROOT / "unused-log"
    ))
    monkeypatch.setattr(torrserver_builtin, "echo_ok", Mock(return_value=False))
    seen = []

    def prepare(_platform, _target, _directory, abort_requested):
        seen.append(abort_requested())
        values.update(change)
        seen.append(abort_requested())
        # Interrupt even on the pre-fix code so the test never writes a file.
        raise InterruptedError("startup aborted")

    download = Mock(side_effect=prepare)
    monkeypatch.setattr(torrserver_builtin, "prepare_binary", download)
    notify = Mock()
    monkeypatch.setattr(kodi, "notification", notify)
    monkeypatch.setattr(background, "notification", notify, raising=False)
    steps.append(lambda: None)

    _run()
    assert seen == expected_abort_checks
    assert [entry.args[0] for entry in check_port.call_args_list] == expected_ports
    assert download.call_count == len(expected_ports)
    notify.assert_not_called()
    assert calls == [("wait", 1), ("wait", 1)]


def test_disabling_mid_readiness_probe_stops_child_before_next_heartbeat(
    service, monkeypatch, tmp_path
):
    values, steps, _, background = service
    _use_real_linux_launcher(monkeypatch, background, tmp_path)
    child = Mock()
    child.poll.return_value = None
    spawn = Mock(return_value=child)
    monkeypatch.setattr(subprocess, "Popen", spawn)
    sleep = Mock()
    monkeypatch.setattr(torrserver_builtin, "time", SimpleNamespace(
        monotonic=background.monotonic, sleep=sleep,
    ))
    notify = Mock()
    monkeypatch.setattr(kodi, "notification", notify)

    def echo(port, timeout=0.5):
        if not spawn.called:
            return False
        if values["builtin_torrserver"] == "true":
            values["builtin_torrserver"] = "false"
            return False
        return True

    monkeypatch.setattr(torrserver_builtin, "echo_ok", echo)
    steps.append(lambda: child.terminate.assert_called_once_with())
    _run()
    spawn.assert_called_once()
    child.wait.assert_called_once_with(timeout=5)
    sleep.assert_not_called()
    notify.assert_not_called()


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
_REAL_LINUX_RUNNING = torrserver_builtin.LinuxBackend.is_running
