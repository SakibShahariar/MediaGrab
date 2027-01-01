"""Tests for persistent download-folder preferences."""

import json
from pathlib import Path

import pytest

from mediagrab.settings_store import default_download_directory, load_settings, save_settings


def test_missing_or_corrupt_settings_use_downloads(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    assert load_settings(path)["download_directory"] == str(default_download_directory())
    path.write_text("{bad", encoding="utf-8")
    assert load_settings(path)["download_directory"] == str(default_download_directory())


def test_save_and_load_settings_atomically(tmp_path: Path) -> None:
    path = tmp_path / "config" / "settings.json"
    selected = tmp_path / "My Downloads"
    save_settings({"download_directory": str(selected)}, path)
    assert load_settings(path)["download_directory"] == str(selected)
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "download_directory": str(selected),
        "diagnostics_level": "INFO",
        "max_concurrent_downloads": 3,
        "notifications_enabled": True,
        "download_rate_limit_kbps": 0,
        "connections_per_download": 4,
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
    assert not list(path.parent.glob("*.tmp"))


def test_relative_or_empty_paths_are_rejected_or_safely_defaulted(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"download_directory": "../downloads"}), encoding="utf-8")
    assert load_settings(path)["download_directory"] == str(default_download_directory())
    with pytest.raises(ValueError, match="absolute path"):
        save_settings({"download_directory": "relative"}, path)
    with pytest.raises(ValueError, match="non-empty"):
        save_settings({"download_directory": ""}, path)


def test_unexpected_json_shape_falls_back_to_defaults(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(["not", "a", "mapping"]), encoding="utf-8")
    assert load_settings(path)["download_directory"] == str(default_download_directory())


def test_default_settings_path_respects_xdg_config_home(monkeypatch, tmp_path: Path) -> None:
    from mediagrab.settings_store import default_settings_path
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    assert default_settings_path() == tmp_path / "config" / "mediagrab" / "settings.json"
    monkeypatch.setenv("XDG_CONFIG_HOME", "")
    assert default_settings_path() == Path.home() / ".config" / "mediagrab" / "settings.json"



def test_diagnostics_verbosity_is_validated_and_persisted(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    assert load_settings(path)["diagnostics_level"] == "INFO"
    save_settings({
        "download_directory": str(tmp_path / "Downloads"),
        "diagnostics_level": "DEBUG",
    }, path)
    assert load_settings(path)["diagnostics_level"] == "DEBUG"
    path.write_text(json.dumps({
        "download_directory": str(tmp_path / "Downloads"),
        "diagnostics_level": "TRACE",
    }), encoding="utf-8")
    assert load_settings(path)["diagnostics_level"] == "INFO"
    with pytest.raises(ValueError, match="diagnostics_level"):
        save_settings({
            "download_directory": str(tmp_path / "Downloads"),
            "diagnostics_level": "TRACE",
        }, path)



@pytest.mark.parametrize("limit", [1, 2, 3, 5, 10])
def test_max_concurrent_download_limit_is_persisted(tmp_path: Path, limit: int) -> None:
    path = tmp_path / "settings.json"
    save_settings({
        "download_directory": str(tmp_path / "Downloads"),
        "diagnostics_level": "INFO",
        "max_concurrent_downloads": limit,
    }, path)
    assert load_settings(path)["max_concurrent_downloads"] == limit


@pytest.mark.parametrize("limit", [0, 11, -1, True, "4", 2.5])
def test_invalid_max_concurrent_download_limit_is_rejected(tmp_path: Path, limit) -> None:
    path = tmp_path / "settings.json"
    with pytest.raises(ValueError, match="max_concurrent_downloads"):
        save_settings({
            "download_directory": str(tmp_path / "Downloads"),
            "diagnostics_level": "INFO",
            "max_concurrent_downloads": limit,
        }, path)


def test_legacy_settings_default_to_three_concurrent_downloads(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({
        "download_directory": str(tmp_path / "Downloads"),
        "diagnostics_level": "DEBUG",
    }), encoding="utf-8")
    assert load_settings(path)["max_concurrent_downloads"] == 3


def test_invalid_saved_concurrency_falls_back_to_default(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({
        "download_directory": str(tmp_path / "Downloads"),
        "max_concurrent_downloads": 100,
    }), encoding="utf-8")
    assert load_settings(path)["max_concurrent_downloads"] == 3



def test_notification_preference_is_persisted(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    save_settings({
        "download_directory": str(tmp_path / "Downloads"),
        "diagnostics_level": "INFO",
        "max_concurrent_downloads": 4,
        "notifications_enabled": False,
    }, path)
    assert load_settings(path)["notifications_enabled"] is False


def test_invalid_notification_preference_defaults_on_when_loading(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({
        "download_directory": str(tmp_path / "Downloads"),
        "notifications_enabled": "false",
    }), encoding="utf-8")
    assert load_settings(path)["notifications_enabled"] is True


def test_invalid_notification_preference_is_rejected_when_saving(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    with pytest.raises(ValueError, match="notifications_enabled"):
        save_settings({
            "download_directory": str(tmp_path / "Downloads"),
            "notifications_enabled": "false",
        }, path)


@pytest.mark.parametrize("limit", [0, 64, 2048, 1_000_000])
def test_download_rate_limit_is_persisted(tmp_path: Path, limit: int) -> None:
    path = tmp_path / "settings.json"
    save_settings({
        "download_directory": str(tmp_path),
        "max_concurrent_downloads": 3,
        "notifications_enabled": True,
        "download_rate_limit_kbps": limit,
    }, path)
    assert load_settings(path)["download_rate_limit_kbps"] == limit


def test_invalid_download_rate_limit_is_rejected_and_defaulted(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    with pytest.raises(ValueError, match="download_rate_limit_kbps"):
        save_settings({
            "download_directory": str(tmp_path), "download_rate_limit_kbps": -1,
        }, path)
    path.write_text('{"download_rate_limit_kbps": "fast"}')
    assert load_settings(path)["download_rate_limit_kbps"] == 0


def test_proxy_url_is_persisted_and_credentials_rejected(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    save_settings({"download_directory": str(tmp_path), "proxy_url": "http://proxy.test:8080"}, path)
    assert load_settings(path)["proxy_url"] == "http://proxy.test:8080"
    with pytest.raises(ValueError, match="credentials"):
        save_settings({"download_directory": str(tmp_path), "proxy_url": "http://user:pass@proxy.test:8080"}, path)


def test_custom_key_binding_is_persisted_and_validated(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    bindings = {"add-download": "<Control><Alt>n"}
    save_settings({"download_directory": str(tmp_path), "key_bindings": bindings}, path)
    assert load_settings(path)["key_bindings"]["add-download"] == "<Control><Alt>n"
    with pytest.raises(ValueError, match="accelerator"):
        save_settings({"download_directory": str(tmp_path), "key_bindings": {"add-download": "n"}}, path)


def test_automatic_backup_is_written_before_save(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    save_settings({"download_directory": str(tmp_path)}, path)
    save_settings({"download_directory": str(tmp_path), "automatic_backups": True}, path)
    backup = path.with_suffix(".json.bak")
    assert backup.is_file()
    assert load_settings(path)["automatic_backups"] is True


def test_thumbnail_preference_is_persisted(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    save_settings({"download_directory": str(tmp_path), "extract_thumbnails": False}, path)
    assert load_settings(path)["extract_thumbnails"] is False


def test_routing_rules_are_validated_and_persisted(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    rules = [{"pattern": "*.mp4", "destination": str(tmp_path / "Videos"), "enabled": True, "category": "Videos"}]
    save_settings({"download_directory": str(tmp_path), "routing_rules": rules}, path)
    assert load_settings(path)["routing_rules"][0]["pattern"] == "*.mp4"


def test_network_aware_setting_is_validated(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    save_settings({"download_directory": str(tmp_path), "network_aware": True}, path)
    assert load_settings(path)["network_aware"] is True
    with pytest.raises(ValueError, match="network_aware must be a boolean"):
        save_settings({"download_directory": str(tmp_path), "network_aware": "yes"}, path)
    assert load_settings(path)["network_aware"] is True


def test_appearance_settings_are_validated(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    save_settings({
        "download_directory": str(tmp_path),
        "accent": "emerald",
        "density": "compact",
        "reduced_motion": True,
    }, path)
    loaded = load_settings(path)
    assert loaded["accent"] == "emerald"
    assert loaded["density"] == "compact"
    assert loaded["reduced_motion"] is True
    with pytest.raises(ValueError, match="accent must be"):
        save_settings({"download_directory": str(tmp_path), "accent": "neon"}, path)



def test_hidden_file_type_preferences_are_persisted_and_validated(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    defaults = load_settings(path)
    assert defaults["hidden_file_types"] == ["documents", "png"]
    save_settings({
        "download_directory": str(tmp_path / "Downloads"),
        "hidden_file_types": ["archives", "fonts", "png"],
    }, path)
    assert load_settings(path)["hidden_file_types"] == ["png", "archives", "fonts"]
    with pytest.raises(ValueError, match="hidden_file_types"):
        save_settings({
            "download_directory": str(tmp_path / "Downloads"),
            "hidden_file_types": "documents",
        }, path)
    with pytest.raises(ValueError, match="unknown hidden file types"):
        save_settings({
            "download_directory": str(tmp_path / "Downloads"),
            "hidden_file_types": ["unknown"],
        }, path)


def test_invalid_saved_hidden_file_types_fall_back_to_safe_defaults(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({
        "download_directory": str(tmp_path / "Downloads"),
        "hidden_file_types": ["documents", "unknown"],
    }), encoding="utf-8")
    assert load_settings(path)["hidden_file_types"] == ["documents", "png"]
