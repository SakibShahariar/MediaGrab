"""Tests for persisted download queue state."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mediagrab.queue_store import load_queue, save_queue


def test_save_and_load_queue(tmp_path: Path) -> None:
    path = tmp_path / "state" / "queue.json"
    entries = [{"url": "https://example.test/a.zip"}, {"url": "http://example.test/b.bin"}]

    save_queue(entries, path)

    assert load_queue(path) == entries
    assert not list(path.parent.glob("*.tmp"))


def test_missing_or_corrupt_state_returns_empty_queue_and_preserves_corrupt_file(tmp_path: Path) -> None:
    path = tmp_path / "queue.json"
    assert load_queue(path) == []
    path.write_text("{broken", encoding="utf-8")
    assert load_queue(path) == []
    assert not path.exists()
    assert path.with_name("queue.json.corrupt").read_text(encoding="utf-8") == "{broken"


def test_invalid_entries_are_ignored(tmp_path: Path) -> None:
    path = tmp_path / "queue.json"
    path.write_text(
        json.dumps([
            {"url": "https://example.test/good.zip"},
            {"url": "file:///etc/passwd"},
            {"url": 123},
            "not an object",
        ]),
        encoding="utf-8",
    )

    assert load_queue(path) == [{"url": "https://example.test/good.zip"}]


def test_non_list_state_is_quarantined(tmp_path: Path) -> None:
    path = tmp_path / "queue.json"
    serialized = json.dumps({"url": "https://example.test/a"})
    path.write_text(serialized, encoding="utf-8")
    assert load_queue(path) == []
    assert path.with_name("queue.json.corrupt").read_text(encoding="utf-8") == serialized


def test_optional_track_urls_survive_save_and_load(tmp_path: Path) -> None:
    path = tmp_path / "queue.json"
    entries = [{
        "url": "https://cdn.example/video.m3u8",
        "audio_url": "https://cdn.example/audio/en.m3u8",
        "subtitle_url": "https://cdn.example/subs/en.m3u8",
    }]
    save_queue(entries, path)
    assert load_queue(path) == entries


def test_legacy_entries_load_and_invalid_track_urls_are_dropped(tmp_path: Path) -> None:
    path = tmp_path / "queue.json"
    path.write_text(json.dumps([
        {"url": "https://cdn.example/video.m3u8"},
        {"url": "https://cdn.example/other.m3u8", "audio_url": "file:///etc/passwd", "subtitle_url": "https://user:pass@cdn.example/subs.m3u8"},
    ]), encoding="utf-8")
    assert load_queue(path) == [
        {"url": "https://cdn.example/video.m3u8"},
        {"url": "https://cdn.example/other.m3u8"},
    ]


def test_malformed_authority_is_ignored_during_recovery(tmp_path: Path) -> None:
    path = tmp_path / "queue.json"
    path.write_text(json.dumps([{"url": "https://[malformed/file.bin"}, {"url": "https://example.test/good.bin"}]), encoding="utf-8")
    assert load_queue(path) == [{"url": "https://example.test/good.bin"}]


def test_default_queue_path_respects_xdg_state_home(monkeypatch, tmp_path: Path) -> None:
    from mediagrab.queue_store import default_queue_path
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    assert default_queue_path() == tmp_path / "state" / "mediagrab" / "queue.json"
    monkeypatch.setenv("XDG_STATE_HOME", "")
    assert default_queue_path() == Path.home() / ".local" / "state" / "mediagrab" / "queue.json"


def test_non_utf8_state_is_quarantined(tmp_path: Path) -> None:
    path = tmp_path / "queue.json"
    invalid = b"\xff\xfe\xfa"
    path.write_bytes(invalid)
    assert load_queue(path) == []
    assert path.with_name("queue.json.corrupt").read_bytes() == invalid


def test_corrupt_queue_quarantine_uses_unique_backup_names(tmp_path: Path) -> None:
    path = tmp_path / "queue.json"
    first_backup = path.with_name("queue.json.corrupt")
    first_backup.write_text("previous backup", encoding="utf-8")
    path.write_text("{broken", encoding="utf-8")

    assert load_queue(path) == []

    assert first_backup.read_text(encoding="utf-8") == "previous backup"
    assert path.with_name("queue.json.corrupt.1").read_text(encoding="utf-8") == "{broken"


def test_save_queue_skips_invalid_entries(tmp_path: Path) -> None:
    path = tmp_path / "queue.json"
    entries = [
        {"url": "https://example.test/good.zip"},
        {"url": "file:///etc/passwd"},
        None,
        "not a mapping",
    ]
    save_queue(entries, path)
    assert load_queue(path) == [{"url": "https://example.test/good.zip"}]


def test_relative_xdg_state_home_falls_back_to_default(monkeypatch) -> None:
    from mediagrab.queue_store import default_queue_path

    monkeypatch.setenv("XDG_STATE_HOME", "relative-state")
    assert default_queue_path() == (
        Path.home() / ".local" / "state" / "mediagrab" / "queue.json"
    )


def test_save_queue_fsyncs_file_and_parent_directory(tmp_path: Path, monkeypatch) -> None:
    import os
    import stat

    from mediagrab import queue_store

    calls = []
    original_fsync = os.fsync

    def recording_fsync(descriptor: int) -> None:
        calls.append(stat.S_ISDIR(os.fstat(descriptor).st_mode))
        original_fsync(descriptor)

    monkeypatch.setattr(queue_store.os, "fsync", recording_fsync)
    path = tmp_path / "private" / "queue.json"
    save_queue([{"url": "https://example.test/file.bin"}], path)

    assert calls == [False, True]
    assert path.parent.stat().st_mode & 0o077 == 0
    assert path.stat().st_mode & 0o077 == 0


def test_failed_atomic_replace_preserves_previous_queue_and_cleans_temp(
    tmp_path: Path, monkeypatch
) -> None:
    from mediagrab import queue_store

    path = tmp_path / "queue.json"
    path.write_text('[{"url":"https://example.test/old.bin"}]', encoding="utf-8")

    def fail_replace(_source, _destination) -> None:
        raise OSError("simulated atomic replace failure")

    monkeypatch.setattr(queue_store.os, "replace", fail_replace)
    with pytest.raises(OSError, match="simulated atomic replace failure"):
        save_queue([{"url": "https://example.test/new.bin"}], path)

    assert load_queue(path) == [{"url": "https://example.test/old.bin"}]
    assert not any(
        item.name.startswith(f".{path.name}.") and item.name.endswith(".tmp")
        for item in path.parent.iterdir()
    )


def test_candidate_review_state_survives_queue_persistence(tmp_path: Path) -> None:
    path = tmp_path / "queue.json"
    entries = [
        {"url": "https://example.test/video.m3u8", "candidate": True},
        {"url": "https://example.test/file.mp4", "candidate": False},
        {"url": "https://example.test/other.mp4", "candidate": "yes"},
    ]
    save_queue(entries, path)
    assert load_queue(path) == [
        {"url": "https://example.test/video.m3u8", "candidate": True},
        {"url": "https://example.test/file.mp4"},
        {"url": "https://example.test/other.mp4"},
    ]


def test_expected_checksum_survives_queue_persistence_and_invalid_values_are_dropped(tmp_path: Path) -> None:
    path = tmp_path / "queue.json"
    valid = "sha256:" + "a" * 64
    save_queue([
        {"url": "https://example.test/verified.bin", "expected_checksum": valid},
        {"url": "https://example.test/unverified.bin", "expected_checksum": "sha512:bad"},
    ], path)
    assert load_queue(path) == [
        {"url": "https://example.test/verified.bin", "expected_checksum": valid},
        {"url": "https://example.test/unverified.bin"},
    ]


def test_replacement_intent_survives_queue_persistence(tmp_path: Path) -> None:
    path = tmp_path / "queue.json"
    entry = {
        "url": "https://example.test/file.bin",
        "replacement_target": "/downloads/original.bin",
        "replacement_signature": {
            "device": 1, "inode": 2, "size": 3, "mtime_ns": 4,
        },
    }
    save_queue([entry], path)
    assert load_queue(path) == [entry]


def test_invalid_replacement_identity_is_dropped(tmp_path: Path) -> None:
    path = tmp_path / "queue.json"
    save_queue([{
        "url": "https://example.test/file.bin",
        "replacement_target": "/downloads/original.bin",
        "replacement_signature": {
            "device": True, "inode": 2, "size": 3, "mtime_ns": 4,
        },
    }], path)
    assert load_queue(path) == [{"url": "https://example.test/file.bin"}]


def test_interrupted_history_marker_survives_queue_persistence(tmp_path: Path) -> None:
    path = tmp_path / "queue.json"
    entry = {
        "url": "https://example.test/file.bin",
        "interrupted_recorded": True,
    }
    save_queue([entry], path)
    assert load_queue(path) == [entry]


def test_output_format_survives_queue_persistence_and_invalid_values_are_dropped(tmp_path: Path) -> None:
    path = tmp_path / "queue.json"
    save_queue([
        {"url": "https://example.test/video.m3u8", "output_format": "mp4"},
        {"url": "https://example.test/legacy.m3u8"},
        {"url": "https://example.test/invalid.m3u8", "output_format": "avi"},
    ], path)

    assert load_queue(path) == [
        {"url": "https://example.test/video.m3u8", "output_format": "mp4"},
        {"url": "https://example.test/legacy.m3u8"},
        {"url": "https://example.test/invalid.m3u8"},
    ]


def test_dash_representation_index_survives_queue_and_invalid_values_are_dropped(tmp_path: Path) -> None:
    path = tmp_path / "queue.json"
    save_queue([
        {"url": "https://example.test/manifest.mpd", "dash_video_stream_index": 2},
        {"url": "https://example.test/negative.mpd", "dash_video_stream_index": -1},
        {"url": "https://example.test/bool.mpd", "dash_video_stream_index": True},
    ], path)
    assert load_queue(path) == [
        {"url": "https://example.test/manifest.mpd", "dash_video_stream_index": 2},
        {"url": "https://example.test/negative.mpd"},
        {"url": "https://example.test/bool.mpd"},
    ]


def test_extended_download_fields_survive_persistence(tmp_path: Path) -> None:
    from mediagrab.queue_store import load_queue, save_queue
    path = tmp_path / "queue.json"
    entry = {
        "url": "https://example.test/master.m3u8",
        "filename": "Episode 1",
        "category": "Streams",
        "start_at": "2026-12-01 09:30",
        "mirrors": ["https://mirror.test/master.m3u8"],
        "mirror_index": 1,
        "destination": str(tmp_path),
        "audio_only": True,
    }
    save_queue([entry], path)
    stored = load_queue(path)[0]
    for key, value in entry.items():
        assert stored[key] == value


def test_per_download_speed_limit_is_persisted(tmp_path: Path) -> None:
    from mediagrab.queue_store import save_queue, load_queue

    path = tmp_path / "queue.json"
    entry = {
        "url": "http://127.0.0.1:1/a.bin",
        "filename": "a.bin",
        "destination": "/tmp/opencode",
        "speed_limit_kbps": 250,
    }
    save_queue([entry], path)
    assert load_queue(path)[0]["speed_limit_kbps"] == 250


def test_persisted_queue_states_survive_and_invalid_state_fields_are_dropped(tmp_path: Path) -> None:
    path = tmp_path / "queue.json"
    entries = [
        {"url": f"https://example.test/{state.lower()}.bin", "state": state}
        for state in ("Scheduled", "Paused", "Failed", "Cancelled", "Interrupted")
    ]
    entries.append({"url": "https://example.test/invalid.bin", "state": "Downloading"})
    save_queue(entries, path)
    assert load_queue(path) == entries[:5] + [{"url": "https://example.test/invalid.bin"}]


def test_unhashable_optional_queue_fields_do_not_abort_recovery(tmp_path: Path) -> None:
    path = tmp_path / "queue.json"
    entries = [
        {"url": "https://example.test/good.bin", "repeat": "daily", "state": "Paused"},
        {"url": "https://example.test/bad-repeat.bin", "repeat": ["daily"]},
        {"url": "https://example.test/bad-state.bin", "state": {"status": "Failed"}},
        {"url": "https://example.test/bad-both.bin", "repeat": {}, "state": []},
    ]
    path.write_text(json.dumps(entries), encoding="utf-8")

    assert load_queue(path) == [
        {"url": "https://example.test/good.bin", "repeat": "daily", "state": "Paused"},
        {"url": "https://example.test/bad-repeat.bin"},
        {"url": "https://example.test/bad-state.bin"},
        {"url": "https://example.test/bad-both.bin"},
    ]


def test_invalid_persisted_schedule_timestamps_are_dropped(tmp_path: Path) -> None:
    path = tmp_path / "queue.json"
    entries = [
        {"url": "https://example.test/good.bin", "start_at": "2026-12-20 09:30"},
        {"url": "https://example.test/bad.bin", "start_at": "not-a-date", "state": "Scheduled"},
        {"url": "https://example.test/empty.bin", "start_at": ""},
    ]
    path.write_text(json.dumps(entries), encoding="utf-8")

    assert load_queue(path) == [
        {"url": "https://example.test/good.bin", "start_at": "2026-12-20 09:30"},
        {"url": "https://example.test/bad.bin", "state": "Scheduled"},
        {"url": "https://example.test/empty.bin"},
    ]

def test_persisted_queue_states_round_trip_and_unknown_states_are_dropped(tmp_path: Path) -> None:
    path = tmp_path / "queue.json"
    supported = ("Scheduled", "Paused", "Failed", "Cancelled", "Interrupted")
    entries = [
        {"url": f"https://example.test/{state.lower()}.bin", "state": state}
        for state in supported
    ]
    entries.append({"url": "https://example.test/unknown.bin", "state": "Running"})

    save_queue(entries, path)
    restored = load_queue(path)
    by_url = {entry["url"]: entry for entry in restored}

    for state in supported:
        url = f"https://example.test/{state.lower()}.bin"
        assert by_url[url]["state"] == state
    assert "state" not in by_url["https://example.test/unknown.bin"]




def test_task_id_survives_queue_persistence_and_invalid_ids_are_dropped(
    tmp_path: Path,
) -> None:
    path = tmp_path / "queue.json"
    entries = [
        {"url": "https://example.test/active.bin", "task_id": "a1b2c3d4-5678-90ab-cdef-1234567890ab"},
        {"url": "https://example.test/legacy.bin"},
        {"url": "https://example.test/invalid.bin", "task_id": "../outside"},
        {"url": "https://example.test/unicode.bin", "task_id": "tâsk-id"},
    ]

    save_queue(entries, path)

    assert load_queue(path) == [
        {"url": "https://example.test/active.bin", "task_id": "a1b2c3d4-5678-90ab-cdef-1234567890ab"},
        {"url": "https://example.test/legacy.bin"},
        {"url": "https://example.test/invalid.bin"},
        {"url": "https://example.test/unicode.bin"},
    ]
