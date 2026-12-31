"""Tests for the threaded transfer-service bridge."""
from __future__ import annotations

import threading
import time
from typing import Any

from mediagrab.transfer_bridge import TransferBridge


class _FakeClient:
    def __init__(self) -> None:
        self.submissions: list[tuple[Any, ...]] = []
        self.shutdown_called = False

    def list(self) -> list[dict[str, Any]]:
        return [{"task_id": "existing", "state": "Running", "progress": {}}]

    def submit(self, *args: Any) -> dict[str, Any]:
        self.submissions.append(args)
        return {"ok": True, "task_id": args[0]}

    def pause(self, task_id: str) -> dict[str, Any]:
        return {"ok": True, "task_id": task_id}

    def cancel(self, task_id: str) -> dict[str, Any]:
        return {"ok": True, "task_id": task_id}

    def shutdown(self) -> None:
        self.shutdown_called = True


def test_bridge_dispatches_snapshots_and_serializes_commands() -> None:
    fake = _FakeClient()
    snapshots: list[list[dict[str, Any]]] = []
    connections: list[tuple[bool, str | None]] = []
    submitted: list[dict[str, Any]] = []
    snapshot_event = threading.Event()
    submit_event = threading.Event()

    def dispatch(callback, *args):
        return callback(*args)

    def on_snapshot(records):
        snapshots.append(records)
        snapshot_event.set()

    def on_connection(connected, error):
        connections.append((connected, error))

    def on_submit(result):
        submitted.append(result)
        submit_event.set()

    bridge = TransferBridge(
        dispatch, on_snapshot, on_connection,
        interval=0.05, client_factory=lambda: fake,
    )
    bridge.start()
    try:
        assert snapshot_event.wait(2)
        bridge.submit("new-task", "https://example.test/file", "/tmp", callback=on_submit)
        assert submit_event.wait(2)
        assert submitted == [{"ok": True, "task_id": "new-task"}]
        assert fake.submissions[0][0] == "new-task"
        assert connections and connections[0] == (True, None)
        assert any(row[0]["task_id"] == "existing" for row in snapshots)
    finally:
        bridge.stop(wait=True)
    assert bridge._thread is not None and not bridge._thread.is_alive()


def test_stopping_bridge_does_not_send_service_shutdown() -> None:
    fake = _FakeClient()
    bridge = TransferBridge(
        lambda callback, *args: callback(*args),
        lambda _records: None,
        interval=0.05,
        client_factory=lambda: fake,
    )
    bridge.start()
    deadline = time.monotonic() + 2
    while bridge._client is None and time.monotonic() < deadline:
        time.sleep(0.01)
    bridge.stop(wait=True)
    assert bridge._thread is not None and not bridge._thread.is_alive()
    assert fake.shutdown_called is False


def test_bridge_marks_ambiguous_ipc_failure_as_transport_error() -> None:
    class BrokenClient(_FakeClient):
        def submit(self, *_args: Any) -> dict[str, Any]:
            raise TimeoutError("reply timed out")

    result: list[dict[str, Any]] = []
    completed = threading.Event()
    bridge = TransferBridge(
        lambda callback, *args: callback(*args),
        lambda _records: None,
        interval=0.05,
        client_factory=BrokenClient,
    )
    bridge.start()
    try:
        bridge.submit(
            "ambiguous-task", "https://example.test/file", "/tmp",
            callback=lambda response: (result.append(response), completed.set()),
        )
        assert completed.wait(2)
        assert result[0]["transport_error"] is True
    finally:
        bridge.stop(wait=True)
