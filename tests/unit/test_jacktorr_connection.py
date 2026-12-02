"""Jacktook must reach the same TorrServer JackTorr uses.

JackTorr ignores its stored host, SSL and credentials while its built-in
TorrServer is active and connects to 127.0.0.1 on ``service_port``. One toggle,
``builtin_torrserver``, serves every platform; ``builtin_torrserver_platform``
(``Auto`` by default) overrides detection: Android arm/arm64, Linux x86-64
with a 64-bit Kodi, Linux arm64/armv7 by CPU, or Windows x64/x86 by the
system architecture. Older JackTorr versions only ran the server on Android.
"""

import pytest

from lib.utils.general import utils

STORED = {
    "service_host": "192.168.50.26",
    "service_port": "5665",
    "service_login": "user",
    "service_password": "secret",
    "ssl_connection": True,
}


@pytest.fixture
def jacktorr(monkeypatch):
    settings = dict(STORED)

    def fake_setting(key, default=None):
        value = settings.get(key)
        return default if value in (None, "") else value

    monkeypatch.setattr(utils, "get_jacktorr_setting", fake_setting)
    return settings


@pytest.fixture
def device(monkeypatch):
    def set_device(android, machine, system="Linux", bits64=True, win_arch=None, win_w6432=None):
        monkeypatch.setattr(utils.platform, "system", lambda: system)
        for name, value in (
            ("PROCESSOR_ARCHITECTURE", win_arch),
            ("PROCESSOR_ARCHITEW6432", win_w6432),
        ):
            if value is None:
                monkeypatch.delenv(name, raising=False)
            else:
                monkeypatch.setenv(name, value)
        monkeypatch.setattr(utils.sys, "maxsize", 2**63 - 1 if bits64 else 2**31 - 1)
        if android:
            monkeypatch.setenv("ANDROID_STORAGE", "/storage")
        else:
            monkeypatch.delenv("ANDROID_STORAGE", raising=False)
        monkeypatch.setattr(utils.platform, "machine", lambda: machine)

    return set_device


def _connection():
    return (
        utils.get_service_host(),
        utils.get_port(),
        utils.get_username(),
        utils.get_password(),
        utils.ssl_enabled(),
    )


@pytest.mark.parametrize("machine", ["armv7l", "armv8l", "aarch64"])
def test_builtin_on_android_arm_uses_loopback(jacktorr, device, machine):
    jacktorr["builtin_torrserver"] = True
    device(android=True, machine=machine)

    assert _connection() == ("127.0.0.1", "5665", "", "", False)


def test_builtin_off_keeps_stored_connection(jacktorr, device):
    jacktorr["builtin_torrserver"] = False
    device(android=True, machine="armv7l")

    assert _connection() == ("192.168.50.26", "5665", "user", "secret", True)


@pytest.mark.parametrize(
    "android,machine",
    [(False, "x86_64"), (False, "aarch64"), (True, "x86_64"), (True, "i686")],
)
def test_builtin_ignored_where_jacktorr_has_no_builtin_server(jacktorr, device, android, machine):
    jacktorr["builtin_torrserver"] = True
    device(android=android, machine=machine)

    assert _connection() == ("192.168.50.26", "5665", "user", "secret", True)


def test_older_jacktorr_without_builtin_setting_is_unchanged(jacktorr, device):
    device(android=True, machine="armv7l")

    assert "builtin_torrserver" not in jacktorr
    assert _connection() == ("192.168.50.26", "5665", "user", "secret", True)


@pytest.mark.parametrize("machine", ["x86_64", "AMD64"])
def test_linux_builtin_on_x86_64_uses_loopback(jacktorr, device, machine):
    jacktorr.update(builtin_torrserver=True, builtin_torrserver_platform="Auto")
    device(android=False, machine=machine)

    assert _connection() == ("127.0.0.1", "5665", "", "", False)


@pytest.mark.parametrize(
    "android,machine,system,bits64",
    [
        (False, "x86_64", "Linux", False),  # 32-bit Kodi on a 64-bit CPU
        (False, "riscv64", "Linux", True),
        (False, "armv6l", "Linux", False),
        (False, "x86_64", "Darwin", True),
        (True, "x86_64", "Linux", True),  # Android x86
    ],
)
def test_auto_ignored_outside_supported_platforms(
    jacktorr, device, android, machine, system, bits64
):
    jacktorr.update(builtin_torrserver=True, builtin_torrserver_platform="Auto")
    device(android=android, machine=machine, system=system, bits64=bits64)

    assert _connection() == ("192.168.50.26", "5665", "user", "secret", True)


@pytest.mark.parametrize(
    "choice,android,machine",
    [
        ("android_arm", True, "aarch64"),  # 32-bit Kodi on an arm64 device
        ("linux_x64", False, "riscv64"),  # explicit choice wins over detection
        ("android_arm64", False, "x86_64"),
    ],
)
def test_explicit_platform_choice_is_followed(jacktorr, device, choice, android, machine):
    jacktorr.update(builtin_torrserver=True, builtin_torrserver_platform=choice)
    device(android=android, machine=machine)

    assert _connection() == ("127.0.0.1", "5665", "", "", False)


def test_unknown_platform_value_falls_back_to_detection(jacktorr, device):
    jacktorr.update(builtin_torrserver=True, builtin_torrserver_platform="bogus")
    device(android=False, machine="riscv64")

    assert _connection() == ("192.168.50.26", "5665", "user", "secret", True)


def test_linux_toggle_off_keeps_stored_connection(jacktorr, device):
    jacktorr.update(builtin_torrserver=False, builtin_torrserver_platform="Auto")
    device(android=False, machine="x86_64")

    assert _connection() == ("192.168.50.26", "5665", "user", "secret", True)


def test_older_jacktorr_toggle_on_linux_is_ignored(jacktorr, device):
    # Before the platform selector, JackTorr's toggle had no effect on Linux.
    jacktorr["builtin_torrserver"] = True
    device(android=False, machine="x86_64")

    assert _connection() == ("192.168.50.26", "5665", "user", "secret", True)


@pytest.mark.parametrize(
    "machine,bits64",
    [
        ("aarch64", True),
        ("aarch64", False),  # 32-bit Kodi on a 64-bit ARM CPU: JackTorr runs the arm64 binary
        ("arm64", True),
        ("armv7l", False),
        ("armv8l", False),
    ],
)
def test_linux_arm_builtin_uses_loopback(jacktorr, device, machine, bits64):
    jacktorr.update(builtin_torrserver=True, builtin_torrserver_platform="Auto")
    device(android=False, machine=machine, bits64=bits64)

    assert _connection() == ("127.0.0.1", "5665", "", "", False)


@pytest.mark.parametrize(
    "win_arch,win_w6432,bits64",
    [
        ("AMD64", None, True),
        ("amd64", None, True),
        ("x86", None, False),
        ("x86", "AMD64", False),  # 32-bit Kodi on 64-bit Windows
    ],
)
def test_windows_builtin_uses_loopback(jacktorr, device, win_arch, win_w6432, bits64):
    jacktorr.update(builtin_torrserver=True, builtin_torrserver_platform="Auto")
    device(
        android=False,
        machine="AMD64",
        system="Windows",
        bits64=bits64,
        win_arch=win_arch,
        win_w6432=win_w6432,
    )

    assert _connection() == ("127.0.0.1", "5665", "", "", False)


@pytest.mark.parametrize(
    "win_arch,win_w6432",
    [("ARM64", None), ("x86", "ARM64"), (None, None), ("IA64", None)],
)
def test_windows_auto_ignored_outside_x64_and_x86(jacktorr, device, win_arch, win_w6432):
    jacktorr.update(builtin_torrserver=True, builtin_torrserver_platform="Auto")
    device(
        android=False,
        machine="ARM64",
        system="Windows",
        win_arch=win_arch,
        win_w6432=win_w6432,
    )

    assert _connection() == ("192.168.50.26", "5665", "user", "secret", True)


@pytest.mark.parametrize("choice", ["linux_arm64", "linux_armv7", "windows_x64", "windows_x86"])
def test_explicit_new_platform_choice_is_followed(jacktorr, device, choice):
    jacktorr.update(builtin_torrserver=True, builtin_torrserver_platform=choice)
    device(android=False, machine="riscv64")

    assert _connection() == ("127.0.0.1", "5665", "", "", False)


def test_older_jacktorr_toggle_on_windows_is_ignored(jacktorr, device):
    # Without the platform selector JackTorr never ran a server on Windows.
    jacktorr["builtin_torrserver"] = True
    device(android=False, machine="AMD64", system="Windows", win_arch="AMD64")

    assert _connection() == ("192.168.50.26", "5665", "user", "secret", True)
