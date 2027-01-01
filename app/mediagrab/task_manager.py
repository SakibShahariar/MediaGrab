"""GTK-independent task lifecycle API shared by the UI and transfer service.

The service owns active-transfer lifecycle transitions. GTK uses this API for
queue projection and compatibility with older persisted queue records.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from mediagrab.task_store import TaskStore


_ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "Queued": {"Running", "Scheduled", "Paused", "Failed", "Cancelled", "Interrupted"},
    "Scheduled": {"Queued", "Running", "Failed", "Cancelled", "Interrupted"},
    "Running": {"Paused", "Completed", "Failed", "Cancelled", "Interrupted"},
    "Paused": {"Queued", "Running", "Failed", "Cancelled", "Interrupted"},
    "Interrupted": {"Queued", "Running", "Paused", "Failed", "Cancelled", "Completed"},
    "Failed": {"Queued", "Cancelled"},
    "Cancelled": {"Queued"},
    "Completed": set(),
}


class TaskManager:
    """Own task lifecycle operations independently of GTK widgets."""

    def __init__(
        self, store: TaskStore | None = None, *, path: str | Path | None = None
    ) -> None:
        if store is not None and path is not None:
            raise ValueError("provide either a TaskStore or a database path, not both")
        self.store = store if store is not None else TaskStore(path)

    def submit(
        self, source_url: str, *, task_id: str | None = None,
        payload: dict[str, Any] | None = None,
        output_path: str | None = None, engine: str | None = None,
    ) -> str:
        """Create a new queued task and its initial event."""
        return self.store.create_task(
            source_url, task_id=task_id, payload=payload,
            output_path=output_path, engine=engine,
        )

    def transition(self, task_id: str, state: str, **changes: Any) -> None:
        """Apply one legal lifecycle transition and append its event."""
        if not isinstance(state, str) or state not in _ALLOWED_TRANSITIONS:
            raise ValueError(f"unsupported task state: {state}")
        allowed_from = {
            previous for previous, targets in _ALLOWED_TRANSITIONS.items()
            if state in targets
        }
        if not allowed_from:
            raise ValueError(f"task state {state} cannot be entered through transition()")
        self.store.transition_task(
            task_id, state, allowed_from=allowed_from, **changes
        )

    def checkpoint(
        self, task_id: str, *, bytes_received: int,
        expected_bytes: int | None = None,
        temporary_path: str | None = None,
        child_process_pid: int | None = None,
        child_process_started: str | None = None,
        final_path: str | None = None,
    ) -> None:
        """Persist progress and recovery paths without noisy lifecycle events."""
        self.store.checkpoint_task(
            task_id, bytes_received=bytes_received,
            expected_bytes=expected_bytes, temporary_path=temporary_path,
            child_process_pid=child_process_pid,
            child_process_started=child_process_started,
            final_path=final_path,
        )

    def sync_queue_snapshot(self, entries: list[dict[str, Any]]) -> list[str]:
        """Mirror the legacy GTK queue while it remains the restore authority."""
        return self.store.sync_queue_snapshot(entries)

    def get(self, task_id: str) -> dict[str, Any] | None:
        return self.store.get_task(task_id)

    def list(self, states: set[str] | None = None) -> list[dict[str, Any]]:
        return self.store.list_tasks(states)

    def events(self, task_id: str) -> list[dict[str, Any]]:
        return self.store.events(task_id)
