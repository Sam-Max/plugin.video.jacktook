from time import monotonic
from typing import Any, List, Optional, Tuple

from ..domain.torrent import TorrentStream
from ..utils.general.utils import Indexer
from ..utils.kodi.utils import is_radar_addon_enabled, kodilog


def _search_radar(
    method: str, *args: Any, silent: bool, deadline: float, **kwargs: Any
) -> Optional[List[TorrentStream]]:
    try:
        # Keep a missing or broken required dependency isolated to Radar searches.
        from jacktook_radar import api

        if not is_radar_addon_enabled():
            return None
        rows = getattr(api, method)(*args, silent=silent, deadline=deadline, **kwargs)
        if not isinstance(rows, list):
            raise TypeError("Radar API did not return a list")
    except Exception as error:
        # Exception messages may contain the raw URI, including playback headers.
        kodilog(f"Radar {method} failed ({type(error).__name__})")
        return None

    results = []
    for row in rows:
        try:
            uri = row["uri"]
            # The player treats infoHash as a magnet fallback, even with an HTTP URI.
            has_http_uri = isinstance(uri, str) and uri.startswith(("http://", "https://"))
            results.append(
                TorrentStream(
                    title=row["name"],
                    type="Torrent",
                    indexer=Indexer.RADAR,
                    guid=uri,
                    infoHash="" if has_http_uri else row.get("info_hash") or "",
                    size=row["size"],
                    seeders=row["seeds"],
                    peers=row["peers"],
                    fullLanguages=row.get("language") or "",
                    provider=row["provider"],
                    quality=row.get("resolution") or "N/A",
                )
            )
        except (AttributeError, KeyError, TypeError) as error:
            kodilog(f"Invalid Radar result ({type(error).__name__})")
    return results


SEARCH_TIMEOUT = 30


def search(
    method: str, *args: Any, silent: bool = False, **kwargs: Any
) -> Tuple[List[TorrentStream], bool]:
    """Search Radar and report whether it answered.

    Radar receives the deadline and closes its own progress dialog before it returns.
    """
    deadline = monotonic() + SEARCH_TIMEOUT
    results = _search_radar(method, *args, silent=silent, deadline=deadline, **kwargs)
    # Keep partial results collected before the deadline, but an empty reply after it
    # means Radar ran out of time, not that nothing matched.
    if results is None or (not results and monotonic() >= deadline):
        return [], False
    return results, True
