"""Tests for the SQLite-backed durable task ledger."""
from __future__ import annotations

import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from mediagrab.task_store import TaskStore


def test_task_and_event_are_created_transactionally(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "state" / "tasks.sqlite3")
    task_id = store.create_task(
        "https://cdn.example/video.mp4",
        payload={"filename": "video.mp4", "connections": 4},
        output_path="/downloads/video.mp4",
        engine="http",
    )
    task = store.get_task(task_id)
    assert task is not None
    assert task["state"] == "Queued"
    assert task["payload"] == {"filename": "video.mp4", "connections": 4}
    assert task["output_path"] == "/downloads/video.mp4"
    assert len(store.events(task_id)) == 1
    assert store.events(task_id)[0]["event"] == "created"


def test_updates_are_durable_and_recorded(tmp_path: Path) -> None:
    path = tmp_path / "tasks.sqlite3"
    task_id = TaskStore(path).create_task("https://example.test/file.bin")
    store = TaskStore(path)
    store.update_task(
        task_id, state="Running", bytes_received=4096,
        expected_bytes=8192, process_pid=1234, engine="http",
    )
    reopened = TaskStore(path)
    task = reopened.get_task(task_id)
    assert task is not None
    assert task["state"] == "Running"
    assert task["bytes_received"] == 4096
    assert task["expected_bytes"] == 8192
    assert task["process_pid"] == 1234
    assert store.events(task_id)[-1]["details"]["bytes_received"] == 4096


def test_state_filter_and_event_order(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.sqlite3")
    first = store.create_task("https://example.test/a")
    second = store.create_task("https://example.test/b")
    store.update_task(first, state="Paused")
    store.update_task(second, state="Completed")
    assert [row["task_id"] for row in store.list_tasks({"Paused"})] == [first]
    assert {row["task_id"] for row in store.list_tasks()} == {first, second}
    assert [event["event"] for event in store.events(first)] == ["created", "updated"]


@pytest.mark.parametrize("url", ["file:///etc/passwd", "https://user:pass@example.test/a", "", None])
def test_invalid_sources_are_rejected(tmp_path: Path, url) -> None:
    store = TaskStore(tmp_path / "tasks.sqlite3")
    with pytest.raises(ValueError):
        store.create_task(url)


def test_invalid_states_and_mutable_fields_are_rejected(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.sqlite3")
    task_id = store.create_task("https://example.test/file")
    with pytest.raises(ValueError, match="state"):
        store.update_task(task_id, state="Downloading")
    with pytest.raises(ValueError, match="state"):
        store.update_task(task_id, state=[])
    with pytest.raises(ValueError, match="state"):
        store.create_task("https://example.test/other", state=[])
    with pytest.raises(ValueError, match="unsupported task fields"):
        store.update_task(task_id, arbitrary="value")
    with pytest.raises(ValueError, match="bytes_received"):
        store.update_task(task_id, bytes_received=-1)


def test_missing_task_update_raises_key_error(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.sqlite3")
    with pytest.raises(KeyError):
        store.update_task("missing", state="Paused")


def test_sqlite_constraints_and_private_permissions(tmp_path: Path) -> None:
    path = tmp_path / "private" / "tasks.sqlite3"
    TaskStore(path).create_task("https://example.test/file")
    assert path.stat().st_mode & 0o077 == 0
    assert path.parent.stat().st_mode & 0o077 == 0
    with sqlite3.connect(path) as db:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO tasks(task_id, source_url, source_fingerprint, state) VALUES (?, ?, ?, ?)",
                ("bad", "https://example.test/x", "x", "invalid"),
            )


def test_database_path_respects_xdg_state_home(monkeypatch, tmp_path: Path) -> None:
    from mediagrab.task_store import default_database_path
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    assert default_database_path() == tmp_path / "state" / "mediagrab" / "tasks.sqlite3"


def test_legacy_queue_import_is_idempotent_and_preserves_source(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.sqlite3")
    legacy = [
        {"url": "https://example.test/a.bin", "filename": "a.bin", "state": "Paused"},
        {"url": "https://example.test/b.m3u8", "filename": "b.m3u8", "destination": "/downloads"},
        {"url": "file:///etc/passwd"},
    ]
    first = store.import_legacy_queue(legacy)
    second = store.import_legacy_queue(legacy)
    assert first == second
    assert len(first) == 2
    assert store.get_task(first[0])["state"] == "Paused"
    assert store.get_task(first[0])["payload"]["filename"] == "a.bin"
    assert store.get_task(first[1])["state"] == "Interrupted"
    assert store.get_task(first[1])["output_path"] == "/downloads"
    assert [event["event"] for event in store.events(first[0])] == ["legacy_imported"]


def test_queue_snapshot_sync_is_idempotent_and_tracks_live_state(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.sqlite3")
    entry = {
        "url": "https://cdn.example.test/video.mp4?token=private",
        "filename": "video.mp4",
        "ledger_filename": "final-video.mp4",
        "ledger_destination": "/published",
        "ledger_state": "Running",
        "bytes_received": 4096,
        "expected_bytes": 16384,
    }
    first = store.sync_queue_snapshot([entry])
    second = store.sync_queue_snapshot([entry])
    assert first == second
    assert len(store.list_tasks()) == 1
    task = store.get_task(first[0])
    assert task["state"] == "Running"
    assert task["bytes_received"] == 4096
    assert task["expected_bytes"] == 16384
    assert task["output_path"] == "/published/final-video.mp4"
    assert store.events(first[0])[0]["event"] == "queue_snapshot_created"

    updated = dict(entry, ledger_state="Paused", bytes_received=8192)
    assert store.sync_queue_snapshot([updated]) == first
    task = store.get_task(first[0])
    assert task["state"] == "Paused"
    assert task["bytes_received"] == 8192
    assert [event["event"] for event in store.events(first[0])] == [
        "queue_snapshot_created", "queue_snapshot_updated"
    ]
    checkpoint = dict(updated, bytes_received=12288)
    store.sync_queue_snapshot([checkpoint])
    assert store.get_task(first[0])["bytes_received"] == 12288
    assert len(store.events(first[0])) == 2


def test_queue_snapshot_ignores_detected_candidates_and_invalid_urls(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.sqlite3")
    entries = [
        {"url": "https://example.test/media.mp4", "candidate": True},
        {"url": "file:///etc/passwd"},
        {"url": "https://example.test/valid.bin", "ledger_state": "NotAState"},
    ]
    ids = store.sync_queue_snapshot(entries)
    assert len(ids) == 1
    assert store.get_task(ids[0])["state"] == "Interrupted"


def test_completed_queue_item_is_retained_as_history(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.sqlite3")
    entry = {
        "url": "https://example.test/finished.bin",
        "filename": "finished.bin",
        "ledger_destination": "/downloads",
        "ledger_state": "Completed",
        "bytes_received": 1200,
        "expected_bytes": 1200,
    }
    task_id = store.sync_queue_snapshot([entry])[0]
    assert store.get_task(task_id)["state"] == "Completed"
    # Removing it from the active queue must not erase the durable record.
    assert store.sync_queue_snapshot([]) == []
    assert store.get_task(task_id)["state"] == "Completed"


def test_distinct_download_attempts_keep_separate_history(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.sqlite3")
    base = {
        "url": "https://example.test/same.bin",
        "filename": "same.bin",
        "ledger_destination": "/downloads",
        "ledger_state": "Completed",
        "task_id": "attempt-one",
    }
    first = store.sync_queue_snapshot([base])[0]
    second_entry = dict(base, task_id="attempt-two", ledger_state="Queued", bytes_received=0)
    second = store.sync_queue_snapshot([second_entry])[0]
    assert first != second
    assert store.get_task(first)["state"] == "Completed"
    assert store.get_task(second)["state"] == "Queued"
    assert len(store.list_tasks()) == 2


def test_snapshot_sanitizes_invalid_byte_checkpoints(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.sqlite3")
    task_id = store.sync_queue_snapshot([{
        "url": "https://example.test/checkpoint.bin",
        "task_id": "checkpoint",
        "ledger_state": "Running",
        "bytes_received": -10,
        "expected_bytes": True,
    }])[0]
    task = store.get_task(task_id)
    assert task["bytes_received"] == 0
    assert task["expected_bytes"] is None


def test_updated_timestamp_is_store_managed(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.sqlite3")
    task_id = store.create_task("https://example.test/file")
    with pytest.raises(ValueError, match="unsupported task fields"):
        store.update_task(task_id, updated_at="not-a-timestamp")


def test_concurrent_task_creation_uses_serializable_sqlite_transactions(tmp_path: Path) -> None:
    path = tmp_path / "tasks.sqlite3"
    stores = [TaskStore(path) for _ in range(8)]

    def create(index: int) -> str:
        return stores[index % len(stores)].create_task(
            f"https://downloads.example.test/item-{index}.bin",
            payload={"index": index},
        )

    with ThreadPoolExecutor(max_workers=8) as executor:
        task_ids = list(executor.map(create, range(32)))
    assert len(set(task_ids)) == 32
    assert len(TaskStore(path).list_tasks()) == 32
    assert all(len(TaskStore(path).events(task_id)) == 1 for task_id in task_ids)


def test_queue_snapshot_cannot_regress_a_live_service_task(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.sqlite3")
    task_id = store.create_task("https://example.test/live.bin")
    store.update_task(
        task_id, state="Running", process_pid=os.getpid(),
        process_started="live-process-identity",
    )

    store.sync_queue_snapshot([{
        "task_id": task_id,
        "url": "https://example.test/live.bin",
        "filename": "live.bin",
        "ledger_destination": str(tmp_path),
        "ledger_state": "Interrupted",
        "bytes_received": 128,
    }])

    task = store.get_task(task_id)
    assert task is not None
    assert task["state"] == "Running"
    assert task["process_pid"] == os.getpid()
    assert task["process_started"] == "live-process-identity"
    assert not any(
        event["event"] == "queue_snapshot_updated"
        and event["details"].get("state") == "Interrupted"
        for event in store.events(task_id)
    )


def test_queue_snapshot_cannot_erase_terminal_service_result(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.sqlite3")
    task_id = store.create_task("https://example.test/finished.bin")
    output = str(tmp_path / "finished.bin")
    store.update_task(task_id, state="Completed", output_path=output)

    store.sync_queue_snapshot([{
        "task_id": task_id,
        "url": "https://example.test/finished.bin",
        "filename": "stale-name.bin",
        "ledger_destination": str(tmp_path / "stale-destination"),
        "ledger_state": "Interrupted",
    }])

    task = store.get_task(task_id)
    assert task is not None
    assert task["state"] == "Completed"
    assert task["output_path"] == output


def test_ffmpeg_child_identity_is_checkpointed_and_survives_reopen(tmp_path: Path) -> None:
    path = tmp_path / "tasks.sqlite3"
    store = TaskStore(path)
    task_id = store.create_task("https://example.test/live.m3u8")
    store.update_task(task_id, state="Running", process_pid=os.getpid(), process_started="service")
    store.checkpoint_task(
        task_id, bytes_received=4096, temporary_path=str(tmp_path / ".live.part.mkv"),
        child_process_pid=43210, child_process_started="ffmpeg-start-ticks",
        final_path=str(tmp_path / "live.mkv"),
    )

    task = TaskStore(path).get_task(task_id)
    assert task is not None
    assert task["child_process_pid"] == 43210
    assert task["child_process_started"] == "ffmpeg-start-ticks"
    assert task["temporary_path"] == str(tmp_path / ".live.part.mkv")
    assert task["final_path"] == str(tmp_path / "live.mkv")


def test_schema_upgrade_adds_recovery_identity_and_final_path_columns(tmp_path: Path) -> None:
    path = tmp_path / "tasks.sqlite3"
    store = TaskStore(path)
    task_id = store.create_task("https://example.test/legacy.m3u8")
    with sqlite3.connect(path) as db:
        db.execute("ALTER TABLE tasks DROP COLUMN child_process_pid")
        db.execute("ALTER TABLE tasks DROP COLUMN child_process_started")
        db.execute("ALTER TABLE tasks DROP COLUMN final_path")
        db.execute("PRAGMA user_version = 2")

    upgraded = TaskStore(path)
    task = upgraded.get_task(task_id)
    assert task is not None
    assert task["child_process_pid"] is None
    assert task["child_process_started"] is None
    assert task["final_path"] is None
