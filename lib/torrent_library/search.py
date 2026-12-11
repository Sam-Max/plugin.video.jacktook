"""Browse TorrServer indexer results and recent searches."""

from datetime import timedelta

from xbmcplugin import addDirectoryItem

from lib.api.torrserver.client import (
    TorrServerError,
    TorrServerUnavailableError,
    notify_if_torrserver_unavailable,
)
from lib.db.cached import cache
from lib.utils.general.utils import build_list_item, set_pluging_category
from lib.utils.kodi.utils import (
    build_url,
    end_of_directory,
    execute_builtin,
    get_addon_handle,
    kodilog,
    notification,
    refresh,
    show_keyboard,
    translation,
)
from lib.utils.torrent.torrserver_init import get_torrserver_api

_HISTORY_KEY = "torrserver_search_history"
_HISTORY_EXPIRY = timedelta(days=365)
_HISTORY_LIMIT = 20
_PROVIDERS = {
    "rutor": (91114, "EnableRutorSearch", 91126),
    "torznab": (91115, "EnableTorznabSearch", 91127),
}


def _add_item(label: str, action: str, *, folder: bool, playable=False, **params) -> None:
    item = build_list_item(label, "magnet.png")
    if playable:
        item.setProperty("IsPlayable", "true")
    addDirectoryItem(get_addon_handle(), build_url(action, **params), item, isFolder=folder)


def new_search(params: dict) -> None:
    source = params.get("source", "rutor")
    if source not in _PROVIDERS:
        return
    query = (show_keyboard(91118) or "").strip()
    if not query:
        return
    cache.add_to_list(_HISTORY_KEY, (query,), expires=_HISTORY_EXPIRY)
    history = cache.get_list(_HISTORY_KEY)
    if len(history) > _HISTORY_LIMIT:
        cache.set(_HISTORY_KEY, history[-_HISTORY_LIMIT:], expires=_HISTORY_EXPIRY)
    url = build_url("torrserver_search", source=source, query=query)
    execute_builtin(f"Container.Update({url}, replace)")


def clear_search_history(params: dict) -> None:
    cache.clear_list(_HISTORY_KEY)
    refresh()


def search_torrents(params: dict) -> None:
    source = params.get("source", "rutor")
    if source not in _PROVIDERS:
        end_of_directory(cache=False)
        return
    title_id, enabled_setting, disabled_message = _PROVIDERS[source]
    set_pluging_category(translation(title_id))
    query = params.get("query", "").strip()
    try:
        if not query:
            _add_item(translation(91116), "torrserver_new_search", folder=False, source=source)
            for (term,) in reversed(cache.get_list(_HISTORY_KEY)):
                _add_item(term, "torrserver_search", folder=True, source=source, query=term)
            _add_item(translation(91117), "torrserver_clear_search_history", folder=False)
            return

        api = get_torrserver_api()
        results = api.search(query) if source == "rutor" else api.search_torznab(query)
        magnets_found = False
        for result in results:
            magnet = result.get("Magnet")
            if not isinstance(magnet, str) or not magnet.startswith("magnet:"):
                continue
            magnets_found = True
            label = result.get("Title") or result.get("Name") or magnet
            if source == "torznab" and result.get("Tracker"):
                label = f"{label} [{result['Tracker']}]"
            if result.get("Size"):
                label = f"{label} ({result['Size']})"
            _add_item(label, "play_magnet", folder=False, playable=True, magnet=magnet)
        if not magnets_found:
            try:
                provider_disabled = api.get_settings().get(enabled_setting) is False
            except TorrServerUnavailableError:
                raise
            except TorrServerError:
                provider_disabled = False
            notification(translation(disabled_message if provider_disabled else 91119))
    except TorrServerError as error:
        kodilog(f"TorrServer search failed: {error}")
        if not notify_if_torrserver_unavailable(error):
            notification(translation(91125))
    finally:
        end_of_directory(cache=False)
