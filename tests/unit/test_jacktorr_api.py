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


def _api_raising(exc):
    session = Mock()
    session.request.side_effect = exc
    return TorrServer("server", 80, "", "", session=session), session


def test_api_requests_bound_reads_but_stream_text_does_not():
    session = Mock()
    session.request.return_value = Mock(content=b"MatriX", text="subtitle")
    api = TorrServer("server", 80, "", "", session=session)

    api._get("/echo")
    assert session.request.call_args.kwargs["timeout"] == (5, 30)

    assert api.get_stream_text("hash", "file.srt", 1) == "subtitle"
    assert session.request.call_args.kwargs["timeout"] == (5, None)


@pytest.mark.parametrize("exc", [
    requests.ConnectionError("refused"),
    requests.ConnectTimeout("connect timed out"),
    requests.ReadTimeout("read timed out"),
])
def test_unreachable_server_raises_unavailable(monkeypatch, exc):
    from lib.api.jacktorr import jacktorr

    notify = Mock()
    monkeypatch.setattr(jacktorr, "notification", notify)
    api, _ = _api_raising(exc)

    with pytest.raises(jacktorr.TorrServerUnavailableError):
        api._get("/echo")
    notify.assert_not_called()


def test_tls_error_keeps_its_own_diagnostic(monkeypatch):
    from lib.api.jacktorr import jacktorr

    notify = Mock()
    monkeypatch.setattr(jacktorr, "notification", notify)
    api, _ = _api_raising(requests.exceptions.SSLError("certificate verify failed"))

    with pytest.raises(jacktorr.TorrServerError) as raised:
        api._get("/echo")
    assert not isinstance(raised.value, jacktorr.TorrServerUnavailableError)
    notify.assert_called_once_with("certificate verify failed")
