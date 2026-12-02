from threading import Thread
from time import monotonic
from typing import Any, List, Optional, Tuple

from ..domain.torrent import TorrentStream
from ..utils.general.utils import Indexer
from ..utils.kodi.utils import is_radar_addon_enabled, kodilog
from .listener import ProviderListenerDialog
from .provider_base import ProviderResult, get_providers, send_to_providers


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


def search(
    method: str, *args: Any, silent: bool = False, **kwargs: Any
) -> Tuple[List[TorrentStream], List[ProviderResult], bool]:
    timeout = 30
    deadline = monotonic() + timeout
    listener: Optional[ProviderListenerDialog] = None
    radar_results: Optional[List[TorrentStream]] = None
    radar: Optional[Thread] = None

    def run_radar() -> None:
        nonlocal radar_results
        try:
            results = _search_radar(method, *args, silent=silent, deadline=deadline, **kwargs)
            # Keep partial results collected by Radar, but don't treat expiry as an empty reply.
            if results or monotonic() < deadline:
                radar_results = results
        except Exception as error:
            kodilog(f"Radar {method} failed ({type(error).__name__})")
    try:
        providers = get_providers()
        if providers:
            with ProviderListenerDialog(providers, method, timeout=timeout, silent=silent) as listener:
                try:
                    send_to_providers(providers, method, *args, **kwargs)
                except Exception as error:
                    kodilog(f"Could not dispatch external providers ({type(error).__name__})")
                worker = Thread(target=run_radar)
                worker.start()
                radar = worker
    except Exception as error:
        kodilog(f"External provider search failed ({type(error).__name__})")

    if radar is None:
        run_radar()
    else:
        # Radar observes the deadline and closes its own progress before returning.
        radar.join()
    answered = radar_results is not None

    results = []
    if listener is not None:
        for provider, provider_results in listener.snapshot.items():
            if not isinstance(provider_results, (tuple, list)):
                kodilog(f"Expecting list/tuple from {provider}:{method}")
                continue
            answered = True
            for provider_result in provider_results:
                try:
                    results.append(ProviderResult(provider_result))
                except Exception as error:
                    kodilog(f"Invalid result from {provider} ({type(error).__name__})")
    return radar_results or [], results, answered
