"""Tests for the independent transfer-service IPC boundary."""
from __future__ import annotations

import json
import os
import socket
from pathlib import Path

import pytest

from mediagrab.transfer_service import (
    TransferService, _PROTOCOL_VERSION, _read_message, runtime_dir,
)


def test_runtime_directory_is_private_and_user_owned(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    path = runtime_dir()
    assert path.is_dir()
    assert path.stat().st_uid == os.getuid()
    assert path.stat().st_mode & 0o077 == 0


def test_ipc_rejects_wrong_protocol_version() -> None:
    left, right = socket.socketpair()
    try:
        left.sendall(json.dumps({"version": 999, "command": "ping"}).encode() + b"\n")
        with pytest.raises(ValueError, match="unsupported"):
            _read_message(right)
    finally:
        left.close()
        right.close()


def test_ipc_rejects_oversized_message() -> None:
    from mediagrab.transfer_service import _MAX_MESSAGE
    left, right = socket.socketpair()
    try:
        left.sendall(b"x" * (_MAX_MESSAGE + 1))
        with pytest.raises(ValueError, match="size limit"):
            _read_message(right)
    finally:
        left.close()
        right.close()


def test_service_rejects_unknown_command(tmp_path: Path) -> None:
    service = TransferService(tmp_path / "service.sock")
    response = service._dispatch({"command": "unknown"})
    assert response == {"ok": False, "error": "unknown command"}


def test_service_validates_transfer_options(tmp_path: Path) -> None:
    service = TransferService(tmp_path / "service.sock")
    response = service._dispatch({
        "command": "submit", "task_id": "task-one",
        "url": "https://example.test/file.bin",
        "destination": str(tmp_path),
        "options": {"unexpected": True},
    })
    assert response["ok"] is False
    assert "unsupported transfer options" in response["error"]
