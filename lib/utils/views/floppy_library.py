"""Floppy library views.

Movies and TV shows come straight from ``/api/v1/media/{movie|tv}``. Movies
resume through ``floppy_resume`` (the normal search flow); shows stay a browse
folder, exactly like the Nuvio and TMDB library views.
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

_MODES = {
    "movies": ("movie", "movies", "view.movies"),
    "tv": ("tv", "tvshows", "view.tvshows"),
}


def has_floppy_library_items():
    return is_floppy_enabled()


def _status(value):
    try:
        status = int(value)
    except (TypeError, ValueError):
        return None
    return status if status >= 0 else None


def show_floppy_library(params):
    params = params or {}
    mode = "tv" if params.get("mode") == "tv" else "movies"
    media_type, content_type, view_key = _MODES[mode]
    status = _status(params.get("status"))

    set_pluging_category(translation(91097))
    setContent(get_addon_handle(), content_type)

    page = FloppyPage((params or {}).get("offset", 0))
    directory_items = []
    for item in FloppyClient().get_media(media_type, status=status, page=page):
        label = item["title"]
        if item.get("year"):
            label = f"{label} ({item['year']})"

        list_item = make_list_item(label=label)
        set_media_infoTag(list_item, data=media_details(item), mode=mode)

        if mode == "tv":
            url = build_url(
                "show_seasons_details",
                ids=complete_ids(item),
                mode="tv",
                media_type="tv",
            )
            is_folder = True
        else:
            list_item.setProperty("IsPlayable", "true")
            url = build_url(
                "floppy_resume",
                mode="movies",
                media_type="movies",
                query=label,
                ids=complete_ids(item),
            )
            is_folder = False
        directory_items.append((url, list_item, is_folder))

    if page.next_offset is not None:
        directory_items.append(
            next_folder("floppy_library", offset=page.next_offset, mode=mode, status=status)
        )
    add_directory_items_batch(directory_items)
    end_of_directory(cache=False)
    apply_section_view(view_key, content_type=content_type)

    if not directory_items:
        notification(translation(EMPTY_NOTIFICATION), time=3000)
