"""A focus-free TorrServer status overlay on Kodi's fullscreen video window."""

import xbmcgui

from lib.gui.pause_info_overlay import BACKGROUND_TEXTURE, FULLSCREEN_VIDEO_WINDOW_ID
from lib.utils.kodi.utils import bytes_to_human_readable


class TorrentStatusOverlay:
    def __init__(self):
        self._window = xbmcgui.Window(FULLSCREEN_VIDEO_WINDOW_ID)
        scale = (self._window.getHeight() or 1080) / 1080
        width, line_height, padding = int(900 * scale), int(44 * scale), int(16 * scale)
        height = 3 * line_height + 2 * padding
        x = ((self._window.getWidth() or 1920) - width) // 2
        y = int(760 * scale)
        background = xbmcgui.ControlImage(
            x, y, width, height, BACKGROUND_TEXTURE, colorDiffuse="0xD0000000"
        )
        self._labels = [
            xbmcgui.ControlLabel(
                x + padding, y + padding + row * line_height,
                width - 2 * padding, line_height, "", alignment=0x2 | 0x4,
            )
            for row in range(3)
        ]
        self._controls = [background, *self._labels]
        self._window.addControls(self._controls)

    def update(self, info, name):
        download = bytes_to_human_readable(info.get("download_speed") or 0)
        upload = bytes_to_human_readable(info.get("upload_speed") or 0)
        seeds = info.get("connected_seeders") or 0
        peers = info.get("active_peers") or 0
        total_peers = info.get("total_peers") or 0
        lines = (
            info.get("stat_string") or "TorrServer",
            f"D:{download}/s U:{upload}/s S:{seeds} P:{peers}/{total_peers}",
            name,
        )
        for control, label in zip(self._labels, lines):
            control.setLabel(label)

    def close(self):
        self._window.removeControls(self._controls)
