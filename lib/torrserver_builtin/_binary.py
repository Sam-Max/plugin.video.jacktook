"""Download and install only the binary pinned by the release manifest."""

import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from contextlib import contextmanager, suppress
from pathlib import Path

from lib.utils.kodi import utils as kodi

ANDROID_MAX_DOWNLOAD_BYTES = 128 * 1024 * 1024


def _check_abort(abort_requested):
    if abort_requested():
        raise InterruptedError("startup aborted")


def _sha256(path, abort_requested):
    digest = hashlib.sha256()
    with path.open("rb") as payload:
        for chunk in iter(lambda: payload.read(1024 * 1024), b""):
            _check_abort(abort_requested)
            digest.update(chunk)
    return digest.hexdigest()


def _identity(path):
    stat = path.stat()
    return {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns}


def _stamp_path(path):
    return path.with_name(path.name + ".stamp")


def _write_stamp(path, identity, digest):
    stamp = _stamp_path(path)
    try:
        with _temporary(stamp.parent) as temp:
            temp.write_text(json.dumps(dict(identity, sha256=digest)), encoding="utf-8")
            temp.replace(stamp)
    except OSError as exc:
        kodi.kodilog(f"Built-in TorrServer: unable to write hash stamp: {exc}")


def _matches_pin(path, expected, abort_requested):
    if not path.is_file():
        return False
    identity = _identity(path)
    # The stamp and binary live in addon-owned storage. Trusting its stat tuple
    # avoids rehashing an unchanged binary on every launch, as in JackTorr.
    try:
        stamp = json.loads(_stamp_path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        stamp = None
    if stamp == dict(identity, sha256=expected):
        return True
    if _sha256(path, abort_requested) != expected or _identity(path) != identity:
        return False
    _write_stamp(path, identity, expected)
    return True


def _verify(path, expected, abort_requested):
    actual = _sha256(path, abort_requested)
    if actual != expected:
        raise ValueError(f"SHA256 mismatch (expected {expected}, got {actual})")


@contextmanager
def _temporary(directory):
    """Keep temporary paths on the destination filesystem for atomic replace."""
    fd, filename = tempfile.mkstemp(prefix=".torrserver-", suffix=".tmp", dir=directory)
    path = Path(filename)
    try:
        os.close(fd)
        yield path
    finally:
        _remove_staging(path)


def _remove_staging(path):
    with suppress(FileNotFoundError):
        path.unlink()


def _download(path, url, size, timeout, abort_requested):
    import requests

    deadline = time.monotonic() + timeout

    def check_deadline():
        _check_abort(abort_requested)
        if time.monotonic() >= deadline:
            raise TimeoutError("download timed out")

    try:
        check_deadline()
        received = 0
        with requests.get(url, stream=True, timeout=(5, 5)) as response:
            check_deadline()
            if response.status_code != 200:
                raise OSError(f"HTTP {response.status_code}")
            with path.open("wb") as out:
                for chunk in response.iter_content(chunk_size=256 * 1024):
                    check_deadline()
                    received += len(chunk)
                    if size is not None and received > size:
                        raise ValueError("download exceeds the pinned size")
                    if size is None and received > ANDROID_MAX_DOWNLOAD_BYTES:
                        raise ValueError("download exceeds the Android size limit")
                    out.write(chunk)
            check_deadline()
        if size is not None and received != size:
            raise ValueError("download does not match the pinned size")
    except BaseException:
        _remove_staging(path)
        raise


def prepare_binary(key, target, data_dir, abort_requested):
    manifest_path = Path(kodi.ADDON_PATH) / "resources" / "torrserver_embed.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    entry = manifest["files"][key]
    expected = (entry.get("sha256") or "").lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError(f"no valid pinned SHA256 for {key}")
    if _matches_pin(target, expected, abort_requested):
        return expected

    linux = key == "linux_x64"
    url = entry["url"] if linux else manifest["base_url"] + entry["name"]
    size = entry["size"] if linux else None
    data_dir.mkdir(parents=True, exist_ok=True)
    with _temporary(data_dir) as downloaded:
        _download(downloaded, url, size, 120 if linux else 300, abort_requested)
        _verify(downloaded, expected, abort_requested)
        if linux:
            _install(downloaded, target, expected, 0o700, abort_requested)
        else:
            # Android can only load from Kodi's private files dir. Check the
            # copied bytes too, before exposing them as an installed library.
            target.parent.mkdir(parents=True, exist_ok=True)
            with _temporary(target.parent) as copied:
                shutil.copyfile(downloaded, copied)
                _verify(copied, expected, abort_requested)
                _install(copied, target, expected, 0o755, abort_requested)
    return expected


def _install(temp, target, expected, mode, abort_requested):
    _check_abort(abort_requested)
    temp.chmod(mode)
    identity = _identity(temp)
    temp.replace(target)
    _write_stamp(target, identity, expected)
