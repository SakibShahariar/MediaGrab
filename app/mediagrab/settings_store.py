"""Persistent user preferences for MediaGrab."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from mediagrab.file_visibility import DEFAULT_HIDDEN_FILE_TYPES, load_hidden_file_types, validate_hidden_file_types

DEFAULT_MAX_CONCURRENT_DOWNLOADS = 3
MIN_MAX_CONCURRENT_DOWNLOADS = 1
MAX_MAX_CONCURRENT_DOWNLOADS = 10
DEFAULT_RATE_LIMIT_KBPS = 0
MAX_RATE_LIMIT_KBPS = 1_000_000
DEFAULT_CONNECTIONS = 4
MAX_CONNECTIONS = 16
DEFAULT_PROXY_URL = ""
DEFAULT_NETWORK_AWARE = False
DEFAULT_AUTO_BACKUP = False
DEFAULT_THUMBNAILS = True
ACCENTS = ("system", "blue", "cyan", "emerald", "amber", "rose", "graphite")
DENSITIES = ("comfortable", "compact")
DEFAULT_ACCENT = "system"
DEFAULT_DENSITY = "comfortable"
DEFAULT_REDUCED_MOTION = False
DEFAULT_MINI_WINDOW = False
DEFAULT_MONITOR_CLIPBOARD = False


def _validated_bindings(value: object) -> dict[str, str]:
    """Validate saved GTK accelerator overrides; unknown actions are dropped."""
    from mediagrab.shortcuts import SHORTCUTS
    if value is None:
        return dict(SHORTCUTS)
    if not isinstance(value, dict):
        raise ValueError("key_bindings must be an object")
    result = dict(SHORTCUTS)
    for action, accelerator in value.items():
        if action not in SHORTCUTS:
            continue
        if (
            not isinstance(accelerator, str)
            or not 1 <= len(accelerator) <= 40
            or any(char.isspace() for char in accelerator)
            or "<" not in accelerator
        ):
            raise ValueError(f"invalid accelerator for {action}")
        result[action] = accelerator
    return result



def _validated_routing_rules(value: object) -> list[dict[str, object]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("routing_rules must be a list")
    rules: list[dict[str, object]] = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("routing rule must be an object")
        pattern = item.get("pattern")
        if not isinstance(pattern, str) or not pattern.strip() or len(pattern) > 128:
            raise ValueError("routing rule pattern is invalid")
        destination = item.get("destination")
        if destination is not None and (not isinstance(destination, str) or not destination.startswith("/")):
            raise ValueError("routing rule destination must be absolute")
        category = item.get("category")
        if category is not None and not isinstance(category, str):
            raise ValueError("routing rule category is invalid")
        rules.append({
            "pattern": pattern.strip(),
            "enabled": bool(item.get("enabled", True)),
            "destination": destination,
            "category": category or None,
        })
    return rules


def _validated_proxy(value: object) -> str:
    """Accept only credential-free http(s) proxies; secrets are never stored."""
    import re
    from urllib.parse import urlsplit
    if value is None or value == "":
        return ""
    if not isinstance(value, str) or len(value) > 256:
        raise ValueError("proxy_url must be a short string")
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("proxy_url must be an http(s) URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("proxy_url must not contain credentials")
    if re.search(r"[\x00-\x1f]", value):
        raise ValueError("proxy_url contains control characters")
    return value.strip()


def default_download_directory() -> Path:
    """Use the conventional per-user Downloads folder."""
    return Path.home() / "Downloads"


def default_settings_path() -> Path:
    """Return the XDG-compliant per-user configuration path."""
    configured = os.environ.get("XDG_CONFIG_HOME", "").strip()
    config_home = Path(configured) if configured else Path.home() / ".config"
    return config_home / "mediagrab" / "settings.json"


def load_settings(path: str | Path | None = None) -> dict[str, str | int]:
    """Load validated preferences, falling back safely when absent or malformed."""
    settings_path = Path(path) if path is not None else default_settings_path()
    try:
        raw: Any = json.loads(settings_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    destination = raw.get("download_directory")
    if not isinstance(destination, str) or not destination.strip():
        destination = str(default_download_directory())
    candidate = Path(destination).expanduser()
    if not candidate.is_absolute():
        candidate = default_download_directory()
    diagnostics_level = raw.get("diagnostics_level", "INFO")
    if not isinstance(diagnostics_level, str) or diagnostics_level.upper() not in {"ERROR", "WARNING", "INFO", "DEBUG"}:
        diagnostics_level = "INFO"
    max_concurrent = raw.get("max_concurrent_downloads", DEFAULT_MAX_CONCURRENT_DOWNLOADS)
    if (
        isinstance(max_concurrent, bool)
        or not isinstance(max_concurrent, int)
        or not MIN_MAX_CONCURRENT_DOWNLOADS <= max_concurrent <= MAX_MAX_CONCURRENT_DOWNLOADS
    ):
        max_concurrent = DEFAULT_MAX_CONCURRENT_DOWNLOADS
    notifications_enabled = raw.get("notifications_enabled", True)
    if not isinstance(notifications_enabled, bool):
        notifications_enabled = True
    rate_limit = raw.get("download_rate_limit_kbps", DEFAULT_RATE_LIMIT_KBPS)
    if (
        isinstance(rate_limit, bool)
        or not isinstance(rate_limit, int)
        or not 0 <= rate_limit <= MAX_RATE_LIMIT_KBPS
    ):
        rate_limit = DEFAULT_RATE_LIMIT_KBPS
    connections = raw.get("connections_per_download", DEFAULT_CONNECTIONS)
    if isinstance(connections, bool) or not isinstance(connections, int) or not 1 <= connections <= MAX_CONNECTIONS:
        connections = DEFAULT_CONNECTIONS
    proxy = _validated_proxy(raw.get("proxy_url", DEFAULT_PROXY_URL))
    auto_backup = raw.get("automatic_backups", DEFAULT_AUTO_BACKUP)
    if not isinstance(auto_backup, bool):
        auto_backup = DEFAULT_AUTO_BACKUP
    thumbnails = raw.get("extract_thumbnails", DEFAULT_THUMBNAILS)
    if not isinstance(thumbnails, bool):
        thumbnails = DEFAULT_THUMBNAILS
    network_aware = raw.get("network_aware", DEFAULT_NETWORK_AWARE)
    if not isinstance(network_aware, bool):
        network_aware = DEFAULT_NETWORK_AWARE
    accent = raw.get("accent", DEFAULT_ACCENT)
    if accent not in ACCENTS:
        accent = DEFAULT_ACCENT
    density = raw.get("density", DEFAULT_DENSITY)
    if density not in DENSITIES:
        density = DEFAULT_DENSITY
    reduced_motion = raw.get("reduced_motion", DEFAULT_REDUCED_MOTION)
    if not isinstance(reduced_motion, bool):
        reduced_motion = DEFAULT_REDUCED_MOTION
    mini_window = raw.get("mini_window", DEFAULT_MINI_WINDOW)
    if not isinstance(mini_window, bool):
        mini_window = DEFAULT_MINI_WINDOW
    monitor_clipboard = raw.get("monitor_clipboard", DEFAULT_MONITOR_CLIPBOARD)
    if not isinstance(monitor_clipboard, bool):
        monitor_clipboard = DEFAULT_MONITOR_CLIPBOARD
    hidden_file_types = load_hidden_file_types(raw.get("hidden_file_types", list(DEFAULT_HIDDEN_FILE_TYPES)))
    return {
        "download_directory": str(candidate),
        "diagnostics_level": diagnostics_level.upper(),
        "max_concurrent_downloads": max_concurrent,
        "notifications_enabled": notifications_enabled,
        "download_rate_limit_kbps": rate_limit,
        "connections_per_download": connections,
        "proxy_url": proxy,
        "key_bindings": _validated_bindings(raw.get("key_bindings")),
        "automatic_backups": auto_backup,
        "routing_rules": _validated_routing_rules(raw.get("routing_rules", [])),
        "extract_thumbnails": thumbnails,
        "network_aware": network_aware,
        "accent": accent,
        "density": density,
        "reduced_motion": reduced_motion,
        "mini_window": mini_window,
        "monitor_clipboard": monitor_clipboard,
        "hidden_file_types": hidden_file_types,
    }


def save_settings(settings: dict[str, str | int], path: str | Path | None = None) -> None:
    """Atomically save the supported settings as a per-user JSON file."""
    destination = settings.get("download_directory")
    if not isinstance(destination, str) or not destination.strip():
        raise ValueError("download_directory must be a non-empty path")
    directory = Path(destination).expanduser()
    if not directory.is_absolute():
        raise ValueError("download_directory must be an absolute path")

    diagnostics_level = settings.get("diagnostics_level", "INFO")
    if not isinstance(diagnostics_level, str) or diagnostics_level.upper() not in {"ERROR", "WARNING", "INFO", "DEBUG"}:
        raise ValueError("diagnostics_level must be ERROR, WARNING, INFO, or DEBUG")
    max_concurrent = settings.get("max_concurrent_downloads", DEFAULT_MAX_CONCURRENT_DOWNLOADS)
    if (
        isinstance(max_concurrent, bool)
        or not isinstance(max_concurrent, int)
        or not MIN_MAX_CONCURRENT_DOWNLOADS <= max_concurrent <= MAX_MAX_CONCURRENT_DOWNLOADS
    ):
        raise ValueError(
            "max_concurrent_downloads must be an integer between "
            f"{MIN_MAX_CONCURRENT_DOWNLOADS} and {MAX_MAX_CONCURRENT_DOWNLOADS}"
        )
    notifications_enabled = settings.get("notifications_enabled", True)
    if not isinstance(notifications_enabled, bool):
        raise ValueError("notifications_enabled must be a boolean")
    rate_limit = settings.get("download_rate_limit_kbps", DEFAULT_RATE_LIMIT_KBPS)
    if (
        isinstance(rate_limit, bool)
        or not isinstance(rate_limit, int)
        or not 0 <= rate_limit <= MAX_RATE_LIMIT_KBPS
    ):
        raise ValueError(
            "download_rate_limit_kbps must be an integer between 0 and "
            f"{MAX_RATE_LIMIT_KBPS} (0 means unlimited)"
        )
    connections = settings.get("connections_per_download", DEFAULT_CONNECTIONS)
    if isinstance(connections, bool) or not isinstance(connections, int) or not 1 <= connections <= MAX_CONNECTIONS:
        raise ValueError(f"connections_per_download must be between 1 and {MAX_CONNECTIONS}")
    settings_path = Path(path) if path is not None else default_settings_path()
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    auto_backup = settings.get("automatic_backups", DEFAULT_AUTO_BACKUP)
    if not isinstance(auto_backup, bool):
        raise ValueError("automatic_backups must be a boolean")
    thumbnails = settings.get("extract_thumbnails", DEFAULT_THUMBNAILS)
    if not isinstance(thumbnails, bool):
        raise ValueError("extract_thumbnails must be a boolean")
    network_aware = settings.get("network_aware", DEFAULT_NETWORK_AWARE)
    if not isinstance(network_aware, bool):
        raise ValueError("network_aware must be a boolean")
    accent = settings.get("accent", DEFAULT_ACCENT)
    if accent not in ACCENTS:
        raise ValueError("accent must be one of " + ", ".join(ACCENTS))
    density = settings.get("density", DEFAULT_DENSITY)
    if density not in DENSITIES:
        raise ValueError("density must be comfortable or compact")
    reduced_motion = settings.get("reduced_motion", DEFAULT_REDUCED_MOTION)
    if not isinstance(reduced_motion, bool):
        raise ValueError("reduced_motion must be a boolean")
    mini_window = settings.get("mini_window", DEFAULT_MINI_WINDOW)
    if not isinstance(mini_window, bool):
        raise ValueError("mini_window must be a boolean")
    monitor_clipboard = settings.get("monitor_clipboard", DEFAULT_MONITOR_CLIPBOARD)
    if not isinstance(monitor_clipboard, bool):
        raise ValueError("monitor_clipboard must be a boolean")
    hidden_file_types = validate_hidden_file_types(settings.get("hidden_file_types", list(DEFAULT_HIDDEN_FILE_TYPES)))
    if auto_backup and settings_path.is_file():
        _backup_settings_file(settings_path)
    thumbnails = settings.get("extract_thumbnails", DEFAULT_THUMBNAILS)
    if not isinstance(thumbnails, bool):
        raise ValueError("extract_thumbnails must be a boolean")
    payload = json.dumps({
        "download_directory": str(directory),
        "diagnostics_level": diagnostics_level.upper(),
        "max_concurrent_downloads": max_concurrent,
        "notifications_enabled": notifications_enabled,
        "download_rate_limit_kbps": rate_limit,
        "connections_per_download": connections,
        "proxy_url": _validated_proxy(settings.get("proxy_url", DEFAULT_PROXY_URL)),
        "key_bindings": _validated_bindings(settings.get("key_bindings")),
        "automatic_backups": auto_backup,
        "extract_thumbnails": thumbnails,
        "routing_rules": _validated_routing_rules(settings.get("routing_rules", [])),
        "network_aware": network_aware,
        "accent": accent,
        "density": density,
        "reduced_motion": reduced_motion,
        "mini_window": mini_window,
        "monitor_clipboard": monitor_clipboard,
        "hidden_file_types": hidden_file_types,
    }, indent=2) + "\n"
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{settings_path.name}.", suffix=".tmp", dir=settings_path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, settings_path)
    except Exception:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise


SETTINGS_EXPORT_FORMAT = "mediagrab-settings"
SETTINGS_EXPORT_VERSION = 1


def _validated_settings(settings: dict[str, Any]) -> dict[str, str | int | bool]:
    """Validate and normalize the settings fields supported by this version."""
    destination = settings.get("download_directory")
    if not isinstance(destination, str) or not destination.strip():
        raise ValueError("download_directory must be a non-empty path")
    directory = Path(destination).expanduser()
    if not directory.is_absolute():
        raise ValueError("download_directory must be an absolute path")

    diagnostics_level = settings.get("diagnostics_level", "INFO")
    if not isinstance(diagnostics_level, str) or diagnostics_level.upper() not in {"ERROR", "WARNING", "INFO", "DEBUG"}:
        raise ValueError("diagnostics_level must be ERROR, WARNING, INFO, or DEBUG")
    max_concurrent = settings.get("max_concurrent_downloads", DEFAULT_MAX_CONCURRENT_DOWNLOADS)
    if (
        isinstance(max_concurrent, bool)
        or not isinstance(max_concurrent, int)
        or not MIN_MAX_CONCURRENT_DOWNLOADS <= max_concurrent <= MAX_MAX_CONCURRENT_DOWNLOADS
    ):
        raise ValueError(
            "max_concurrent_downloads must be an integer between "
            f"{MIN_MAX_CONCURRENT_DOWNLOADS} and {MAX_MAX_CONCURRENT_DOWNLOADS}"
        )
    notifications_enabled = settings.get("notifications_enabled", True)
    if not isinstance(notifications_enabled, bool):
        raise ValueError("notifications_enabled must be a boolean")
    rate_limit = settings.get("download_rate_limit_kbps", DEFAULT_RATE_LIMIT_KBPS)
    if (
        isinstance(rate_limit, bool)
        or not isinstance(rate_limit, int)
        or not 0 <= rate_limit <= MAX_RATE_LIMIT_KBPS
    ):
        raise ValueError(
            "download_rate_limit_kbps must be an integer between 0 and "
            f"{MAX_RATE_LIMIT_KBPS} (0 means unlimited)"
        )
    connections = settings.get("connections_per_download", DEFAULT_CONNECTIONS)
    if isinstance(connections, bool) or not isinstance(connections, int) or not 1 <= connections <= MAX_CONNECTIONS:
        raise ValueError(f"connections_per_download must be between 1 and {MAX_CONNECTIONS}")
    auto_backup = settings.get("automatic_backups", DEFAULT_AUTO_BACKUP)
    if not isinstance(auto_backup, bool):
        raise ValueError("automatic_backups must be a boolean")
    thumbnails = settings.get("extract_thumbnails", DEFAULT_THUMBNAILS)
    if not isinstance(thumbnails, bool):
        raise ValueError("extract_thumbnails must be a boolean")
    network_aware = settings.get("network_aware", DEFAULT_NETWORK_AWARE)
    if not isinstance(network_aware, bool):
        raise ValueError("network_aware must be a boolean")
    accent = settings.get("accent", DEFAULT_ACCENT)
    if accent not in ACCENTS:
        raise ValueError("accent must be one of " + ", ".join(ACCENTS))
    density = settings.get("density", DEFAULT_DENSITY)
    if density not in DENSITIES:
        raise ValueError("density must be comfortable or compact")
    reduced_motion = settings.get("reduced_motion", DEFAULT_REDUCED_MOTION)
    if not isinstance(reduced_motion, bool):
        raise ValueError("reduced_motion must be a boolean")
    mini_window = settings.get("mini_window", DEFAULT_MINI_WINDOW)
    if not isinstance(mini_window, bool):
        raise ValueError("mini_window must be a boolean")
    monitor_clipboard = settings.get("monitor_clipboard", DEFAULT_MONITOR_CLIPBOARD)
    if not isinstance(monitor_clipboard, bool):
        raise ValueError("monitor_clipboard must be a boolean")
    hidden_file_types = validate_hidden_file_types(
        settings.get("hidden_file_types", list(DEFAULT_HIDDEN_FILE_TYPES))
    )
    return {
        "download_directory": str(directory),
        "diagnostics_level": diagnostics_level.upper(),
        "max_concurrent_downloads": max_concurrent,
        "notifications_enabled": notifications_enabled,
        "download_rate_limit_kbps": rate_limit,
        "connections_per_download": connections,
        "proxy_url": _validated_proxy(settings.get("proxy_url", DEFAULT_PROXY_URL)),
        "key_bindings": _validated_bindings(settings.get("key_bindings")),
        "automatic_backups": auto_backup,
        "extract_thumbnails": thumbnails,
        "routing_rules": _validated_routing_rules(settings.get("routing_rules", [])),
        "network_aware": network_aware,
        "accent": accent,
        "density": density,
        "reduced_motion": reduced_motion,
        "mini_window": mini_window,
        "monitor_clipboard": monitor_clipboard,
        "hidden_file_types": hidden_file_types,
    }


def export_settings(
    destination: str | Path,
    settings_path: str | Path | None = None,
    *,
    include_queue: bool = False,
    include_history: bool = False,
) -> None:
    """Export supported preferences without credentials or other secret material."""
    settings = load_settings(settings_path)
    exported: dict[str, Any] = {
        "format": SETTINGS_EXPORT_FORMAT,
        "version": SETTINGS_EXPORT_VERSION,
        "settings": settings,
    }
    if include_queue:
        from mediagrab.queue_store import load_queue
        exported["queue"] = load_queue()
    if include_history:
        from mediagrab.history_store import load_history
        exported["history"] = load_history()
    payload = json.dumps(exported, indent=2) + "\n"
    target = Path(destination)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, target)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def _backup_settings_file(settings_path: Path) -> Path | None:
    """Atomically preserve the current settings file beside it before replacement."""
    if not settings_path.is_file():
        return None
    backup_path = settings_path.with_suffix(settings_path.suffix + ".bak")
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{backup_path.name}.", suffix=".tmp", dir=settings_path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(settings_path.read_bytes())
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, backup_path)
    except Exception:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return backup_path


def import_settings(
    source: str | Path,
    settings_path: str | Path | None = None,
    *,
    backup: bool = True,
    restore_queue: bool = False,
    restore_history: bool = False,
) -> None:
    """Validate an export, back up current preferences, then replace them."""
    try:
        payload = json.loads(Path(source).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("settings export is unreadable or invalid JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("settings export must be a JSON object")
    if payload.get("format") != SETTINGS_EXPORT_FORMAT:
        raise ValueError("unrecognized settings export format")
    if payload.get("version") != SETTINGS_EXPORT_VERSION:
        raise ValueError("unsupported settings export version")
    raw_settings = payload.get("settings")
    if not isinstance(raw_settings, dict):
        raise ValueError("settings export must contain a settings object")
    validated = _validated_settings(raw_settings)
    target = Path(settings_path) if settings_path is not None else default_settings_path()
    if backup:
        _backup_settings_file(target)
    save_settings(validated, target)
    if restore_queue and "queue" in payload:
        entries = payload["queue"]
        if not isinstance(entries, list) or len(entries) > 1000:
            raise ValueError("exported queue must be a list of at most 1000 entries")
        if any(not isinstance(item, dict) for item in entries):
            raise ValueError("exported queue entries must be objects")
        from mediagrab.queue_store import save_queue
        save_queue(entries)
    if restore_history and "history" in payload:
        records = payload["history"]
        if not isinstance(records, list) or len(records) > 1000:
            raise ValueError("exported history must be a list of at most 1000 entries")
        from mediagrab.history_store import save_history
        save_history(records)


def restore_settings_backup(settings_path: str | Path | None = None) -> dict[str, str | int | bool]:
    """Restore the validated adjacent backup without overwriting that backup."""
    target = Path(settings_path) if settings_path is not None else default_settings_path()
    backup_path = target.with_suffix(target.suffix + ".bak")
    try:
        raw: Any = json.loads(backup_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("settings backup is missing or unreadable") from exc
    if not isinstance(raw, dict):
        raise ValueError("settings backup must be a JSON object")
    validated = _validated_settings(raw)
    save_settings(validated, target)
    return validated
