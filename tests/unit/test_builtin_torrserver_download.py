from unittest.mock import MagicMock, Mock

import pytest
import requests

from lib.torrserver_builtin import _binary


@pytest.mark.parametrize("interrupted", [False, True])
def test_rejected_or_interrupted_android_download_removes_staging(tmp_path, monkeypatch, interrupted):
    staging = tmp_path / "android.so"
    response = Mock(status_code=200)
    aborted = False

    def chunks(**_kwargs):
        nonlocal aborted
        yield b"abc"
        aborted = interrupted
        yield b"def"

    response.iter_content.side_effect = chunks
    get = MagicMock()
    get.return_value.__enter__.return_value = response
    monkeypatch.setattr(requests, "get", get)
    monkeypatch.setattr(_binary, "ANDROID_MAX_DOWNLOAD_BYTES", 5, raising=False)

    error, message = (InterruptedError, "startup aborted") if interrupted else (
        ValueError, "download exceeds the Android size limit"
    )
    with pytest.raises(error, match=message):
        _binary._download(staging, "https://example.test/lib.so", None, 10, lambda: aborted)

    assert list(tmp_path.iterdir()) == []
