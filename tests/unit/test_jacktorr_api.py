from unittest.mock import Mock

import pytest
import requests

from lib.api.jacktorr.jacktorr import TorrServer


@pytest.mark.parametrize(("username", "password", "expected"), [
    pytest.param("", "", None, id="no-credentials"),
    pytest.param("user", "pass", "Basic dXNlcjpwYXNz", id="basic-auth"),
])
def test_torrserver_sends_basic_auth_only_when_configured(monkeypatch, username, password, expected):
    monkeypatch.setattr(requests.sessions, "get_netrc_auth", Mock(return_value=("netrc", "ignored")))
    session = requests.Session()
    transport = Mock(return_value=Mock(content=b"MatriX"))
    monkeypatch.setattr(session, "send", transport)
    api = TorrServer("server", 80, username, password, session=session)

    assert api.torr_version == b"MatriX"

    transport.assert_called_once()
    request = transport.call_args.args[0]
    assert request.headers.get("Authorization") == expected
