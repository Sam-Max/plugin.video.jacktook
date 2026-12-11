from functools import lru_cache

from lib.api.torrserver.client import TorrServer
from lib.utils.general.utils import get_torrserver_connection


@lru_cache(maxsize=1)
def _client(host: str, port: str, username: str, password: str, ssl: bool) -> TorrServer:
    return TorrServer(host, port, username, password, ssl)


def get_torrserver_api() -> TorrServer:
    # Plugin invocations may share this module. Read the current Kodi settings
    # rather than caching the first configured endpoint for the process lifetime.
    return _client(*get_torrserver_connection())
