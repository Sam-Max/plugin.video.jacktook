"""Floppy user list browser.

The Floppy server exposes ``/api/v1/lists`` and ``/lists/{id}/items``. List
entries can be movies, shows or episodes; each row routes through the same
playback or browse action as the equivalent library row.
"""

from xbmcplugin import setContent

from lib.clients.floppy import (
    FloppyClient,
    complete_ids,
    is_floppy_enabled,
    media_details,
)
from lib.utils.general.utils import (
    format_season_episode,
    set_media_infoTag,
    set_pluging_category,
)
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


def has_floppy_lists():
    return is_floppy_enabled()


def _list_label(entry):
    for key in ("name", "title", "label"):
        value = entry.get(key)
        if value:
            return str(value)
    return f"List {entry.get('id')}"


def show_floppy_lists(params=None):
    set_pluging_category(translation(90297))
    setContent(get_addon_handle(), "files")

    directory_items = []
    for entry in FloppyClient().get_lists():
        list_item = make_list_item(label=_list_label(entry))
        directory_items.append(
            (
                build_url("floppy_list_items", list_id=entry["id"]),
                list_item,
                True,
            )
        )

    add_directory_items_batch(directory_items)
    end_of_directory(cache=False)
    apply_section_view("view.main")

    if not directory_items:
        notification(translation(EMPTY_NOTIFICATION), time=3000)


def show_floppy_list_items(params):
    params = params or {}
    list_id = params.get("list_id")
    if list_id in (None, ""):
        notification(translation(EMPTY_NOTIFICATION), time=3000)
        return

    set_pluging_category(translation(90297))
    setContent(get_addon_handle(), "videos")

    directory_items = []
    for item in FloppyClient().get_list_items(list_id):
        mode = item["mode"]
        label = item["title"]
        if mode == "tv" and item.get("media_type") == "episode":
            episode_label = format_season_episode(item.get("season"), item.get("episode"))
            label = f"{label} {episode_label}".strip()
        elif item.get("year"):
            label = f"{label} ({item['year']})"

        list_item = make_list_item(label=label)
        set_media_infoTag(list_item, data=media_details(item), mode=mode)

        if mode == "tv" and item.get("media_type") == "tv":
            url = build_url(
                "show_seasons_details",
                ids=complete_ids(item),
                mode="tv",
                media_type="tv",
            )
            is_folder = True
        else:
            list_item.setProperty("IsPlayable", "true")
            url_kwargs = {
                "mode": mode,
                "media_type": "tv" if mode == "tv" else "movies",
                "query": label,
                "ids": complete_ids(item),
            }
            if mode == "tv":
                url_kwargs["tv_data"] = {
                    "season": item.get("season"),
                    "episode": item.get("episode"),
                    "name": label,
                }
                if item.get("percent"):
                    url_kwargs["resume_percent"] = item["percent"]
            url = build_url("floppy_resume", **url_kwargs)
            is_folder = False
        directory_items.append((url, list_item, is_folder))

    add_directory_items_batch(directory_items)
    end_of_directory(cache=False)
    apply_section_view("view.library", content_type="videos")

    if not directory_items:
        notification(translation(EMPTY_NOTIFICATION), time=3000)
