"""Tests for the GTK-independent task lifecycle API."""
from __future__ import annotations

from pathlib import Path

import pytest

from mediagrab.task_manager import TaskManager


def test_submit_transition_checkpoint_and_complete(tmp_path: Path) -> None:
    manager = TaskManager(path=tmp_path / "tasks.sqlite3")
    task_id = manager.submit(
        "https://downloads.example.test/file.bin",
        output_path="/downloads/file.bin",
        engine="http",
    )
    assert manager.get(task_id)["state"] == "Queued"

    manager.transition(task_id, "Running", process_pid=123)
    manager.checkpoint(
        task_id, bytes_received=4096, expected_bytes=8192,
        temporary_path="/downloads/.file.bin.part",
    )
    task = manager.get(task_id)
    assert task["state"] == "Running"
    assert task["bytes_received"] == 4096
    assert task["expected_bytes"] == 8192
    assert task["temporary_path"] == "/downloads/.file.bin.part"

    manager.transition(task_id, "Completed", output_path="/downloads/file.bin")
    assert manager.get(task_id)["state"] == "Completed"
    events = manager.events(task_id)
    assert [event["event"] for event in events] == [
        "created", "state_transition", "state_transition"
    ]
    assert events[1]["details"]["from"] == "Queued"
    assert events[2]["details"]["to"] == "Completed"


def test_invalid_and_terminal_transitions_are_rejected(tmp_path: Path) -> None:
    manager = TaskManager(path=tmp_path / "tasks.sqlite3")
    task_id = manager.submit("https://downloads.example.test/file.bin")
    manager.transition(task_id, "Running")
    manager.transition(task_id, "Failed", error="network error")
    manager.transition(task_id, "Queued")
    with pytest.raises(ValueError, match="cannot transition"):
        manager.transition(task_id, "Completed")
    manager.transition(task_id, "Running")
    manager.transition(task_id, "Completed")
    with pytest.raises(ValueError, match="cannot transition"):
        manager.transition(task_id, "Running")


def test_checkpoint_requires_live_or_paused_task_and_is_quiet(tmp_path: Path) -> None:
    manager = TaskManager(path=tmp_path / "tasks.sqlite3")
    task_id = manager.submit("https://downloads.example.test/file.bin")
    with pytest.raises(ValueError, match="cannot checkpoint"):
        manager.checkpoint(task_id, bytes_received=1)
    manager.transition(task_id, "Running")
    before = len(manager.events(task_id))
    manager.checkpoint(
        task_id, bytes_received=10, expected_bytes=100,
        temporary_path="/downloads/.file.bin.part",
    )
    manager.checkpoint(task_id, bytes_received=20, expected_bytes=100)
    assert manager.get(task_id)["temporary_path"] == "/downloads/.file.bin.part"
    assert manager.get(task_id)["expected_bytes"] == 100
    assert len(manager.events(task_id)) == before


def test_unknown_task_and_invalid_checkpoint_are_rejected(tmp_path: Path) -> None:
    manager = TaskManager(path=tmp_path / "tasks.sqlite3")
    with pytest.raises(KeyError):
        manager.transition("missing", "Running")
    task_id = manager.submit("https://downloads.example.test/file.bin")
    manager.transition(task_id, "Running")
    with pytest.raises(ValueError, match="bytes_received"):
        manager.checkpoint(task_id, bytes_received=-1)
