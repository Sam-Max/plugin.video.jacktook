from json import dumps
from typing import Dict, List, cast
from urllib.parse import quote

import requests
from requests.auth import AuthBase, HTTPBasicAuth

from lib.utils.kodi.utils import notification, translation


class _NoAuth(AuthBase):
    def __call__(self, request):
        # Explicit auth prevents requests from falling back to session or netrc credentials.
        request.headers.pop("Authorization", None)
        return request


class TorrServer:
    def __init__(self, host, port, username, password, ssl_enabled=False, session=None):
        self._base_url = "{}://{}:{}".format("https" if ssl_enabled else "http", host, port)
        self._username = username
        self._password = password
        self._auth = HTTPBasicAuth(username, password) if username or password else _NoAuth()
        self._session = session or requests

    @staticmethod
    def _normalize_json_response(data, *, status_code=None):
        """Normalize TorrServer responses that may return a list instead of a dict.

        Some TorrServer versions wrap single-object responses in a list.
        This helper unwraps the first element so callers can always
        access keys like ["hash"] without TypeError.
        """
        if isinstance(data, list):
            if not data:
                raise TorrServerError("TorrServer returned empty list", status_code=status_code)
            return data[0]
        return data

    def _extract_hash(self, response):
        """Parse a TorrServer response and extract the torrent hash.

        Handles both dict and list response formats defensively.
        """
        result = self._normalize_json_response(response.json())
        return result["hash"]

    @property
    def torr_version(self):
        """Tests server status"""
        return self._get("/echo").content

    def add_magnet(self, magnet, title="", poster="", data="", category=None):
        payload = {
            "action": "add",
            "link": magnet,
            "title": title,
            "poster": poster,
            "save_to_db": True,
        }
        if category in {"movie", "tv", "music", "other"}:
            payload["category"] = category
        return self._extract_hash(
            self._post(
                "/torrents",
                data=dumps(payload),
            )
        )

    def add_torrent(self, path, title="", poster="", data=""):
        with open(path, "rb") as file:
            return self._extract_hash(
                self._post(
                    "/torrent/upload",
                    files={"file": file},
                    data={
                        "save": "true",
                        "title": title,
                        "poster": poster,
                    },
                )
            )

    def add_torrent_obj(self, obj, title="", poster="", data="", category=None):
        payload = {
            "save": "true",
            "title": title,
            "poster": poster,
        }
        if category in {"movie", "tv", "music", "other"}:
            payload["category"] = category
        return self._extract_hash(
            self._post(
                "/torrent/upload",
                files={"file": obj},
                data=payload,
            )
        )

    def torrents(self, *, timeout=None):
        """Read info about all torrents (doesn't fill file_stats info)

        Returns the raw list from TorrServer. Unlike single-object endpoints,
        /torrents list returns a proper JSON array — pass it through as-is.
        """
        options = {} if timeout is None else {"timeout": timeout, "notify_errors": False}
        response = self._post("/torrents", data=dumps({"action": "list"}), **options)
        if timeout is not None:
            self._check_playback_response(response, "/torrents")
        return response.json()

    def get_torrent_info_by_hash(self, hash):
        """Read and validate the metadata needed for a non-destructive edit."""
        response = self._checked_post("/torrents", {"action": "get", "hash": hash})
        status = response.status_code
        try:
            info = response.json()
        except ValueError as exc:
            raise TorrServerError("Invalid torrent JSON", status_code=status) from exc

        if isinstance(info, list) and len(info) == 1:
            info = self._normalize_json_response(info, status_code=status)
        if (
            not isinstance(info, dict)
            or "error" in info
            or info.get("hash", hash) != hash
            or not all(isinstance(info.get(key), str) for key in ("title", "poster", "category"))
            or ("data" in info and not isinstance(info["data"], str))
        ):
            raise TorrServerError("Invalid torrent metadata", status_code=status)
        return info

    def get_torrent_info(self, link, *, timeout=None):
        """Read extended info, optionally bounding and validating a playback poll."""
        params = {"link": link, "stat": "true"}
        if timeout is not None:
            return self._get_stream_status(params, timeout=timeout)
        return self._normalize_json_response(self._get("/stream", params=params).json())

    def get_torrent_file_info(self, link, file_index=1):
        """Read extended info of file of torrent"""
        return self._get_stream_status({"link": link, "index": file_index, "stat": "true"})

    def _get_stream_status(self, params, timeout=5):
        response = self._get("/stream", params=params, timeout=timeout, notify_errors=False)
        self._check_playback_response(response, "/stream")
        try:
            data = self._normalize_json_response(response.json(), status_code=response.status_code)
        except ValueError as exc:
            raise TorrServerError("Invalid TorrServer stream status", status_code=200) from exc
        if not isinstance(data, dict):
            raise TorrServerError("Invalid TorrServer stream status", status_code=200)
        return data

    @staticmethod
    def _check_playback_response(response, endpoint):
        if response.status_code != 200:
            raise TorrServerError(
                f"TorrServer {endpoint} returned HTTP {response.status_code}",
                status_code=response.status_code,
            )

    def drop_torrent(self, hash, *, timeout=None):
        options = {} if timeout is None else {"timeout": timeout, "notify_errors": False}
        response = self._post("/torrents", data=dumps({"action": "drop", "hash": hash}), **options)
        if timeout is not None:
            response.raise_for_status()
        return response

    def remove_torrent(self, info_hash, save_to_db=True):
        """Delete torrent from TorrServer"""
        return self._post(
            "/torrents",
            data=dumps({"action": "rem", "hash": info_hash, "save_to_db": save_to_db}),
        )

    def play_torrent(self, hash, id):
        """Play given torrent referenced by hash"""
        """ application/octet-stream """
        return self._get("/play", params={"hash": hash, "id": id})

    def play_stream(self, link, title="", poster=""):
        """Play given torrent referenced by link"""
        """ application/octet-stream """
        return self._get(
            "/stream",
            params={"link": link, "title": title, "poster": poster, "play": "true"},
        )

    def preload_torrent(self, link, file_id=1, title=""):
        """Preload torrent"""
        response = self._get(
            "/stream",
            params={
                "link": link,
                "index": file_id,
                "title": title,
                "stat": "true",
                "preload": "true",
            },
            timeout=60,
            notify_errors=False,
        )
        self._check_playback_response(response, "/stream")
        return response

    def get_stream_url(self, link, path, file_id):
        """Returns the stream url"""
        return self._base_url + self._stream_path(link, path, file_id)

    @staticmethod
    def _stream_path(link, path, file_id):
        return f"/stream/{quote(path)}?link={link}&index={file_id}&play"

    def get_stream_text(self, link, path, file_id) -> str:
        """Fetch a text file from the configured TorrServer connection."""
        # A cold torrent may take long to send its first byte: do not bound reads.
        path = self._stream_path(link, path, file_id)
        return cast(str, self._get(path, timeout=(5, None)).text)

    def get_playlist(self, link, file_id):
        """Read the M3U playlist TorrServer builds for its external subtitles."""
        response = self._get(
            "/playlist", params={"hash": link, "index": file_id}, timeout=5, notify_errors=False,
        )
        self._check_playback_response(response, "/playlist")
        return response.content.decode("utf-8", errors="replace")

    def _checked_post(self, endpoint: str, payload: dict):
        response = self._post(endpoint, data=dumps(payload), timeout=5, notify_errors=False)
        self._check_playback_response(response, endpoint)
        return response

    def set_torrent(
        self, info_hash: str, *, title=None, poster=None, category=None, data=None,
    ) -> None:
        payload = {"action": "set", "hash": info_hash}
        if title is not None:
            payload["title"] = title
        if poster is not None:
            payload["poster"] = poster
        if category is not None:
            payload["category"] = category
        if data is not None:
            payload["data"] = data
        self._checked_post("/torrents", payload)

    def search(self, query: str) -> List[dict]:
        return self._search("/search/", {"query": query})

    def search_torznab(self, query: str, index: int = -1) -> List[dict]:
        return self._search("/torznab/search/", {"query": query, "index": index})

    def _search(self, endpoint: str, params: dict) -> List[dict]:
        response = self._get(endpoint, params=params, timeout=15, notify_errors=False)
        if response.status_code != 400:
            self._check_playback_response(response, endpoint)
        try:
            result = response.json()
        except ValueError as exc:
            raise TorrServerError(
                f"Invalid TorrServer response from {endpoint}", notify=False,
            ) from exc
        # Older daemons return HTTP 400 with [] when the provider is disabled.
        if response.status_code == 400 and result != []:
            self._check_playback_response(response, endpoint)
        if not isinstance(result, list):
            raise TorrServerError(f"Invalid TorrServer response from {endpoint}", notify=False)
        return [entry for entry in result if isinstance(entry, dict)]

    def get_settings(self) -> Dict[str, object]:
        response = self._checked_post("/settings", {"action": "get"})
        try:
            result = response.json()
        except ValueError as exc:
            raise TorrServerError("Invalid TorrServer settings response", notify=False) from exc
        if not isinstance(result, dict):
            raise TorrServerError("Invalid TorrServer settings response", notify=False)
        return result

    def set_settings(self, settings: Dict[str, object]) -> None:
        self._checked_post("/settings", {"action": "set", "sets": settings})

    def _post(self, url, **kwargs):
        return self._request("post", url, **kwargs)

    def _put(self, url, **kwargs):
        return self._request("put", url, **kwargs)

    def _get(self, url, **kwargs):
        return self._request("get", url, **kwargs)

    def _delete(self, url, **kwargs):
        return self._request("delete", url, **kwargs)

    def _request(self, method, url, *, notify_errors=True, **kwargs):
        kwargs.setdefault("timeout", (5, 30))
        try:
            return self._session.request(method, self._base_url + url, auth=self._auth, **kwargs)
        except Exception as exc:
            # An unreachable server gets the setup hint once, after any retries;
            # a TLS problem with a reachable server keeps its own diagnostic.
            if isinstance(
                exc, (requests.ConnectionError, requests.Timeout)
            ) and not isinstance(exc, requests.exceptions.SSLError):
                raise TorrServerUnavailableError(str(exc)) from exc
            if notify_errors:
                raise TorrServerError(str(exc)) from exc
            if not isinstance(exc, requests.RequestException):
                raise
            code = exc.response.status_code if exc.response is not None else None
            raise TorrServerError(str(exc), status_code=code, notify=False) from exc


class TorrServerError(Exception):
    def __init__(self, message, status_code=None, *, notify=True):
        self.message = message
        self.status_code = status_code
        super().__init__(self.message)
        if notify and status_code is None:
            notification(self.message)


class TorrServerUnavailableError(TorrServerError):
    """The configured TorrServer connection failed or timed out."""

    def __init__(self, message: str):
        super().__init__(message, notify=False)


def notify_if_torrserver_unavailable(error: BaseException) -> bool:
    """Show setup guidance for connection failures, including failed playback retries."""
    current = error
    while True:
        if isinstance(current, TorrServerUnavailableError):
            notification(translation(91162))
            return True
        if current.__cause__ is None:
            return False
        current = current.__cause__
