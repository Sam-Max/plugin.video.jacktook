"""Floppy Continue Watching view.

Renders ``/api/v1/playback/progress`` exactly like the other playback views:
each row resumes through ``floppy_resume``, which lets the normal search flow
resolve IMDb/TVDB ids and start playback at the reported position.
"""

from xbmcplugin import setContent

from lib.clients.floppy import FloppyClient, FloppyPage, complete_ids, is_floppy_enabled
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
from lib.utils.views.floppy_paging import next_folder

EMPTY_NOTIFICATION = 91098


def has_floppy_continue_watching_items():
    return is_floppy_enabled()


def _details(item, label):
    image = item.get("image") or ""
    ids = complete_ids(item)
    return {
        "id": item["tmdb_id"],
        "title": label,
        "name": label,
        "overview": "",
        "poster": image,
        "fanart": image,
        "imdb_id": ids.get("imdb_id", ""),
        "tvdb_id": ids.get("tvdb_id", ""),
    }


def show_floppy_continue_watching(params=None):
    set_pluging_category("Floppy Continue Watching")
    setContent(get_addon_handle(), "videos")

    page = FloppyPage((params or {}).get("offset", 0))
    directory_items = []
    for item in FloppyClient().get_progress(page=page):
        label = item["title"]
        if item["mode"] == "tv":
            episode_label = format_season_episode(item["season"], item["episode"])
            label = f"{label} {episode_label}" if label else episode_label

        list_item = make_list_item(label=label)
        details = _details(item, label)
        tag_mode = item["mode"]
        if item.get("media_type") == "episode":
            tag_mode = "episode"
            details.update(title=item["title"], season=item["season"], episode=item["episode"])
        set_media_infoTag(list_item, data=details, mode=tag_mode)
        info_tag = list_item.getVideoInfoTag()
        info_tag.setTitle(label)
        info_tag.setResumePoint(item["percent"] / 100, 1)
        list_item.setProperty("PercentPlayed", str(item["percent"]))
        list_item.setProperty("IsPlayable", "true")

        url_kwargs = {
            "action": "floppy_resume",
            "mode": item["mode"],
            "media_type": "tv" if item["mode"] == "tv" else "movies",
            "query": label,
            "ids": complete_ids(item),
            "resume_percent": item["percent"],
        }
        if item["mode"] == "tv":
            url_kwargs["tv_data"] = {
                "season": item["season"],
                "episode": item["episode"],
                "name": label,
            }
        directory_items.append((build_url(**url_kwargs), list_item, False))

    if page.next_offset is not None:
        directory_items.append(next_folder("floppy_continue_watching", offset=page.next_offset))
    add_directory_items_batch(directory_items)
    end_of_directory(cache=False)
    apply_section_view("view.history", content_type="videos")

    if not directory_items:
        notification(translation(EMPTY_NOTIFICATION), time=3000)
