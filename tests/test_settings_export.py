"""Tests for versioned settings export and import."""

import json
from pathlib import Path

import pytest

from mediagrab.settings_store import (
    export_settings, import_settings, load_settings, restore_settings_backup, save_settings,
)


def test_export_import_round_trip_supported_preferences(tmp_path: Path) -> None:
    source_settings = tmp_path / "source" / "settings.json"
    exported = tmp_path / "portable" / "settings.json"
    restored_settings = tmp_path / "restored" / "settings.json"
    preferences = {
        "download_directory": str(tmp_path / "Media"),
        "diagnostics_level": "DEBUG",
        "max_concurrent_downloads": 7,
        "notifications_enabled": False,
        "download_rate_limit_kbps": 256,
        "connections_per_download": 1,
        "proxy_url": "",
        "automatic_backups": False,
        "extract_thumbnails": True,
        "network_aware": False,
        "accent": "system",
        "density": "comfortable",
        "reduced_motion": False,
        "mini_window": False,
        "monitor_clipboard": False,
        "hidden_file_types": ["documents", "archives"],
        "routing_rules": [],
        "key_bindings": {
            "add-download": "<Control>n",
            "focus-search": "<Control>f",
            "open-history": "<Control><Shift>h",
            "open-command-palette": "<Control>k",
            "open-diagnostics": "<Control><Shift>d",
            "toggle-focused-download": "<Control><Shift>p",
            "retry-focused-download": "<Control><Shift>r",
            "cancel-focused-download": "<Control><Shift>x",
            "open-focused-file": "<Control><Shift>o",
        },
    }
    save_settings(preferences, source_settings)

    export_settings(exported, source_settings)
    payload = json.loads(exported.read_text(encoding="utf-8"))
    assert payload["format"] == "mediagrab-settings"
    assert payload["version"] == 1
    assert payload["settings"] == preferences

    import_settings(exported, restored_settings)
    assert load_settings(restored_settings) == preferences


def test_export_does_not_include_unknown_or_secret_fields(tmp_path: Path) -> None:
    source = tmp_path / "settings.json"
    exported = tmp_path / "export.json"
    save_settings({"download_directory": str(tmp_path / "Downloads")}, source)
    raw = json.loads(source.read_text(encoding="utf-8"))
    raw["access_token"] = "must-not-export"
    source.write_text(json.dumps(raw), encoding="utf-8")

    export_settings(exported, source)
    text = exported.read_text(encoding="utf-8")
    assert "access_token" not in text
    assert "must-not-export" not in text


@pytest.mark.parametrize(
    "payload",
    [
        "not json",
        "[]",
        '{"format":"other","version":1,"settings":{}}',
        '{"format":"mediagrab-settings","version":99,"settings":{}}',
        '{"format":"mediagrab-settings","version":1,"settings":[]} ',
        '{"format":"mediagrab-settings","version":1,"settings":{"download_directory":"relative"}}',
        '{"format":"mediagrab-settings","version":1,"settings":{"download_directory":"/tmp","notifications_enabled":"false"}}',
        '{"format":"mediagrab-settings","version":1,"settings":{"download_directory":"/tmp","hidden_file_types":["unknown"]}}',
    ],
)
def test_invalid_exports_are_rejected_without_changing_existing_settings(
    tmp_path: Path, payload: str
) -> None:
    current = tmp_path / "settings.json"
    exported = tmp_path / "import.json"
    original = {
        "download_directory": str(tmp_path / "Existing"),
        "diagnostics_level": "WARNING",
        "max_concurrent_downloads": 4,
        "notifications_enabled": True,
        "download_rate_limit_kbps": 0,
        "connections_per_download": 1,
        "proxy_url": "",
        "automatic_backups": False,
        "extract_thumbnails": True,
        "network_aware": False,
        "accent": "system",
        "density": "comfortable",
        "reduced_motion": False,
        "mini_window": False,
        "monitor_clipboard": False,
        "hidden_file_types": ["documents", "png"],
        "routing_rules": [],
        "key_bindings": {
            "add-download": "<Control>n",
            "focus-search": "<Control>f",
            "open-history": "<Control><Shift>h",
            "open-command-palette": "<Control>k",
            "open-diagnostics": "<Control><Shift>d",
            "toggle-focused-download": "<Control><Shift>p",
            "retry-focused-download": "<Control><Shift>r",
            "cancel-focused-download": "<Control><Shift>x",
            "open-focused-file": "<Control><Shift>o",
        },
    }
    save_settings(original, current)
    exported.write_text(payload, encoding="utf-8")

    with pytest.raises(ValueError):
        import_settings(exported, current)

    assert load_settings(current) == original
    assert not current.with_suffix(".json.bak").exists()


def test_import_creates_atomic_backup_of_previous_settings(tmp_path: Path) -> None:
    current = tmp_path / "settings.json"
    exported = tmp_path / "import.json"
    original = {
        "download_directory": str(tmp_path / "Original"),
        "diagnostics_level": "WARNING",
        "max_concurrent_downloads": 4,
        "notifications_enabled": True,
        "download_rate_limit_kbps": 0,
        "connections_per_download": 1,
        "proxy_url": "",
        "automatic_backups": False,
        "extract_thumbnails": True,
        "network_aware": False,
        "accent": "system",
        "density": "comfortable",
        "reduced_motion": False,
        "mini_window": False,
        "monitor_clipboard": False,
        "hidden_file_types": ["documents", "png"],
        "routing_rules": [],
        "key_bindings": {
            "add-download": "<Control>n",
            "focus-search": "<Control>f",
            "open-history": "<Control><Shift>h",
            "open-command-palette": "<Control>k",
            "open-diagnostics": "<Control><Shift>d",
            "toggle-focused-download": "<Control><Shift>p",
            "retry-focused-download": "<Control><Shift>r",
            "cancel-focused-download": "<Control><Shift>x",
            "open-focused-file": "<Control><Shift>o",
        },
    }
    replacement = {
        "download_directory": str(tmp_path / "Replacement"),
        "diagnostics_level": "DEBUG",
        "max_concurrent_downloads": 6,
        "notifications_enabled": False,
        "download_rate_limit_kbps": 0,
        "connections_per_download": 1,
        "proxy_url": "",
        "automatic_backups": False,
        "extract_thumbnails": True,
        "network_aware": False,
        "accent": "system",
        "density": "comfortable",
        "reduced_motion": False,
        "mini_window": False,
        "monitor_clipboard": False,
        "hidden_file_types": ["documents", "png"],
        "routing_rules": [],
        "key_bindings": {
            "add-download": "<Control>n",
            "focus-search": "<Control>f",
            "open-history": "<Control><Shift>h",
            "open-command-palette": "<Control>k",
            "open-diagnostics": "<Control><Shift>d",
            "toggle-focused-download": "<Control><Shift>p",
            "retry-focused-download": "<Control><Shift>r",
            "cancel-focused-download": "<Control><Shift>x",
            "open-focused-file": "<Control><Shift>o",
        },
    }
    save_settings(original, current)
    exported.write_text(json.dumps({
        "format": "mediagrab-settings",
        "version": 1,
        "settings": replacement,
    }), encoding="utf-8")

    import_settings(exported, current)

    backup = current.with_suffix(".json.bak")
    assert json.loads(backup.read_text(encoding="utf-8")) == original
    assert load_settings(current) == replacement
    assert not list(tmp_path.glob("*.tmp"))


def test_import_can_skip_settings_backup(tmp_path: Path) -> None:
    current = tmp_path / "settings.json"
    exported = tmp_path / "import.json"
    original = {"download_directory": str(tmp_path / "Original")}
    replacement = {"download_directory": str(tmp_path / "Replacement")}
    save_settings(original, current)
    exported.write_text(json.dumps({
        "format": "mediagrab-settings",
        "version": 1,
        "settings": replacement,
    }), encoding="utf-8")

    import_settings(exported, current, backup=False)

    assert load_settings(current)["download_directory"] == replacement["download_directory"]
    assert not current.with_suffix(".json.bak").exists()


def test_restore_settings_backup_restores_previous_preferences(tmp_path: Path) -> None:
    current = tmp_path / "settings.json"
    exported = tmp_path / "import.json"
    original = {
        "download_directory": str(tmp_path / "Original"),
        "diagnostics_level": "WARNING",
        "max_concurrent_downloads": 4,
        "notifications_enabled": True,
        "download_rate_limit_kbps": 0,
        "connections_per_download": 1,
        "proxy_url": "",
        "automatic_backups": False,
        "extract_thumbnails": True,
        "network_aware": False,
        "accent": "system",
        "density": "comfortable",
        "reduced_motion": False,
        "mini_window": False,
        "monitor_clipboard": False,
        "hidden_file_types": ["documents", "png"],
        "routing_rules": [],
        "key_bindings": {
            "add-download": "<Control>n",
            "focus-search": "<Control>f",
            "open-history": "<Control><Shift>h",
            "open-command-palette": "<Control>k",
            "open-diagnostics": "<Control><Shift>d",
            "toggle-focused-download": "<Control><Shift>p",
            "retry-focused-download": "<Control><Shift>r",
            "cancel-focused-download": "<Control><Shift>x",
            "open-focused-file": "<Control><Shift>o",
        },
    }
    replacement = {
        "download_directory": str(tmp_path / "Replacement"),
        "diagnostics_level": "DEBUG",
        "max_concurrent_downloads": 6,
        "notifications_enabled": False,
        "download_rate_limit_kbps": 0,
        "connections_per_download": 1,
        "proxy_url": "",
        "automatic_backups": False,
        "extract_thumbnails": True,
        "network_aware": False,
        "accent": "system",
        "density": "comfortable",
        "reduced_motion": False,
        "mini_window": False,
        "monitor_clipboard": False,
        "hidden_file_types": ["documents", "png"],
        "routing_rules": [],
        "key_bindings": {
            "add-download": "<Control>n",
            "focus-search": "<Control>f",
            "open-history": "<Control><Shift>h",
            "open-command-palette": "<Control>k",
            "open-diagnostics": "<Control><Shift>d",
            "toggle-focused-download": "<Control><Shift>p",
            "retry-focused-download": "<Control><Shift>r",
            "cancel-focused-download": "<Control><Shift>x",
            "open-focused-file": "<Control><Shift>o",
        },
    }
    save_settings(original, current)
    exported.write_text(json.dumps({
        "format": "mediagrab-settings", "version": 1, "settings": replacement,
    }), encoding="utf-8")
    import_settings(exported, current)

    assert restore_settings_backup(current) == original
    assert load_settings(current) == original
    assert json.loads(current.with_suffix(".json.bak").read_text(encoding="utf-8")) == original


def test_restore_rejects_missing_or_invalid_backup_without_changing_settings(tmp_path: Path) -> None:
    current = tmp_path / "settings.json"
    original = {"download_directory": str(tmp_path / "Original")}
    save_settings(original, current)
    with pytest.raises(ValueError, match="missing or unreadable"):
        restore_settings_backup(current)
    assert load_settings(current)["download_directory"] == original["download_directory"]

    current.with_suffix(".json.bak").write_text('{"download_directory":"relative"}', encoding="utf-8")
    with pytest.raises(ValueError, match="absolute path"):
        restore_settings_backup(current)
    assert load_settings(current)["download_directory"] == original["download_directory"]


def test_queue_can_be_exported_and_imported(tmp_path: Path) -> None:
    from mediagrab.queue_store import default_queue_path
    from mediagrab.settings_store import export_settings, import_settings
    source_settings = tmp_path / "source.json"
    export = tmp_path / "export.json"
    save_settings({"download_directory": str(tmp_path)}, source_settings)
    queue_path = default_queue_path()
    queue_path.parent.mkdir(parents=True, exist_ok=True)
    original = queue_path.read_text() if queue_path.exists() else None
    try:
        queue_path.write_text(json.dumps([{
            "url": "https://example.test/master.m3u8",
            "category": "Streams",
            "start_at": "2026-12-01 09:30",
        }]))
        export_settings(export, source_settings, include_queue=True)
        payload = json.loads(export.read_text())
        assert payload["queue"][0]["category"] == "Streams"
        queue_path.write_text("[]")
        import_settings(export, tmp_path / "restored.json", restore_queue=True)
        restored = json.loads(queue_path.read_text())
        assert restored[0]["start_at"] == "2026-12-01 09:30"
    finally:
        if original is None:
            queue_path.unlink(missing_ok=True)
        else:
            queue_path.write_text(original)


def test_history_can_be_exported_and_imported(tmp_path: Path) -> None:
    from mediagrab.history_store import default_history_path, save_history
    from mediagrab.settings_store import export_settings, import_settings
    source_settings = tmp_path / "source.json"
    export = tmp_path / "export.json"
    save_settings({"download_directory": str(tmp_path)}, source_settings)
    history_path = default_history_path()
    history_path.parent.mkdir(parents=True, exist_ok=True)
    original = history_path.read_text() if history_path.exists() else None
    try:
        save_history([{
            "source_url": "https://example.test/video.mp4", "filename": "video.mp4",
            "destination": str(tmp_path), "size": 10, "outcome": "Completed",
            "timestamp": "2026-11-30T00:00:00+00:00",
        }], history_path)
        export_settings(export, source_settings, include_history=True)
        assert json.loads(export.read_text())["history"][0]["filename"] == "video.mp4"
        save_history([], history_path)
        import_settings(export, tmp_path / "restored.json", restore_history=True)
        assert json.loads(history_path.read_text())[0]["filename"] == "video.mp4"
    finally:
        if original is None:
            history_path.unlink(missing_ok=True)
        else:
            history_path.write_text(original)
