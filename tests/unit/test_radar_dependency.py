import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_addon_requires_radar_without_legacy_or_duplicate_import():
    imports = ET.parse(ROOT / "addon.xml").getroot().findall("requires/import")
    radar = [entry for entry in imports if entry.get("addon") == "script.jacktook.radar"]
    assert len(radar) == 1
    assert tuple(map(int, radar[0].attrib["version"].split("."))) >= (0, 1, 0)
    assert radar[0].get("optional") in (None, "false")
    assert not any(entry.get("addon") == "script.jacktook.burst" for entry in imports)
