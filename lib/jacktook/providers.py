from ..utils.kodi.utils import kodilog
from .listener import ProviderListenerDialog
from .provider_base import (
    ProviderResult,
    get_providers,
    send_to_providers,
)
from .utils import (
    JACKTOOK_PROVIDER_ADDON_IDS,
    NoProvidersError,
    get_jacktook_provider_id,
)

BURST_SILENT_MIN_VERSION = (0, 0, 100)


def _burst_supports_silent(addon_id=None):
    """Older Burst builds do not accept the ``silent`` keyword."""
    try:
        from xbmcaddon import Addon

        version = str(Addon(addon_id or get_jacktook_provider_id()).getAddonInfo("version"))
        parts = tuple(int(part) for part in version.split(".") if part.isdigit())
        return parts >= BURST_SILENT_MIN_VERSION
    except Exception:
        return False


def burst_search(query, silent=False):
    return search("search", query, silent=silent)


def burst_search_movie(movie_id, query, silent=False):
    return search("search_movie", movie_id, query, silent=silent)


def burst_search_show(show_id, query, silent=False):
    return search("search_show", show_id, query, silent=silent)


def burst_search_season(show_id, show_title, season_number, silent=False):
    return search("search_season", show_id, show_title, int(season_number), silent=silent)


def burst_search_episode(show_id, query, season_number, episode_number, silent=False):
    return search(
        "search_episode",
        show_id,
        query,
        int(season_number),
        int(episode_number),
        silent=silent,
    )


def search(method, *args, **kwargs):
    silent = kwargs.pop("silent", False)
    providers = get_providers()
    if not providers:
        raise NoProvidersError("No providers available")

    with ProviderListenerDialog(providers, method, timeout=30, silent=silent) as listener:
        other_providers = [p for p in providers if p not in JACKTOOK_PROVIDER_ADDON_IDS]
        if other_providers:
            send_to_providers(other_providers, method, *args, **kwargs)
        radar_id = get_jacktook_provider_id(providers)
        if radar_id in providers:
            burst_kwargs = dict(kwargs)
            if _burst_supports_silent(radar_id):
                burst_kwargs["silent"] = silent
            send_to_providers([radar_id], method, *args, **burst_kwargs)

    results = []
    for provider, provider_results in listener.data.items():
        if not isinstance(provider_results, (tuple, list)):
            kodilog(f"Expecting list/tuple from {provider}:{method}")
            continue
        for provider_result in provider_results:
            try:
                results.append(ProviderResult(provider_result))
            except Exception as e:
                kodilog(f"Invalid result from {provider}: {e}")
    if not results:
        raise Exception("No results found")
    return results
