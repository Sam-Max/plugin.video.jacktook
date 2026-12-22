import xml.etree.ElementTree as ET
from pathlib import Path

SETTINGS_XML = Path(__file__).resolve().parents[2] / "resources" / "settings.xml"
ENGLISH_STRINGS = (
    Path(__file__).resolve().parents[2] / "resources" / "language" / "resource.language.en_gb" / "strings.po"
)


def _english_label(label_id):
    entry = f'msgctxt "#{label_id}"\n'
    start = ENGLISH_STRINGS.read_text().index(entry)
    lines = ENGLISH_STRINGS.read_text()[start:].splitlines()
    return lines[1].removeprefix('msgid "').removesuffix('"')


def test_settings_xml_parses():
    ET.parse(SETTINGS_XML)


def test_torrserver_daemon_options_keep_reference_defaults_and_sync_is_opt_in():
    group = ET.parse(SETTINGS_XML).find(".//group[@id='torrserver_daemon']")
    settings = {setting.get("id"): setting for setting in group.findall("setting")}
    prefix = "torrserver_daemon_"
    defaults = {
        name.removeprefix(prefix): setting.findtext("default")
        for name, setting in settings.items()
        if name.startswith(prefix)
    }
    assert defaults == {
        "auto_sync": "false",
        "CacheSize": "25",
        "ReaderReadAHead": "95",
        "PreloadCache": "50",
        "EnableIPv6": "false",
        "DisableTCP": "false",
        "DisableUTP": "false",
        "DisablePEX": "false",
        "DisableUPNP": "false",
        "DisableDHT": "false",
        "DisableUpload": "false",
        "ForceEncrypt": "false",
        "RetrackersMode": "1",
        "DownloadRateLimit": "0",
        "UploadRateLimit": "0",
        "ConnectionsLimit": "40",
        "PeersListenPort": "0",
        "DhtConnectionLimit": "500",
        "TorrentDisconnectTimeout": "14",
        "UseDisk": "false",
        "TorrentsSavePath": "/opt/ts/torrents",
        "RemoveCacheOnDrop": "false",
        "EnableDebug": "false",
        "EnableDLNA": "false",
        "EnableRutorSearch": "false",
        "EnableTorznabSearch": "false",
    }
    action = settings["torrserver_apply_settings_now"]
    assert action.findtext("data") == (
        "RunPlugin(plugin://plugin.video.jacktook/?action=torrserver_apply_settings)"
    )
    assert _english_label(action.get("label")) == "Apply settings to TorrServer"


def test_torrserver_library_strings_are_defined_in_every_supported_catalogue():
    for catalogue in ENGLISH_STRINGS.parent.parent.glob("*/strings.po"):
        content = catalogue.read_text()
        for string_id in range(91109, 91162):
            assert content.count(f'msgctxt "#{string_id}"') == 1, catalogue


def test_stremio_enable_does_not_control_settings_visibility():
    tree = ET.parse(SETTINGS_XML)

    conditions = tree.findall(".//condition[@setting='stremio_enabled']")

    assert conditions == []


def test_hidden_stremio_subtitle_settings_have_persistence_controls():
    tree = ET.parse(SETTINGS_XML)

    addons_setting = tree.find(".//setting[@id='stremio_subtitle_addons']")
    migrated_setting = tree.find(".//setting[@id='stremio_subtitle_addons_migrated']")

    assert addons_setting.find("control[@type='edit'][@format='string']") is not None
    assert migrated_setting.find("control[@type='toggle']") is not None


def test_subtitle_automation_exposes_one_visible_setting_and_keeps_legacy_values_hidden():
    tree = ET.parse(SETTINGS_XML)

    automation = tree.find(".//setting[@id='subtitle_automation']")
    legacy_selection = tree.find(".//setting[@id='auto_subtitle_selection']")
    legacy_download = tree.find(".//setting[@id='auto_subtitle_download']")

    assert automation is not None
    assert automation.get("label") == "30878"
    assert legacy_selection.findtext("visible") == "false"
    assert legacy_download.findtext("visible") == "false"


def test_yamtrack_settings_default_disabled_and_hide_token_input():
    tree = ET.parse(SETTINGS_XML)

    enabled = tree.find(".//setting[@id='yamtrack_enabled']")
    token = tree.find(".//setting[@id='yamtrack_token']")

    assert enabled.findtext("default") == "false"
    assert token.find("control[@type='edit']/hidden").text == "true"


def test_simkl_settings_default_disabled_and_persist_hidden_auth():
    tree = ET.parse(SETTINGS_XML)

    enabled = tree.find(".//setting[@id='simkl_enabled']")
    client_id = tree.find(".//setting[@id='simkl_client_id']")
    token = tree.find(".//setting[@id='simkl_access_token']")
    authenticated = tree.find(".//setting[@id='simkl_authenticated']")

    assert enabled.findtext("default") == "false"
    assert client_id.find("control[@type='edit']") is not None
    assert token.findtext("visible") == "false"
    assert token.find("control[@type='edit']/hidden").text == "true"
    assert authenticated.findtext("default") == "false"


def test_simkl_client_id_is_an_empty_optional_advanced_override():
    tree = ET.parse(SETTINGS_XML)

    client_id = tree.find(".//setting[@id='simkl_client_id']")

    assert client_id.findtext("default", "") == ""
    assert client_id.get("label") == "90973"
    assert client_id.get("help") == "90974"


def test_nuvio_settings_hide_session_values_and_expose_only_auth_actions():
    tree = ET.parse(SETTINGS_XML)

    enabled = tree.find(".//setting[@id='nuvio_enabled']")
    auth = tree.find(".//setting[@id='nuvio_auth']")
    logout = tree.find(".//setting[@id='nuvio_logout']")
    hidden = [
        tree.find(f".//setting[@id='{setting_id}']")
        for setting_id in (
            "nuvio_access_token",
            "nuvio_refresh_token",
            "nuvio_expires_at",
            "nuvio_authenticated",
            "nuvio_profile_id",
        )
    ]

    assert enabled.findtext("default") == "false"
    assert auth.findtext("data").endswith("action=nuvio_auth)")
    assert logout.findtext("data").endswith("action=nuvio_logout)")
    assert all(setting.findtext("visible") == "false" for setting in hidden)
    assert all(
        setting.find("control[@type='edit']/hidden").text == "true"
        for setting in hidden
        if setting.get("type") == "string"
    )


def test_nuvio_settings_follow_stremio_in_sources_category():
    tree = ET.parse(SETTINGS_XML)

    sources = tree.find(".//category[@id='sources_category']")
    groups = sources.findall("group")
    nuvio_group = sources.find("group[@id='nuvio']")

    assert tree.findall(".//group[@id='nuvio']") == [nuvio_group]
    assert groups[groups.index(nuvio_group) - 1].get("id") == "stremio_search_behavior"


def test_nuvio_settings_describe_qr_account_connection():
    tree = ET.parse(SETTINGS_XML)

    nuvio_group = tree.find(".//group[@id='nuvio']")
    enabled = tree.find(".//setting[@id='nuvio_enabled']")
    auth = tree.find(".//setting[@id='nuvio_auth']")

    assert (nuvio_group.get("label"), _english_label(nuvio_group.get("label"))) == (
        "91002",
        "Nuvio: Account",
    )
    assert (enabled.get("label"), _english_label(enabled.get("label"))) == ("91003", "Enable")
    assert (auth.get("label"), _english_label(auth.get("label"))) == (
        "91005",
        "Connect Nuvio with QR Code",
    )
    assert _english_label(auth.get("help")) == (
        "Scan the QR code with a signed-in Nuvio device, then select the profile "
        "that receives watch-progress updates."
    )


def test_nuvio_addon_action_is_separate_from_stremio_actions():
    tree = ET.parse(SETTINGS_XML)
    group = tree.find(".//group[@id='nuvio_addons']")
    action = tree.find(".//setting[@id='nuvio_toggle_addons']")

    assert group.get("label") == "91018"
    assert action.findtext("data").endswith("action=nuvio_toggle_addons)")
    assert action.get("help") == "91020"
    assert group.find(".//setting[@id='stremio_toggle_addons']") is None


def test_nuvio_strings_are_defined_in_every_supported_catalogue():
    language_root = ENGLISH_STRINGS.parent.parent

    for catalogue in language_root.glob("*/strings.po"):
        content = catalogue.read_text()
        for string_id in range(91002, 91023):
            assert content.count(f'msgctxt "#{string_id}"') == 1, catalogue


def test_nuvio_sync_interval_is_a_number_setting_default_15_min_1():
    tree = ET.parse(SETTINGS_XML)

    setting = tree.find(".//group[@id='nuvio']/setting[@id='nuvio_sync_interval']")

    assert setting is not None
    assert setting.get("type") == "integer"
    assert setting.get("label") == "91036"
    assert setting.get("help") == "91037"
    assert setting.findtext("default") == "15"
    assert setting.find("constraints/minimum").text == "1"
    assert setting.find("control[@type='slider'][@format='integer']") is not None
    assert _english_label("91036") == "Sync interval (minutes)"
    assert "minimum 1" in _english_label("91037")


def test_nuvio_sync_interval_is_visible_only_when_authenticated():
    tree = ET.parse(SETTINGS_XML)

    setting = tree.find(".//group[@id='nuvio']/setting[@id='nuvio_sync_interval']")
    condition = setting.find("dependencies/dependency[@type='visible']/condition")

    assert condition.get("setting") == "nuvio_authenticated"
    assert condition.get("operator") == "is"
    assert condition.text == "true"


def test_nuvio_library_strings_are_defined_in_every_supported_catalogue():
    language_root = ENGLISH_STRINGS.parent.parent

    for catalogue in language_root.glob("*/strings.po"):
        content = catalogue.read_text()
        for string_id in range(91032, 91038):
            assert content.count(f'msgctxt "#{string_id}"') == 1, catalogue


def test_addon_version_setting_is_readonly_in_general_category():
    tree = ET.parse(SETTINGS_XML)

    general = tree.find(".//category[@id='general_category']")
    about_group = general.find("group[@id='about']")
    version = tree.find(".//setting[@id='addon_version']")

    assert about_group is not None
    assert version is not None
    assert version.findtext("enable") == "false"
    assert version.find("control[@type='edit'][@format='string']") is not None
    assert _english_label(about_group.get("label")) == "About"
    assert _english_label(version.get("label")) == "Version"


def test_about_strings_are_defined_in_every_supported_catalogue():
    language_root = ENGLISH_STRINGS.parent.parent

    for catalogue in language_root.glob("*/strings.po"):
        content = catalogue.read_text()
        for string_id in (91030, 91031):
            assert content.count(f'msgctxt "#{string_id}"') == 1, catalogue


def test_clear_search_cache_action_is_routed_and_translated():
    tree = ET.parse(SETTINGS_XML)
    action = tree.find(".//group[@id='cleanup']/setting[@id='clear_search_cache']")

    assert action.findtext("data").endswith("action=clear_search_cache)")
    for catalogue in ENGLISH_STRINGS.parent.parent.glob("*/strings.po"):
        content = catalogue.read_text(encoding="utf-8")
        for string_id in (91068, 91069, 91070):
            assert content.count(f'msgctxt "#{string_id}"') == 1, catalogue


def test_sources_groups_keep_each_provider_contiguous():
    tree = ET.parse(SETTINGS_XML)
    category = tree.find(".//category[@id='sources_category']")

    group_ids = [group.get("id") for group in category.findall("group")]

    assert group_ids == [
        "stremio_general",
        "stremio_addons_management",
        "stremio_catalogs_visibility",
        "stremio_rename_customization",
        "stremio_search_behavior",
        "nuvio",
        "nuvio_addons",
        "addon_requests",
        "jackett",
        "prowlarr",
        "radar",
        "jackgram",
        "external_scraper",
    ]



def test_torrserver_settings_are_opt_in_and_lan_is_android_only():
    group = ET.parse(SETTINGS_XML).find(".//group[@id='torrserver']")
    settings = {setting.get("id"): setting for setting in group.findall("setting")}
    assert {key: setting.findtext("default") for key, setting in settings.items()} == {
        "builtin_torrserver": "false",
        "builtin_torrserver_port": "5665",
        "builtin_torrserver_lan": "false",
        "torrserver_host": "127.0.0.1",
        "torrserver_port": "5665",
        "torrserver_login": "",
        "torrserver_password": "",
        "torrserver_ssl": "false",
        "ask_to_delete_torrent": "true",
        "torrserver_jacktorr_migrated": "false",
    }
    lan_dependencies = settings["builtin_torrserver_lan"].find("dependencies")
    visible = lan_dependencies.find("dependency[@type='visible']/condition")
    assert visible.attrib == {"on": "property", "name": "InfoBool"}
    assert visible.text == "System.Platform.Android"
    enabled = lan_dependencies.find("dependency[@type='enable']/condition")
    assert enabled.attrib == {"operator": "is", "setting": "builtin_torrserver"}
    assert enabled.text == "true"
    assert settings["torrserver_password"].findtext("control/hidden") == "true"
    assert settings["torrserver_jacktorr_migrated"].findtext("visible") == "false"


def test_torrserver_settings_strings_exist_in_every_catalogue():
    for catalogue in ENGLISH_STRINGS.parent.parent.glob("*/strings.po"):
        content = catalogue.read_text(encoding="utf-8")
        for string_id in range(91100, 91109):
            assert content.count(f'msgctxt "#{string_id}"') == 1, catalogue


def test_sources_group_labels_are_consistent():
    tree = ET.parse(SETTINGS_XML)
    category = tree.find(".//category[@id='sources_category']")

    labels = {
        group.get("id"): _english_label(group.get("label")) for group in category.findall("group")
    }

    assert labels["stremio_search_behavior"] == "Stremio: Cache & Diagnostics"
    assert labels["addon_requests"] == "Addon Requests"
    assert labels["jackett"] == "Jackett"
    assert labels["prowlarr"] == "Prowlarr"
    assert labels["radar"] == "Jacktook Radar"
    assert labels["jackgram"] == "Jackgram"
    assert labels["external_scraper"] == "External Scraper"


def test_shared_addon_timeout_lives_in_addon_requests_group():
    tree = ET.parse(SETTINGS_XML)
    group = tree.find(".//group[@id='addon_requests']")
    timeout = group.find("setting[@id='stremio_timeout']")

    assert timeout is not None
    assert _english_label(timeout.get("label")) == "Addon request timeout (seconds)"
    assert "Nuvio" in _english_label(timeout.get("help"))
    assert (
        tree.find(".//group[@id='stremio_search_behavior']/setting[@id='stremio_timeout']") is None
    )


def test_torrserver_settings_have_their_own_category():
    root = ET.parse(SETTINGS_XML).getroot()
    category = root.find(".//category[@id='torrserver_category']")
    assert category is not None
    assert _english_label(category.get("label")) == "TorrServer"
    groups = category.findall("group")
    assert [group.get("id") for group in groups] == ["torrserver", "torrserver_daemon"]
    assert [_english_label(group.get("label")) for group in groups] == ["Connection", "Daemon"]
    services = root.find(".//category[@id='services_category']")
    assert services.find("group[@id='torrserver']") is None
    assert services.find("group[@id='torrserver_daemon']") is None


def test_torrserver_remove_after_playback_is_enabled_by_default():
    root = ET.parse(SETTINGS_XML).getroot()
    connection = root.find(".//category[@id='torrserver_category']/group[@id='torrserver']")
    settings = connection.findall("setting")
    ids = [setting.get("id") for setting in settings]
    prompt = settings[ids.index("torrserver_ssl") + 1]
    assert prompt.get("id") == "ask_to_delete_torrent"
    assert prompt.get("type") == "boolean"
    assert prompt.findtext("default") == "true"
    assert prompt.find("control").get("type") == "toggle"
    assert _english_label(prompt.get("label")) == "Ask to remove torrent after streaming"
    assert _english_label("91167") == "Remove this torrent from TorrServer?"
    assert _english_label("91168") == "Remove torrent"


def test_skip_intro_provider_defaults_to_theintrodb_with_three_choices():
    tree = ET.parse(SETTINGS_XML)
    setting = tree.find(".//group[@id='skip_intro']/setting[@id='skip_intro_provider']")

    assert setting is not None
    assert setting.get("type") == "string"
    assert setting.get("label") == "91169"
    assert setting.get("help") == "91170"
    assert setting.findtext("default") == "theintrodb"
    assert {
        option.text: option.get("label") for option in setting.findall("constraints/options/option")
    } == {
        "theintrodb": "91171",
        "introhater": "91172",
        "automatic": "91173",
    }
    assert setting.find("control[@type='spinner'][@format='string']") is not None
    condition = setting.find("dependencies/dependency[@type='visible']/condition")
    assert condition.get("setting") == "skip_intro_enabled"
    assert condition.get("operator") == "is"
    assert condition.text == "true"
    assert _english_label("91169") == "Skip intro provider"
    assert _english_label("91171") == "TheIntroDB"
    assert _english_label("91172") == "IntroHater"
    assert _english_label("91173") == "Automatic"
    assert "IntroHater" in _english_label("91170")
    assert "Open Database License (ODbL)" in _english_label("91170")
    assert "selected skip provider" in _english_label("90166")
    assert "IntroDB" not in _english_label("90166")


def test_get_setting_reads_skip_intro_provider_spinner_values(monkeypatch):
    from types import SimpleNamespace

    from lib.utils.kodi import utils

    for provider in ("theintrodb", "introhater", "automatic"):
        monkeypatch.setattr(
            utils,
            "_load_settings_snapshot",
            lambda provider=provider: {"skip_intro_provider": provider},
        )
        assert utils.get_setting("skip_intro_provider", "theintrodb") == provider

    monkeypatch.setattr(utils, "_load_settings_snapshot", lambda: {})
    monkeypatch.setattr(utils, "ADDON", SimpleNamespace(getSetting=lambda _key: ""))
    assert utils.get_setting("skip_intro_provider", "theintrodb") == "theintrodb"


def test_skip_intro_provider_strings_are_localized_in_every_catalogue():
    language_root = ENGLISH_STRINGS.parent.parent

    for catalogue in language_root.glob("*/strings.po"):
        content = catalogue.read_text(encoding="utf-8")
        for string_id in range(91169, 91174):
            assert content.count(f'msgctxt "#{string_id}"') == 1, catalogue
        assert "ODbL" in content, catalogue


def test_language_folders_use_kodi_resource_names():
    # Kodi 23 dropped the fallback to folders named after the language ("English").
    language_root = SETTINGS_XML.parent / "language"
    folders = sorted(path.name for path in language_root.iterdir() if path.is_dir())
    assert folders == [
        "resource.language.en_gb",
        "resource.language.es_es",
        "resource.language.pt_br",
        "resource.language.pt_pt",
        "resource.language.ro_ro",
        "resource.language.ru_ru",
    ]
    for folder in folders:
        assert (language_root / folder / "strings.po").is_file()
