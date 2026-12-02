import xbmc
import xbmcaddon


def kodilog(message, level=xbmc.LOGINFO):
    xbmc.log("[###JACKTOOKLOG###] " + str(message), level)


ADDON = xbmcaddon.Addon()
ADDON_PATH = ADDON.getAddonInfo("path")
ADDON_VERSION = ADDON.getAddonInfo("version")
ADDON_NAME = ADDON.getAddonInfo("name")


class ResolveTimeoutError(Exception):
    pass


def assure_str(s):
    return s


JACKTOOK_RADAR_ADDON_ID = "script.jacktook.radar"
