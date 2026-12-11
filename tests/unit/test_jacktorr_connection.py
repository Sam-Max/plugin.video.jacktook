"""Jacktook owns TorrServer connection settings in both operating modes."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from lib.utils.general import utils
from lib.utils.kodi import utils as kodi
from lib.utils.torrent import torrserver_init

EXTERNAL = {
    "torrserver_host": "192.0.2.10",
    "torrserver_port": "8443",
    "torrserver_login": "true",
    "torrserver_password": "false",
    "torrserver_ssl": "true",
}


@pytest.fixture
def settings(monkeypatch):
    values = dict(EXTERNAL, builtin_torrserver="false", builtin_torrserver_port="5666")
    monkeypatch.setattr(kodi.ADDON, "getSetting", lambda key: values.get(key, ""))
    monkeypatch.setattr(kodi.ADDON, "setSetting", values.__setitem__)
    monkeypatch.setattr(kodi, "set_cached_setting_property", Mock())
    monkeypatch.setattr(kodi, "JACKTORR_ADDON", None)
    return values


def _connection():
    return (
        utils.get_service_host(),
        utils.get_port(),
        utils.get_username(),
        utils.get_password(),
        utils.ssl_enabled(),
    )


@pytest.mark.parametrize("machine,android", [("aarch64", True), ("x86_64", False)])
def test_builtin_uses_its_own_loopback_port_without_ssl_or_auth(
    monkeypatch, settings, machine, android
):
    from lib.torrserver_builtin import _backends

    if android:
        monkeypatch.setenv("ANDROID_STORAGE", "/storage")
    else:
        monkeypatch.delenv("ANDROID_STORAGE", raising=False)
    monkeypatch.setattr(_backends.platform, "system", lambda: "Linux")
    monkeypatch.setattr(_backends.platform, "machine", lambda: machine)
    settings["builtin_torrserver"] = "true"

    assert _connection() == ("127.0.0.1", "5666", "", "", False)


def test_builtin_off_uses_external_connection(settings):
    assert _connection() == ("192.0.2.10", "8443", "true", "false", True)


def test_builtin_is_ignored_when_unsupported(monkeypatch, settings):
    from lib.torrserver_builtin import _backends

    monkeypatch.delenv("ANDROID_STORAGE", raising=False)
    monkeypatch.setattr(_backends.platform, "system", lambda: "Windows")
    settings["builtin_torrserver"] = "true"

    assert _connection() == ("192.0.2.10", "8443", "true", "false", True)


def test_client_created_without_jacktorr_and_rebuilt_on_connection_change(monkeypatch, settings):
    monkeypatch.setattr(torrserver_init, "JACKTORR_ADDON", None, raising=False)
    constructor = Mock(side_effect=lambda *connection: object())
    monkeypatch.setattr(torrserver_init, "TorrServer", constructor)
    client = torrserver_init.get_torrserver_api()
    constructor.assert_called_once_with("192.0.2.10", "8443", "true", "false", True)
    assert torrserver_init.get_torrserver_api() is client

    settings["torrserver_port"] = "9443"
    assert torrserver_init.get_torrserver_api() is not client
    assert constructor.call_count == 2
    assert constructor.call_args.args == ("192.0.2.10", "9443", "true", "false", True)


def test_external_client_still_sends_authenticated_https_request(monkeypatch, settings):
    from lib.api.jacktorr import jacktorr

    settings["torrserver_port"] = "7665"
    settings.update(torrserver_login="alice", torrserver_password="example")
    legacy = SimpleNamespace(getSetting={
        "service_host": "192.0.2.10", "service_port": "7665",
        "service_login": "alice", "service_password": "example", "ssl_connection": "true",
    }.get)
    monkeypatch.setattr(kodi, "JACKTORR_ADDON", legacy)
    monkeypatch.setattr(torrserver_init, "JACKTORR_ADDON", legacy, raising=False)
    request = Mock(return_value=SimpleNamespace(status_code=200, json=lambda: []))
    monkeypatch.setattr(jacktorr.requests, "request", request)

    assert torrserver_init.get_torrserver_api().torrents() == []
    assert request.call_args.args == ("post", "https://192.0.2.10:7665/torrents")
    assert request.call_args.kwargs["auth"].username == "alice"
    assert request.call_args.kwargs["auth"].password == "example"


def test_migration_copies_all_external_values_only_once_and_stays_opt_in(monkeypatch, settings):
    source = Mock()
    source.getSetting.side_effect = {
        "service_host": "192.0.2.11",
        "service_port": "5669",
        "service_login": "guest",
        "service_password": "example",
        "ssl_connection": "false",
    }.__getitem__
    monkeypatch.setattr(kodi, "JACKTORR_ADDON", source)
    utils.migrate_jacktorr_connection()

    assert _connection() == ("192.0.2.11", "5669", "guest", "example", False)
    assert settings["builtin_torrserver"] == "false"
    assert settings["torrserver_jacktorr_migrated"] == "true"

    settings.update(EXTERNAL)
    source.getSetting.reset_mock()
    utils.migrate_jacktorr_connection()
    source.getSetting.assert_not_called()
    assert _connection() == ("192.0.2.10", "8443", "true", "false", True)


def test_migration_is_noop_without_jacktorr(settings):
    before = settings.copy()
    utils.migrate_jacktorr_connection()
    assert settings == before
