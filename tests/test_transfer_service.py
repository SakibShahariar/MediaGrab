"""Tests for the independent transfer-service IPC boundary."""
from __future__ import annotations

import json
import os
import socket
import threading
import time
from pathlib import Path

import pytest

from mediagrab.transfer_service import (
    TransferService, _PROTOCOL_VERSION, _process_start_identity, _read_message, runtime_dir,
)


def test_runtime_directory_is_private_and_user_owned(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    path = runtime_dir()
    assert path.is_dir()
    assert path.stat().st_uid == os.getuid()
    assert path.stat().st_mode & 0o077 == 0


def test_process_start_identity_is_available_for_current_process() -> None:
    identity = _process_start_identity(os.getpid())
    assert isinstance(identity, str)
    assert identity.isdigit()
    assert _process_start_identity(999999999) is None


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
    def send_oversized() -> None:
        try:
            left.sendall(b"x" * (_MAX_MESSAGE + 1) + bytes([10]))
        except OSError:
            # The reader closes as soon as it crosses the protocol limit.
            pass

    writer = threading.Thread(target=send_oversized, daemon=True)
    try:
        writer.start()
        with pytest.raises(ValueError, match="size limit"):
            _read_message(right)
    finally:
        left.close()
        right.close()
        writer.join(timeout=1)


@pytest.mark.parametrize(("error_type", "expected_source_failure"), [
    ("source", True),
    ("ordinary", False),
])
def test_service_preserves_source_failure_signal_for_mirror_fallback(
    error_type: str, expected_source_failure: bool, monkeypatch, tmp_path: Path,
) -> None:
    from mediagrab.downloader import DownloadError, DownloadSourceError
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    service = TransferService(tmp_path / "service.sock")
    task_id = service.manager.submit("https://example.test/stream.m3u8")
    service.manager.transition(task_id, "Running", process_pid=os.getpid())
    service._progress[task_id] = {}

    class FailingTask:
        partial_path = None

        def run(self, _progress):
            error = (
                DownloadSourceError("HTTP source unavailable")
                if error_type == "source"
                else DownloadError("FFmpeg container failure")
            )
            raise error

    service._run(task_id, FailingTask())

    record = service.manager.get(task_id)
    assert record is not None
    assert record["state"] == "Failed"
    assert service._progress[task_id]["source_failure"] is expected_source_failure
    assert service._progress[task_id]["detail"]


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


def test_retry_does_not_overwrite_unreconciled_ffmpeg_partial(monkeypatch, tmp_path: Path) -> None:
    from mediagrab.task_manager import TaskManager

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    manager = TaskManager()
    partial = tmp_path / ".orphan.mediagrab-part.mkv"
    partial.write_bytes(b"possibly still owned by an orphaned ffmpeg process")
    task_id = manager.submit(
        "https://example.test/orphan.m3u8",
        payload={"options": {"output_format": "mkv"}},
        output_path=str(tmp_path),
        engine="ffmpeg",
    )
    manager.transition(
        task_id, "Running", process_pid=999999999,
        process_started="dead-service",
        temporary_path=str(partial),
        child_process_pid=999999998,
        child_process_started="unverifiable-child",
    )
    manager.transition(
        task_id, "Interrupted",
        process_pid=None, process_started=None,
        child_process_pid=None, child_process_started=None,
        error="Transfer service restarted; task requires reconciliation",
    )

    service = TransferService(tmp_path / "service.sock")
    response = service._dispatch({
        "command": "submit", "task_id": task_id,
        "url": "https://example.test/orphan.m3u8",
        "destination": str(tmp_path),
        "options": {"output_format": "mkv"},
    })

    assert response["ok"] is False
    assert "will not overwrite" in response["error"]
    assert partial.read_bytes() == b"possibly still owned by an orphaned ffmpeg process"
    record = manager.get(task_id)
    assert record is not None
    assert record["state"] == "Interrupted"
    assert record["temporary_path"] == str(partial)


def test_service_refuses_duplicate_owner_when_process_identity_matches(monkeypatch, tmp_path: Path) -> None:
    import threading

    from mediagrab.task_manager import TaskManager

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    manager = TaskManager()
    task_id = manager.submit("https://example.test/live.bin")
    manager.transition(
        task_id, "Running", process_pid=os.getpid(),
        process_started=_process_start_identity(os.getpid()),
    )
    service = TransferService(tmp_path / "runtime" / "service.sock")
    errors: list[BaseException] = []

    def run_service() -> None:
        try:
            service.serve_forever()
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=run_service, daemon=True)
    worker.start()
    worker.join(timeout=2)
    assert not worker.is_alive()
    assert errors and isinstance(errors[0], RuntimeError)
    assert "second transfer owner" in str(errors[0])
    assert not service.path.exists()
    assert manager.get(task_id)["state"] == "Running"


def test_service_startup_marks_orphaned_running_tasks_interrupted(monkeypatch, tmp_path: Path) -> None:
    import threading
    import time

    from mediagrab.task_manager import TaskManager

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    manager = TaskManager()
    task_id = manager.submit("https://example.test/orphan.bin")
    manager.transition(task_id, "Running", process_pid=999999)
    service = TransferService(tmp_path / "runtime" / "service.sock")
    worker = threading.Thread(target=service.serve_forever, daemon=True)
    worker.start()
    try:
        deadline = time.monotonic() + 2
        while not service.path.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert service.path.exists()
        deadline = time.monotonic() + 2
        recovered = manager.get(task_id)
        while recovered is not None and recovered["state"] == "Running" and time.monotonic() < deadline:
            time.sleep(0.01)
            recovered = manager.get(task_id)
        assert recovered is not None
        assert recovered["state"] == "Interrupted"
        assert recovered["process_pid"] is None
        assert "service restarted" in recovered["error"].lower()
    finally:
        service._dispatch({"command": "shutdown"})
        worker.join(timeout=2)
        assert not worker.is_alive()



def test_service_restart_reconciles_recorded_ffmpeg_child(monkeypatch, tmp_path: Path) -> None:
    import time

    from mediagrab.task_manager import TaskManager
    import mediagrab.transfer_service as transfer_service

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    manager = TaskManager()
    task_id = manager.submit("https://example.test/orphan.m3u8")
    temporary = str(tmp_path / ".orphan.mediagrab-part.mkv")
    Path(temporary).write_bytes(b"incomplete FFmpeg output")
    manager.transition(
        task_id, "Running", process_pid=999999999,
        process_started="dead-service", temporary_path=temporary,
        child_process_pid=43210, child_process_started="ffmpeg-start-ticks",
    )
    stopped: list[tuple[int, str, str | None]] = []
    monkeypatch.setattr(
        transfer_service, "_stop_matching_ffmpeg",
        lambda pid, started, path: stopped.append((pid, started, path)) or True,
    )
    service = TransferService(tmp_path / "runtime" / "service.sock")
    worker = threading.Thread(target=service.serve_forever, daemon=True)
    worker.start()
    try:
        deadline = time.monotonic() + 2
        recovered = manager.get(task_id)
        while time.monotonic() < deadline and (
            recovered is None or recovered["state"] != "Interrupted"
        ):
            time.sleep(0.01)
            recovered = manager.get(task_id)
        assert recovered is not None
        assert recovered["state"] == "Interrupted"
        assert recovered["child_process_pid"] is None
        assert recovered["child_process_started"] is None
        assert recovered["temporary_path"] is None
        assert stopped == [(43210, "ffmpeg-start-ticks", temporary)]
        assert not Path(temporary).exists()
    finally:
        service._dispatch({"command": "shutdown"})
        worker.join(timeout=2)
        assert not worker.is_alive()



def test_real_ffmpeg_orphan_is_identity_checked_and_stopped(tmp_path: Path) -> None:
    import shutil
    import subprocess
    import time

    from mediagrab.transfer_service import (
        _process_start_identity, _stop_matching_ffmpeg,
    )

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg is not installed")
    temporary = tmp_path / ".orphan.mediagrab-part.mkv"
    process = subprocess.Popen(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
            "-re", "-f", "lavfi", "-i", "color=c=black:s=32x32:r=1",
            "-t", "60", "-c:v", "mpeg4", "-f", "matroska", "-y",
            str(temporary),
        ],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 5
        identity = None
        while time.monotonic() < deadline:
            identity = _process_start_identity(process.pid)
            if identity is not None and process.poll() is None:
                break
            time.sleep(0.025)
        assert identity is not None
        assert process.poll() is None

        # A mismatched start identity must never signal a live process.
        assert not _stop_matching_ffmpeg(process.pid, identity + "-stale", str(temporary))
        assert process.poll() is None

        assert _stop_matching_ffmpeg(process.pid, identity, str(temporary))
        process.wait(timeout=3)
        assert process.poll() is not None
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=3)


def test_stale_ffmpeg_output_cleanup_only_removes_owned_regular_temp(
    tmp_path: Path,
) -> None:
    from mediagrab.transfer_service import _remove_stale_ffmpeg_output

    temporary = tmp_path / ".sample.mediagrab-part.mkv"
    temporary.write_bytes(b"incomplete")
    assert _remove_stale_ffmpeg_output(str(temporary))
    assert not temporary.exists()

    ordinary = tmp_path / "sample.mkv"
    ordinary.write_bytes(b"completed")
    assert not _remove_stale_ffmpeg_output(str(ordinary))
    assert ordinary.read_bytes() == b"completed"

    target = tmp_path / "target.mediagrab-part.mkv"
    target.write_bytes(b"keep")
    link = tmp_path / ".linked.mediagrab-part.mkv"
    link.symlink_to(target)
    assert not _remove_stale_ffmpeg_output(str(link))
    assert target.read_bytes() == b"keep"



def test_service_restart_stops_real_orphan_ffmpeg_and_removes_its_output(
    monkeypatch, tmp_path: Path,
) -> None:
    import shutil
    import subprocess
    import time

    from mediagrab.task_manager import TaskManager
    from mediagrab.transfer_service import _process_start_identity

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg is not installed")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    temporary = tmp_path / ".orphan.mediagrab-part.mkv"
    process = subprocess.Popen(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
            "-re", "-f", "lavfi", "-i", "color=c=black:s=32x32:r=1",
            "-t", "60", "-c:v", "mpeg4", "-f", "matroska", "-y",
            str(temporary),
        ],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True,
    )
    service = None
    worker = None
    try:
        deadline = time.monotonic() + 8
        identity = None
        while time.monotonic() < deadline:
            identity = _process_start_identity(process.pid)
            if identity is not None and process.poll() is None and temporary.exists():
                break
            time.sleep(0.05)
        assert identity is not None
        assert process.poll() is None
        assert temporary.is_file()

        manager = TaskManager()
        task_id = manager.submit("https://example.test/orphan.m3u8")
        manager.transition(
            task_id, "Running", process_pid=999999999,
            process_started="dead-service-identity",
            temporary_path=str(temporary),
            child_process_pid=process.pid,
            child_process_started=identity,
        )
        service = TransferService(tmp_path / "runtime" / "service.sock")
        worker = threading.Thread(target=service.serve_forever, daemon=True)
        worker.start()

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            record = manager.get(task_id)
            if record is not None and record["state"] == "Interrupted":
                break
            time.sleep(0.025)
        assert record is not None
        assert record["state"] == "Interrupted"
        assert record["child_process_pid"] is None
        assert record["temporary_path"] is None
        process.wait(timeout=3)
        assert process.poll() is not None
        assert not temporary.exists()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=3)
        if service is not None and worker is not None and worker.is_alive():
            service._dispatch({"command": "shutdown"})
            worker.join(timeout=3)
            assert not worker.is_alive()



@pytest.mark.parametrize("payload", [
    b"complete output persisted before service transition",
    b"",
])
def test_service_restart_recovers_completed_atomic_rename(
    monkeypatch, tmp_path: Path, payload: bytes,
) -> None:
    from mediagrab.task_manager import TaskManager

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    destination = tmp_path / "downloads"
    destination.mkdir()
    final_path = destination / "finished.bin"
    final_path.write_bytes(payload)
    partial_path = destination / "finished.bin.part"

    manager = TaskManager()
    task_id = manager.submit(
        "https://example.test/finished.bin",
        output_path=str(destination), engine="http",
    )
    manager.transition(
        task_id, "Running", process_pid=999999999,
        process_started="dead-service",
    )
    manager.checkpoint(
        task_id, bytes_received=len(payload), expected_bytes=len(payload),
        temporary_path=str(partial_path), final_path=str(final_path),
    )

    service = TransferService(tmp_path / "runtime" / "service.sock")
    worker = threading.Thread(target=service.serve_forever, daemon=True)
    worker.start()
    try:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            recovered = manager.get(task_id)
            if recovered is not None and recovered["state"] == "Completed":
                break
            time.sleep(0.02)
        assert recovered is not None
        assert recovered["state"] == "Completed"
        assert recovered["output_path"] == str(final_path)
        assert recovered["final_path"] == str(final_path)
        assert recovered["temporary_path"] is None
        assert recovered["bytes_received"] == len(payload)
        assert recovered["expected_bytes"] == len(payload)
        assert final_path.read_bytes() == payload
    finally:
        service._dispatch({"command": "shutdown"})
        worker.join(timeout=3)
        assert not worker.is_alive()


def test_service_restart_does_not_finalize_when_partial_still_exists(
    monkeypatch, tmp_path: Path,
) -> None:
    from mediagrab.task_manager import TaskManager

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    destination = tmp_path / "downloads"
    destination.mkdir()
    final_path = destination / "unfinished.bin"
    final_path.write_bytes(b"some output")
    partial_path = destination / "unfinished.bin.part"
    partial_path.write_bytes(b"still writing")

    manager = TaskManager()
    task_id = manager.submit(
        "https://example.test/unfinished.bin",
        output_path=str(destination), engine="http",
    )
    manager.transition(
        task_id, "Running", process_pid=999999999,
        process_started="dead-service",
    )
    manager.checkpoint(
        task_id, bytes_received=5, temporary_path=str(partial_path),
        final_path=str(final_path),
    )

    service = TransferService(tmp_path / "runtime" / "service.sock")
    worker = threading.Thread(target=service.serve_forever, daemon=True)
    worker.start()
    try:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            recovered = manager.get(task_id)
            if recovered is not None and recovered["state"] == "Interrupted":
                break
            time.sleep(0.02)
        assert recovered is not None
        assert recovered["state"] == "Interrupted"
        assert recovered["output_path"] == str(destination)
        assert recovered["temporary_path"] == str(partial_path)
        assert partial_path.read_bytes() == b"still writing"
    finally:
        service._dispatch({"command": "shutdown"})
        worker.join(timeout=3)
        assert not worker.is_alive()
