"""Floppy watchlist view.

Floppy stores watchlist membership as the ``Planning`` status (``status=0``)
on both movies and TV shows. This view merges both media types so the Floppy
menu has a single Watchlist entry.
"""

from xbmcplugin import setContent

from lib.clients.floppy import FloppyClient, is_floppy_enabled, media_details
from lib.utils.general.utils import set_media_infoTag, set_pluging_category
from lib.utils.kodi.utils import (
    add_directory_items_batch,
    apply_section_view,
    build_url,
    end_of_directory,
    get_addon_handle,
    make_list_item,
    notification,
    translation,
)

EMPTY_NOTIFICATION = 91098
WATCHLIST_STATUS = 0


def has_floppy_watchlist_items():
    return is_floppy_enabled()


def _movie_item(item):
    label = item["title"]
    if item.get("year"):
        label = f"{label} ({item['year']})"
    list_item = make_list_item(label=label)
    set_media_infoTag(list_item, data=media_details(item), mode="movies")
    list_item.setProperty("IsPlayable", "true")
    url = build_url(
        "floppy_resume",
        mode="movies",
        media_type="movies",
        query=label,
        ids={"tmdb_id": item["tmdb_id"]},
    )
    return url, list_item, False


def _show_item(item):
    label = item["title"]
    if item.get("year"):
        label = f"{label} ({item['year']})"
    list_item = make_list_item(label=label)
    set_media_infoTag(list_item, data=media_details(item), mode="tv")
    url = build_url(
        "show_seasons_details",
        ids={"tmdb_id": item["tmdb_id"]},
        mode="tv",
        media_type="tv",
    )
    return url, list_item, True


def show_floppy_watchlist(params=None):
    set_pluging_category(translation(90035))
    setContent(get_addon_handle(), "videos")

    client = FloppyClient()
    directory_items = [
        _movie_item(item)
        for item in client.get_media("movie", status=WATCHLIST_STATUS)
    ]
    directory_items.extend(
        _show_item(item)
        for item in client.get_media("tv", status=WATCHLIST_STATUS)
    )

    add_directory_items_batch(directory_items)
    end_of_directory(cache=False)
    apply_section_view("view.library", content_type="videos")

    if not directory_items:
        notification(translation(EMPTY_NOTIFICATION), time=3000)
