from unittest.mock import MagicMock, Mock

import pytest
import requests

from lib.torrserver_builtin import _binary


def test_android_download_is_bounded_even_without_an_exact_pinned_size(tmp_path, monkeypatch):
    staging = tmp_path / "android.so"
    response = Mock(status_code=200)
    response.iter_content.return_value = iter([b"abc", b"def"])
    get = MagicMock()
    get.return_value.__enter__.return_value = response
    monkeypatch.setattr(requests, "get", get)
    monkeypatch.setattr(_binary, "ANDROID_MAX_DOWNLOAD_BYTES", 5, raising=False)

    with pytest.raises(ValueError, match="download exceeds the Android size limit"):
        _binary._download(staging, "https://example.test/lib.so", None, 10, lambda: False)

    assert staging.read_bytes() == b"abc"
