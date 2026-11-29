"""Jacktook must reach the same TorrServer JackTorr uses.

JackTorr ignores its stored host, SSL and credentials while its built-in
TorrServer is active and connects to 127.0.0.1 on ``service_port``:
``builtin_torrserver`` on Android arm/arm64, ``builtin_torrserver_linux`` on
Linux x86-64 (64-bit Kodi).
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
    def set_device(android, machine, system="Linux", bits64=True):
        monkeypatch.setattr(utils.platform, "system", lambda: system)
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
    jacktorr["builtin_torrserver_linux"] = True
    device(android=False, machine=machine)

    assert _connection() == ("127.0.0.1", "5665", "", "", False)


@pytest.mark.parametrize(
    "android,machine,system,bits64",
    [
        (False, "x86_64", "Linux", False),  # 32-bit Kodi on a 64-bit CPU
        (False, "aarch64", "Linux", True),
        (False, "AMD64", "Windows", True),
        (False, "x86_64", "Darwin", True),
        (True, "x86_64", "Linux", True),  # Android x86 is not Linux desktop
        (True, "aarch64", "Linux", True),  # Android uses its own setting
    ],
)
def test_linux_setting_ignored_outside_linux_x86_64(
    jacktorr, device, android, machine, system, bits64
):
    jacktorr["builtin_torrserver_linux"] = True
    device(android=android, machine=machine, system=system, bits64=bits64)

    assert _connection() == ("192.168.50.26", "5665", "user", "secret", True)


def test_linux_builtin_off_keeps_stored_connection(jacktorr, device):
    jacktorr["builtin_torrserver"] = True  # Android setting has no effect on Linux
    jacktorr["builtin_torrserver_linux"] = False
    device(android=False, machine="x86_64")

    assert _connection() == ("192.168.50.26", "5665", "user", "secret", True)
