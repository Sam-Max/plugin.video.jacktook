"""Kodi continuation folders for Floppy directories."""

from lib.utils.kodi.utils import build_url, make_list_item, translation


def next_folder(action, **params):
    url = build_url(action, **{key: value for key, value in params.items() if value is not None})
    return url, make_list_item(label=translation(90515)), True
