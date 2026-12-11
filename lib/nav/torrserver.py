"""TorrServer navigation flows."""

import xbmcgui

from lib.api.jacktorr.jacktorr import TorrServerError, notify_if_torrserver_unavailable
from lib.utils.kodi.utils import (
    execute_builtin,
    kodilog,
    notification,
    show_keyboard,
    translation,
)
from lib.utils.torrent.torrserver_init import get_torrserver_api


def torrserver_add(params):
    """Add a magnet/URL or a .torrent file to TorrServer."""
    api = get_torrserver_api()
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
    except TorrServerError as error:
        # Other API errors keep their existing notification behavior.
        notify_if_torrserver_unavailable(error)
        return
    except Exception as e:
        kodilog(f"torrserver_add failed: {e}")
        notification(str(e) or translation(91161))
        return

    notification(translation(90360))
    execute_builtin("Container.Refresh")
