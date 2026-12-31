"""Private, bounded local history for completed and interrupted downloads."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from mediagrab.url_utils import redact_url

MAX_HISTORY_ENTRIES = 1000
_REQUIRED_FIELDS = ("source_url", "filename", "destination", "outcome", "timestamp")
_CHECKSUM_STATES = {"not-requested", "passed", "failed", "incomplete"}


def default_history_path() -> Path:
    """Return the per-user XDG state path for download history."""
    configured = os.environ.get("XDG_STATE_HOME", "").strip()
    state_home = Path(configured).expanduser() if configured else Path.home() / ".local" / "state"
    if not state_home.is_absolute():
        state_home = Path.home() / ".local" / "state"
    return state_home / "mediagrab" / "history.json"


def _fsync_history_directory(directory: Path) -> None:
    """Persist history-file renames and quarantine moves."""
    descriptor = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _quarantine_corrupt_history(history_path: Path) -> Path | None:
    """Preserve corrupt history for manual recovery before a later write."""
    backup = history_path.with_name(history_path.name + ".corrupt")
    index = 1
    while backup.exists():
        backup = history_path.with_name(f"{history_path.name}.corrupt.{index}")
        index += 1
    try:
        os.replace(history_path, backup)
        _fsync_history_directory(history_path.parent)
    except OSError:
        return None
    return backup


def load_history(path: str | Path | None = None) -> list[dict[str, Any]]:
    """Load valid history; quarantine malformed files instead of silently losing them."""
    history_path = Path(path) if path is not None else default_history_path()
    try:
        raw: Any = json.loads(history_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (UnicodeError, json.JSONDecodeError):
        _quarantine_corrupt_history(history_path)
        return []
    except OSError:
        return []
    if not isinstance(raw, list):
        _quarantine_corrupt_history(history_path)
        return []
    entries: list[dict[str, Any]] = []
    for item in raw[-MAX_HISTORY_ENTRIES:]:
        if not isinstance(item, dict):
            continue
        if any(not isinstance(item.get(field), str) for field in _REQUIRED_FIELDS):
            continue
        size = item.get("size")
        if size is not None and (isinstance(size, bool) or not isinstance(size, int) or size < 0):
            continue
        duration = item.get("duration_seconds")
        average_speed = item.get("average_speed_bps")
        if duration is not None and (isinstance(duration, bool) or not isinstance(duration, (int, float)) or not math.isfinite(duration) or duration < 0):
            duration = None
        if average_speed is not None and (isinstance(average_speed, bool) or not isinstance(average_speed, (int, float)) or not math.isfinite(average_speed) or average_speed < 0):
            average_speed = None
        entries.append({
            "source_url": item["source_url"],
            **({"source_fingerprint": item["source_fingerprint"]} if isinstance(item.get("source_fingerprint"), str) and re.fullmatch(r"[0-9a-f]{64}", item["source_fingerprint"]) else {}),
            "filename": item["filename"],
            "destination": item["destination"],
            "size": size,
            "outcome": item["outcome"],
            "timestamp": item["timestamp"],
            "duration_seconds": duration,
            "average_speed_bps": average_speed,
            "category": item.get("category") if isinstance(item.get("category"), str) else "Uncategorized",
            "checksum_status": (
                item.get("checksum_status")
                if item.get("checksum_status") in _CHECKSUM_STATES
                else "not-requested"
            ),
            **({"metadata": item["metadata"]} if isinstance(item.get("metadata"), dict) else {}),
        })
    return entries


def append_history(entry: dict[str, Any], path: str | Path | None = None) -> None:
    """Atomically append one normalized record, retaining only the newest entries."""
    if not isinstance(entry, dict) or any(not isinstance(entry.get(field), str) for field in _REQUIRED_FIELDS):
        raise ValueError("History entry is missing required text fields")
    size = entry.get("size")
    if size is not None and (isinstance(size, bool) or not isinstance(size, int) or size < 0):
        raise ValueError("History size must be a non-negative integer or null")
    duration = entry.get("duration_seconds")
    average_speed = entry.get("average_speed_bps")
    for field, value in (("duration_seconds", duration), ("average_speed_bps", average_speed)):
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0):
            raise ValueError(f"{field} must be a finite non-negative number or null")
    checksum_status = entry.get("checksum_status", "not-requested")
    if checksum_status not in _CHECKSUM_STATES:
        raise ValueError("checksum_status must be not-requested, passed, failed, or incomplete")
    normalized = {
        "source_url": redact_url(entry["source_url"]),
        **({"source_fingerprint": entry["source_fingerprint"]} if isinstance(entry.get("source_fingerprint"), str) and re.fullmatch(r"[0-9a-f]{64}", entry["source_fingerprint"]) else {}),
        "filename": entry["filename"],
        "destination": entry["destination"],
        "size": size,
        "outcome": entry["outcome"],
        "timestamp": entry["timestamp"],
        "duration_seconds": duration,
        "average_speed_bps": average_speed,
        "category": entry.get("category", "Uncategorized") if isinstance(entry.get("category", "Uncategorized"), str) else "Uncategorized",
        "checksum_status": checksum_status,
        **({"metadata": entry["metadata"]} if isinstance(entry.get("metadata"), dict) else {}),
    }
    history_path = Path(path) if path is not None else default_history_path()
    history_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        history_path.parent.chmod(0o700)
    except OSError:
        pass
    entries = (load_history(history_path) + [normalized])[-MAX_HISTORY_ENTRIES:]
    payload = json.dumps(entries, ensure_ascii=False, indent=2) + "\n"
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{history_path.name}.", suffix=".tmp", dir=history_path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, history_path)
        descriptor = os.open(history_path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except Exception:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def make_history_entry(
    *, source_url: str, filename: str, destination: str, size: int | None,
    outcome: str, checksum_status: str = "not-requested", category: str = "Uncategorized",
    metadata: dict[str, Any] | None = None,
    duration_seconds: float | None = None,
    average_speed_bps: float | None = None,
) -> dict[str, Any]:
    """Create a timestamped record without retaining transfer credentials."""
    return {
        "source_url": redact_url(source_url),
        # Hash the original URL before redaction so distinct signed/query URLs
        # remain distinguishable without persisting their credentials/tokens.
        "source_fingerprint": hashlib.sha256(source_url.encode("utf-8")).hexdigest(),
        "filename": filename,
        "destination": destination,
        "size": size,
        "outcome": outcome,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "duration_seconds": duration_seconds,
        "average_speed_bps": average_speed_bps,
        "category": category,
        "checksum_status": checksum_status,
        **({"metadata": metadata} if metadata else {}),
    }


def make_interrupted_history_entry(
    queue_entry: dict[str, Any], *, default_destination: str
) -> dict[str, Any]:
    """Build an interruption record from the queue item's saved metadata."""
    url = queue_entry.get("url")
    if not isinstance(url, str):
        raise ValueError("Interrupted queue entry has no source URL")
    parsed = urlparse(url)
    filename = queue_entry.get("filename")
    if not isinstance(filename, str) or not filename:
        filename = Path(parsed.path).name or parsed.netloc or "download"
    destination = queue_entry.get("destination")
    if not isinstance(destination, str) or not destination:
        destination = default_destination
    return make_history_entry(
        source_url=url,
        filename=filename,
        destination=destination,
        size=None,
        outcome="Interrupted",
        checksum_status=(
            "incomplete" if queue_entry.get("expected_checksum") else "not-requested"
        ),
        category=(
            queue_entry.get("category")
            if isinstance(queue_entry.get("category"), str)
            else "Uncategorized"
        ),
    )


def save_history(entries: list[dict[str, Any]], path: str | Path | None = None) -> None:
    """Atomically replace history with validated entries (used by import)."""
    history_path = Path(path) if path is not None else default_history_path()
    history_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    normalized: list[dict[str, Any]] = []
    for item in entries[-MAX_HISTORY_ENTRIES:]:
        if not isinstance(item, dict) or any(not isinstance(item.get(field), str) for field in _REQUIRED_FIELDS):
            continue
        size = item.get("size")
        if size is not None and (isinstance(size, bool) or not isinstance(size, int) or size < 0):
            continue
        duration = item.get("duration_seconds")
        average_speed = item.get("average_speed_bps")
        if duration is not None and (isinstance(duration, bool) or not isinstance(duration, (int, float)) or not math.isfinite(duration) or duration < 0):
            duration = None
        if average_speed is not None and (isinstance(average_speed, bool) or not isinstance(average_speed, (int, float)) or not math.isfinite(average_speed) or average_speed < 0):
            average_speed = None
        checksum_status = item.get("checksum_status", "not-requested")
        if checksum_status not in _CHECKSUM_STATES:
            checksum_status = "not-requested"
        normalized.append({
            "source_url": redact_url(item["source_url"]),
            **({"source_fingerprint": item["source_fingerprint"]} if isinstance(item.get("source_fingerprint"), str) and re.fullmatch(r"[0-9a-f]{64}", item["source_fingerprint"]) else {}),
            "filename": item["filename"],
            "destination": item["destination"],
            "size": size,
            "outcome": item["outcome"],
            "timestamp": item["timestamp"],
            "duration_seconds": duration,
            "average_speed_bps": average_speed,
            "category": item.get("category") if isinstance(item.get("category"), str) else "Uncategorized",
            "checksum_status": checksum_status,
            **({"metadata": item["metadata"]} if isinstance(item.get("metadata"), dict) else {}),
        })
    payload = json.dumps(normalized, ensure_ascii=False, indent=2) + "\n"
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{history_path.name}.", suffix=".tmp", dir=history_path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, history_path)
        _fsync_history_directory(history_path.parent)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def clear_history(path: str | Path | None = None) -> None:
    """Remove the local history file and sync its directory entry."""
    history_path = Path(path) if path is not None else default_history_path()
    try:
        history_path.unlink()
    except FileNotFoundError:
        return
    descriptor = os.open(history_path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
