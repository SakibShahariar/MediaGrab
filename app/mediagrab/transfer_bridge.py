"""Threaded GTK-independent bridge to the persistent MediaGrab transfer service.

The bridge keeps Unix-socket IPC off the GTK main thread. Its owner supplies
a dispatcher (normally GLib.idle_add) so all UI callbacks execute safely.
"""
from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable
from typing import Any

from mediagrab.transfer_client import TransferClient
from mediagrab.diagnostics import get_logger


_LOG = get_logger("transfer_bridge")


Dispatch = Callable[..., Any]
SnapshotCallback = Callable[[list[dict[str, Any]]], Any]
ConnectionCallback = Callable[[bool, str | None], Any]


class TransferBridge:
    """Serialize service IPC on one worker and publish periodic snapshots."""

    def __init__(
        self,
        dispatch: Dispatch,
        on_snapshot: SnapshotCallback,
        on_connection: ConnectionCallback | None = None,
        *,
        interval: float = 0.5,
        client_factory: Callable[[], TransferClient] = TransferClient,
    ) -> None:
        if interval <= 0:
            raise ValueError("poll interval must be positive")
        self._dispatch = dispatch
        self._on_snapshot = on_snapshot
        self._on_connection = on_connection
        self._interval = interval
        self._client_factory = client_factory
        self._commands: queue.Queue[tuple[str, tuple[Any, ...], Callable[[dict[str, Any]], Any] | None]] = queue.Queue()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._client: TransferClient | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="mediagrab-service-bridge", daemon=True,
        )
        self._thread.start()

    def submit(
        self, task_id: str, url: str, destination: str,
        options: dict[str, Any] | None = None,
        callback: Callable[[dict[str, Any]], Any] | None = None,
    ) -> None:
        self._enqueue("submit", (task_id, url, destination, options or {}), callback)

    def pause(
        self, task_id: str,
        callback: Callable[[dict[str, Any]], Any] | None = None,
    ) -> None:
        self._enqueue("pause", (task_id,), callback)

    def cancel(
        self, task_id: str,
        callback: Callable[[dict[str, Any]], Any] | None = None,
    ) -> None:
        self._enqueue("cancel", (task_id,), callback)

    def _enqueue(
        self, command: str, args: tuple[Any, ...],
        callback: Callable[[dict[str, Any]], Any] | None,
    ) -> None:
        if self._stop.is_set():
            raise RuntimeError("transfer bridge is stopped")
        self._commands.put((command, args, callback))
        self._wake.set()

    def stop(self, *, wait: bool = False, timeout: float = 2.0) -> None:
        """Stop this UI-side bridge without stopping or cancelling transfers."""
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if wait and thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)

    def _publish_connection(self, connected: bool, error: str | None = None) -> None:
        if self._on_connection is not None:
            self._dispatch(self._on_connection, connected, error)

    def _run(self) -> None:
        next_poll = 0.0
        while not self._stop.is_set():
            if self._client is None:
                try:
                    self._client = self._client_factory()
                except Exception as exc:
                    _LOG.warning("Transfer service connection failed: %s: %s", type(exc).__name__, exc)
                    self._publish_connection(False, f"{type(exc).__name__}: {exc}")
                    self._stop.wait(min(self._interval, 1.0))
                    continue
                self._publish_connection(True, None)
                next_poll = 0.0

            try:
                command, args, callback = self._commands.get_nowait()
            except queue.Empty:
                command = ""
                args = ()
                callback = None

            if command:
                try:
                    method = getattr(self._client, command)
                    result = method(*args)
                    if callback is not None:
                        self._dispatch(callback, result)
                except Exception as exc:
                    _LOG.exception("Transfer service command failed", extra={"event": "transfer_service_command_failed", "fields": {"command": command}})
                    self._client = None
                    result = {
                        "ok": False,
                        "transport_error": True,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                    if callback is not None:
                        self._dispatch(callback, result)
                    self._publish_connection(False, result["error"])
                    continue

            now = time.monotonic()
            if now >= next_poll:
                try:
                    snapshot = self._client.list()
                    self._dispatch(self._on_snapshot, snapshot)
                    next_poll = now + self._interval
                except Exception as exc:
                    _LOG.exception("Transfer service polling failed", extra={"event": "transfer_service_poll_failed", "fields": {}})
                    self._client = None
                    self._publish_connection(False, f"{type(exc).__name__}: {exc}")
                    continue

            self._wake.wait(max(0.0, min(0.1, next_poll - time.monotonic())))
            self._wake.clear()
