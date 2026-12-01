import json

import xbmc
import xbmcaddon


def kodilog(message, level=xbmc.LOGINFO):
    xbmc.log("[###JACKTOOKLOG###] " + str(message), level)


ADDON = xbmcaddon.Addon()
ADDON_PATH = ADDON.getAddonInfo("path")
ADDON_ID = ADDON.getAddonInfo("id")
ADDON_VERSION = ADDON.getAddonInfo("version")
ADDON_NAME = ADDON.getAddonInfo("name")


def get_installed_addons(addon_type="", content="unknown", enabled="all"):
    data = execute_json_rpc("Addons.GetAddons", type=addon_type, content=content, enabled=enabled)
    addons = data["result"].get("addons")
    return [(a["addonid"], a["type"]) for a in addons] if addons else []


def notify_all(sender, message, data=None):
    params = {"sender": sender, "message": message}
    if data is not None:
        params["data"] = data
    return execute_json_rpc("JSONRPC.NotifyAll", **params).get("result") == "OK"


def run_script(script_id, *args):
    xbmc.executebuiltin("RunScript({})".format(",".join((script_id, *args))))


def execute_json_rpc(method, rpc_version="2.0", rpc_id=1, **params):
    return json.loads(
        xbmc.executeJSONRPC(
            json.dumps(dict(jsonrpc=rpc_version, method=method, params=params, id=rpc_id))
        )
    )


class ResolveTimeoutError(Exception):
    pass


class NoProvidersError(Exception):
    pass


def assure_str(s):
    return s


def str_to_bytes(s):
    return s.encode()


def bytes_to_str(b):
    return b.decode()


JACKTOOK_RADAR_ADDON_ID = "script.jacktook.radar"
# Legacy id of Jacktook Radar; kept as a fallback during the rename transition.
JACKTOOK_BURST_ADOON_ID = "script.jacktook.burst"
# Provider ids in order of preference.
JACKTOOK_PROVIDER_ADDON_IDS = (JACKTOOK_RADAR_ADDON_ID, JACKTOOK_BURST_ADOON_ID)


def get_jacktook_provider_id(installed_ids=None) -> str:
    """Return the id of the active Jacktook Radar provider addon.

    Prefers ``script.jacktook.radar`` when installed, otherwise falls back to
    the legacy ``script.jacktook.burst`` id (also when neither is installed).
    ``installed_ids`` lets callers that already listed the installed addons
    resolve against that list instead of querying Kodi again.
    """
    for addon_id in JACKTOOK_PROVIDER_ADDON_IDS:
        if installed_ids is not None:
            if addon_id in installed_ids:
                return addon_id
        elif xbmc.getCondVisibility(f"System.HasAddon({addon_id})"):
            return addon_id
    return JACKTOOK_BURST_ADOON_ID
