"""TorrServer navigation flows."""

import xbmcgui

from lib.api.jacktorr.jacktorr import TorrServerError
from lib.utils.kodi.utils import (
    JACKTORR_ADDON,
    execute_builtin,
    kodilog,
    notification,
    show_keyboard,
    translation,
)
from lib.utils.torrent.torrserver_init import get_torrserver_api


def torrserver_add(params):
    """Add a magnet/URL or a .torrent file to TorrServer."""
    if not JACKTORR_ADDON:
        notification(translation(30253))
        return

    api = get_torrserver_api()
    if api is None:
        notification(translation(30253))
        return

    dialog = xbmcgui.Dialog()
    choice = dialog.select(translation(91077), [translation(91078), translation(91079)])
    if choice not in (0, 1):
        return

    if choice == 0:
        link = (show_keyboard(91080) or "").strip()
        if not link:
            return
        add = lambda: api.add_magnet(link)  # noqa: E731
    else:
        path = dialog.browse(1, translation(91079), "files", ".torrent")
        if not path:
            return
        add = lambda: api.add_torrent(path)  # noqa: E731

    try:
        add()
    except TorrServerError:
        # TorrServerError already surfaced the failure as a notification.
        return
    except Exception as e:
        kodilog(f"torrserver_add failed: {e}")
        notification(str(e) or translation(30253))
        return

    notification(translation(90360))
    execute_builtin("Container.Refresh")
