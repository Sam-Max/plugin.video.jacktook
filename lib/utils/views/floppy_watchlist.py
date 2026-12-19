"""Floppy watchlist view.

Floppy stores watchlist membership as the ``Planning`` status (``status=0``)
on both movies and TV shows. This view merges both media types so the Floppy
menu has a single Watchlist entry.
"""

from xbmcplugin import setContent

from lib.clients.floppy import (
    FloppyClient,
    FloppyPage,
    complete_ids,
    is_floppy_enabled,
    media_details,
)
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
from lib.utils.views.floppy_paging import next_folder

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
        ids=complete_ids(item),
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
        ids=complete_ids(item),
        mode="tv",
        media_type="tv",
    )
    return url, list_item, True


def show_floppy_watchlist(params=None):
    set_pluging_category(translation(90035))
    setContent(get_addon_handle(), "videos")

    client = FloppyClient()
    params = params or {}
    first_page = "movie_offset" not in params and "tv_offset" not in params
    directory_items = []
    offsets = {}
    for media_type, render in (("movie", _movie_item), ("tv", _show_item)):
        key = f"{media_type}_offset"
        if not first_page and key not in params:
            continue  # This source ended on an earlier page.
        page = FloppyPage(params.get(key, 0))
        rows = client.get_media(media_type, status=WATCHLIST_STATUS, page=page)
        directory_items.extend(render(item) for item in rows)
        if page.next_offset is not None:
            offsets[key] = page.next_offset
    if offsets:
        directory_items.append(next_folder("floppy_watchlist", **offsets))

    add_directory_items_batch(directory_items)
    end_of_directory(cache=False)
    apply_section_view("view.library", content_type="videos")

    if not directory_items:
        notification(translation(EMPTY_NOTIFICATION), time=3000)
