"""Tests for durable local download history."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from mediagrab.history_store import (
    MAX_HISTORY_ENTRIES,
    append_history,
    clear_history,
    default_history_path,
    load_history,
    make_history_entry,
)


def _entry(index: int = 1):
    return make_history_entry(
        source_url=f"https://example.test/file-{index}.bin",
        filename=f"file-{index}.bin",
        destination=f"/home/user/Downloads/file-{index}.bin",
        size=123,
        outcome="Completed",
    )


def test_history_survives_restart_and_records_timestamp(tmp_path: Path) -> None:
    path = tmp_path / "state" / "history.json"
    entry = _entry()

    append_history(entry, path)
    restored = load_history(path)

    assert len(restored) == 1
    assert restored[0]["source_url"] == entry["source_url"]
    assert restored[0]["size"] == 123
    assert restored[0]["outcome"] == "Completed"
    assert restored[0]["checksum_status"] == "not-requested"
    assert restored[0]["category"] == "Uncategorized"
    assert restored[0]["timestamp"]
    assert path.read_text(encoding="utf-8").endswith("\n")
    assert path.stat().st_mode & 0o077 == 0
    assert path.parent.stat().st_mode & 0o077 == 0
    assert not list(path.parent.glob("*.tmp"))


def test_history_is_bounded_to_newest_entries(tmp_path: Path) -> None:
    path = tmp_path / "history.json"
    for index in range(MAX_HISTORY_ENTRIES + 2):
        append_history(_entry(index), path)
    restored = load_history(path)
    assert len(restored) == MAX_HISTORY_ENTRIES
    assert restored[0]["filename"] == "file-2.bin"
    assert restored[-1]["filename"] == f"file-{MAX_HISTORY_ENTRIES + 1}.bin"


def test_missing_corrupt_and_non_list_history_load_as_empty(tmp_path: Path) -> None:
    path = tmp_path / "history.json"
    assert load_history(path) == []
    path.write_text("{broken", encoding="utf-8")
    assert load_history(path) == []
    assert not path.exists()
    assert (tmp_path / "history.json.corrupt").read_text(encoding="utf-8") == "{broken"
    path.write_text(json.dumps({"not": "a list"}), encoding="utf-8")
    assert load_history(path) == []
    assert not path.exists()
    assert (tmp_path / "history.json.corrupt.1").is_file()


def test_invalid_records_are_ignored_and_invalid_appends_rejected(tmp_path: Path) -> None:
    path = tmp_path / "history.json"
    path.write_text(json.dumps([_entry(), {"source_url": "missing fields"}, "bad"]), encoding="utf-8")
    assert len(load_history(path)) == 1
    with pytest.raises(ValueError, match="required text fields"):
        append_history({"source_url": "https://example.test"}, path)
    with pytest.raises(ValueError, match="non-negative integer"):
        append_history({**_entry(), "size": -1}, path)


def test_default_history_path_respects_xdg_state_home(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    assert default_history_path() == tmp_path / "state" / "mediagrab" / "history.json"
    monkeypatch.setenv("XDG_STATE_HOME", "relative")
    assert default_history_path() == Path.home() / ".local" / "state" / "mediagrab" / "history.json"


def test_history_persists_checksum_verification_status(tmp_path: Path) -> None:
    path = tmp_path / "history.json"
    append_history({**_entry(), "checksum_status": "passed"}, path)
    append_history({**_entry(2), "checksum_status": "failed"}, path)
    assert [item["checksum_status"] for item in load_history(path)] == ["passed", "failed"]
    with pytest.raises(ValueError, match="checksum_status"):
        append_history({**_entry(), "checksum_status": "unknown"}, path)


def test_history_redacts_signed_url_and_can_be_cleared(tmp_path: Path) -> None:
    path = tmp_path / "history.json"
    entry = make_history_entry(
        source_url="https://example.test/video.mp4?token=private#secret",
        filename="video.mp4", destination=str(tmp_path / "video.mp4"),
        size=10, outcome="Completed",
    )
    append_history(entry, path)
    stored = load_history(path)[0]["source_url"]
    assert "private" not in stored
    assert "secret" not in stored
    assert stored.endswith("?…#…")
    clear_history(path)
    assert load_history(path) == []
    assert not path.exists()


def test_history_persists_category_and_migrates_legacy_records(tmp_path: Path) -> None:
    path = tmp_path / "history.json"
    append_history({**_entry(), "category": "HLS/DASH stream"}, path)
    assert load_history(path)[0]["category"] == "HLS/DASH stream"
    path.write_text(json.dumps([{**_entry(), "category": 42}]), encoding="utf-8")
    assert load_history(path)[0]["category"] == "Uncategorized"


def test_history_preserves_media_metadata(tmp_path: Path) -> None:
    from mediagrab.history_store import append_history, load_history, make_history_entry
    path = tmp_path / "history.json"
    entry = make_history_entry(
        source_url="https://example.test/video.mp4", filename="video.mp4",
        destination=str(tmp_path), size=100, outcome="Completed",
        metadata={"width": 1280, "height": 720, "duration_seconds": 42.0},
    )
    append_history(entry, path)
    stored = load_history(path)[0]
    assert stored["metadata"]["width"] == 1280
    assert stored["metadata"]["duration_seconds"] == 42.0



def test_history_persists_transfer_duration_and_average_speed(tmp_path: Path) -> None:
    path = tmp_path / "history.json"
    append_history({
        **_entry(),
        "duration_seconds": 125.75,
        "average_speed_bps": 987654.3,
    }, path)
    restored = load_history(path)
    assert restored[0]["duration_seconds"] == 125.75
    assert restored[0]["average_speed_bps"] == 987654.3


def test_legacy_history_records_have_unavailable_timing(tmp_path: Path) -> None:
    path = tmp_path / "history.json"
    path.write_text(json.dumps([_entry()]), encoding="utf-8")
    restored = load_history(path)
    assert restored[0]["duration_seconds"] is None
    assert restored[0]["average_speed_bps"] is None


@pytest.mark.parametrize("field,value", [
    ("duration_seconds", -1),
    ("duration_seconds", float("nan")),
    ("average_speed_bps", -1),
    ("average_speed_bps", float("inf")),
    ("duration_seconds", True),
])
def test_history_rejects_invalid_timing_values(tmp_path: Path, field: str, value: object) -> None:
    with pytest.raises(ValueError, match=field):
        append_history({**_entry(), field: value}, tmp_path / "history.json")


def test_interrupted_history_uses_saved_destination_and_custom_filename() -> None:
    from mediagrab.history_store import make_interrupted_history_entry

    entry = make_interrupted_history_entry({
        "url": "https://example.test/path/original-name.bin?token=secret",
        "filename": "Chosen name.bin",
        "destination": "/mnt/archive/custom-folder",
        "expected_checksum": "sha256:" + "a" * 64,
        "category": "Files",
    }, default_destination="/home/user/Downloads")

    assert entry["filename"] == "Chosen name.bin"
    assert entry["destination"] == "/mnt/archive/custom-folder"
    assert entry["outcome"] == "Interrupted"
    assert entry["checksum_status"] == "incomplete"
    assert entry["category"] == "Files"
    assert "secret" not in entry["source_url"]


def test_interrupted_history_falls_back_for_legacy_queue_entries() -> None:
    from mediagrab.history_store import make_interrupted_history_entry

    entry = make_interrupted_history_entry({
        "url": "https://example.test/path/legacy.bin",
    }, default_destination="/home/user/Downloads")

    assert entry["filename"] == "legacy.bin"
    assert entry["destination"] == "/home/user/Downloads"
    assert entry["checksum_status"] == "not-requested"


def test_history_persists_url_fingerprint_without_storing_query_credentials(tmp_path: Path) -> None:
    import hashlib

    from mediagrab.history_store import append_history, load_history, make_history_entry

    source_url = "https://example.test/file.bin?token=secret"
    entry = make_history_entry(
        source_url=source_url,
        filename="file.bin",
        destination=str(tmp_path),
        size=12,
        outcome="Completed",
    )

    assert "secret" not in entry["source_url"]
    assert entry["source_fingerprint"] == hashlib.sha256(source_url.encode()).hexdigest()

    path = tmp_path / "history.json"
    append_history(entry, path)
    restored = load_history(path)
    assert restored[0]["source_fingerprint"] == entry["source_fingerprint"]
    assert "secret" not in path.read_text(encoding="utf-8")

    # History edits (for example, removing another row from history) must not
    # discard the fingerprint and silently weaken duplicate detection.
    from mediagrab.history_store import save_history

    rewritten = tmp_path / "rewritten-history.json"
    save_history(restored, rewritten)
    assert load_history(rewritten)[0]["source_fingerprint"] == entry["source_fingerprint"]
