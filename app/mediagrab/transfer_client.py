"""Synchronous client for the independent MediaGrab transfer service."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from typing import Any

from mediagrab.transfer_service import _MAX_MESSAGE, _PROTOCOL_VERSION, socket_path


def _exchange(request: dict[str, Any], timeout: float = 2.0) -> dict[str, Any]:
    payload = json.dumps(
        {"version": _PROTOCOL_VERSION, **request},
        separators=(",", ":"), ensure_ascii=False,
    ).encode() + b"\n"
    if len(payload) > _MAX_MESSAGE:
        raise ValueError("request exceeds the MediaGrab IPC size limit")
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    connection.settimeout(timeout)
    try:
        connection.connect(str(socket_path()))
        connection.sendall(payload)
        data = bytearray()
        while not data.endswith(b"\n"):
            chunk = connection.recv(min(65536, _MAX_MESSAGE + 1 - len(data)))
            if not chunk:
                raise ConnectionError("MediaGrab service closed the connection")
            data.extend(chunk)
            if len(data) > _MAX_MESSAGE:
                raise ValueError("service response exceeds the protocol size limit")
        result = json.loads(data)
        if not isinstance(result, dict):
            raise ValueError("invalid MediaGrab service response")
        return result
    finally:
        connection.close()


def ensure_service(timeout: float = 5.0) -> dict[str, Any]:
    try:
        response = _exchange({"command": "ping"})
        if response.get("ok"):
            return response
    except (OSError, ValueError, ConnectionError):
        pass
    path = socket_path()
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    subprocess.Popen(
        [sys.executable, "-m", "mediagrab.transfer_service"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True,
        env=os.environ.copy(),
    )
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            response = _exchange({"command": "ping"}, timeout=0.5)
            if response.get("ok"):
                return response
        except (OSError, ValueError, ConnectionError) as exc:
            last_error = exc
        time.sleep(0.05)
    raise RuntimeError(f"MediaGrab transfer service did not become ready: {last_error}")


class TransferClient:
    def __init__(self, *, start: bool = True) -> None:
        if start:
            self.service = ensure_service()
        else:
            self.service = _exchange({"command": "ping"})

    def submit(
        self, task_id: str, url: str, destination: str,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return _exchange({
            "command": "submit", "task_id": task_id, "url": url,
            "destination": destination, "options": options or {},
        })

    def list(self) -> list[dict[str, Any]]:
        response = _exchange({"command": "list"})
        if not response.get("ok"):
            raise RuntimeError(response.get("error", "service list failed"))
        return response["tasks"]

    def pause(self, task_id: str) -> dict[str, Any]:
        return _exchange({"command": "pause", "task_id": task_id})

    def cancel(self, task_id: str) -> dict[str, Any]:
        return _exchange({"command": "cancel", "task_id": task_id})
