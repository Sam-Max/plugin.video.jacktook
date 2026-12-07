import pytest

from lib.utils.kodi import settings_backup


class FakeCache:
    def __init__(self):
        self.store = {}

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value, expires=None):
        self.store[key] = value


class FakeDialog:
    def yesno(self, *args, **kwargs):
        return True


def _settings_xml(tmp_path):
    settings_path = tmp_path / "settings.xml"
    settings_path.write_text(
        "<?xml version='1.0' encoding='utf-8'?>\n"
        "<settings version='1'>\n"
        "  <section id='plugin.video.jacktook'>\n"
        "    <category id='general'><group id='backup'>\n"
        "      <setting id='safe_value' type='string'><default /></setting>\n"
        "    </group></category>\n"
        "  </section>\n"
        "</settings>\n",
        encoding="utf-8",
    )
    return str(settings_path)


@pytest.fixture
def restore_env(monkeypatch, tmp_path):
    env = {
        "settings": [],
        "properties": [],
        "notifications": [],
        "dialogs": [],
        "cache": FakeCache(),
        "payload": None,
    }
    settings_path = _settings_xml(tmp_path)
    real_apply = settings_backup.apply_backup_payload

    monkeypatch.setattr(settings_backup, "_get_restore_source", lambda: "file")
    monkeypatch.setattr(settings_backup, "_get_restore_path", lambda: "/tmp/backup.json")
    monkeypatch.setattr(settings_backup.xbmcgui, "Dialog", FakeDialog)
    monkeypatch.setattr(
        settings_backup, "_load_backup_payload_from_file", lambda path: env["payload"]
    )
    monkeypatch.setattr(
        settings_backup,
        "apply_backup_payload",
        lambda payload: real_apply(payload, settings_xml_path=settings_path),
    )
    monkeypatch.setattr(settings_backup, "translation", lambda string_id: f"<{string_id}>")
    monkeypatch.setattr(
        settings_backup, "notification", lambda message: env["notifications"].append(message)
    )
    monkeypatch.setattr(settings_backup, "dialog_ok", lambda *args: env["dialogs"].append(args))
    monkeypatch.setattr(
        settings_backup,
        "set_setting",
        lambda setting_id, value: env["settings"].append((setting_id, value)),
    )
    monkeypatch.setattr(
        settings_backup,
        "set_cached_setting_property",
        lambda setting_id, value: env["properties"].append((setting_id, value)),
    )
    monkeypatch.setattr(settings_backup, "cache", env["cache"])
    return env


def _payload(**extra):
    payload = {"settings": {"safe_value": "restored"}, "dynamic_settings": {}, "cache": {}}
    payload.update(extra)
    return payload


@pytest.mark.parametrize("version", [2, 0, "1", None, True])
def test_restore_rejects_unsupported_backup_version_without_applying(restore_env, version):
    restore_env["payload"] = _payload(backup_version=version)

    settings_backup.restore_settings_backup()

    assert restore_env["notifications"] == ["<91083>"]
    assert restore_env["dialogs"] == []
    assert restore_env["settings"] == []
    assert restore_env["properties"] == []
    assert restore_env["cache"].store == {}


def test_restore_applies_current_backup_version(restore_env):
    restore_env["payload"] = _payload(backup_version=settings_backup.BACKUP_VERSION)

    settings_backup.restore_settings_backup()

    assert restore_env["settings"] == [("safe_value", "restored")]
    assert restore_env["notifications"] == ["<90266>"]
    assert restore_env["dialogs"] == []


def test_restore_applies_legacy_backup_without_version(restore_env):
    restore_env["payload"] = _payload()

    settings_backup.restore_settings_backup()

    assert restore_env["settings"] == [("safe_value", "restored")]
    assert restore_env["notifications"] == ["<90266>"]


def test_restore_still_reports_malformed_backup_as_invalid(restore_env):
    restore_env["payload"] = {"backup_version": 1, "settings": []}

    settings_backup.restore_settings_backup()

    assert restore_env["notifications"] == []
    assert restore_env["dialogs"] == [("<90267>", "<90270>")]
    assert restore_env["settings"] == []
