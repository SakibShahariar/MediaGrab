"""End-to-end tests for the independent transfer service IPC and worker path."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from mediagrab.transfer_client import TransferClient, _exchange
from mediagrab.transfer_service import TransferService


_PAYLOAD = (b"MediaGrab service integration payload\n" * 4096)


class _PayloadHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Length", str(len(_PAYLOAD)))
        self.send_header("Content-Type", "application/octet-stream")
        self.end_headers()
        self.wfile.write(_PAYLOAD)

    def log_message(self, *_args: object) -> None:
        pass


def _wait_for_transfer_client(timeout: float = 4.0) -> TransferClient:
    """Wait for the service socket to become connectable, not merely to exist."""
    deadline = time.monotonic() + timeout
    last_error: OSError | None = None
    while time.monotonic() < deadline:
        try:
            return TransferClient(start=False)
        except OSError as exc:
            last_error = exc
            time.sleep(0.01)
    raise AssertionError("transfer service did not become IPC-ready") from last_error


def test_http_transfer_runs_in_service_and_reconnects_over_ipc(
    monkeypatch, tmp_path: Path,
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "runtime"))
    destination = tmp_path / "downloads"
    destination.mkdir()
    http = ThreadingHTTPServer(("127.0.0.1", 0), _PayloadHandler)
    http_thread = threading.Thread(target=http.serve_forever, daemon=True)
    http_thread.start()

    service = TransferService()
    service_thread = threading.Thread(target=service.serve_forever, daemon=True)
    service_thread.start()
    try:
        deadline = time.monotonic() + 3
        while not service.path.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert service.path.exists()

        deadline = time.monotonic() + 3
        ready = False
        while time.monotonic() < deadline:
            try:
                TransferClient(start=False)
                ready = True
                break
            except OSError:
                time.sleep(0.01)
        assert ready
        task_id = "service-http-integration"
        url = f"http://127.0.0.1:{http.server_port}/payload.bin"

        # Submit from a separate short-lived client process. Its exit must not
        # own, cancel, or otherwise affect the service-side transfer worker.
        submit_script = "\n".join([
            "import json",
            "from mediagrab.transfer_client import TransferClient",
            f"result = TransferClient(start=False).submit({task_id!r}, {url!r}, {str(destination)!r}, {{'filename': 'payload.bin'}})",
            "print(json.dumps(result))",
        ])
        submitted = subprocess.run(
            [sys.executable, "-c", submit_script],
            check=True, capture_output=True, text=True,
            env=os.environ.copy(), timeout=5,
        )
        assert json.loads(submitted.stdout)["ok"] is True

        # A second process reconnects after the submitter has exited and waits
        # for the exact same task to finish under service ownership.
        observe_script = "\n".join([
            "import json, time",
            "from mediagrab.transfer_client import TransferClient",
            "client = TransferClient(start=False)",
            f"task_id = {task_id!r}",
            "deadline = time.monotonic() + 10",
            "while time.monotonic() < deadline:",
            "    record = next((item for item in client.list() if item['task_id'] == task_id), None)",
            "    if record and record['state'] in {'Completed', 'Failed'}:",
            "        print(json.dumps(record))",
            "        break",
            "    time.sleep(0.05)",
            "else:",
            "    raise SystemExit('service task did not reach a terminal state')",
        ])
        observed_process = subprocess.run(
            [sys.executable, "-c", observe_script],
            check=True, capture_output=True, text=True,
            env=os.environ.copy(), timeout=12,
        )
        observed = json.loads(observed_process.stdout)
        assert observed["state"] == "Completed"
        output = destination / "payload.bin"
        assert output.read_bytes() == _PAYLOAD
        assert observed["output_path"] == str(output)
        assert observed["final_path"] == str(output)
        assert observed["temporary_path"] is None
    finally:
        try:
            _exchange({"command": "shutdown"})
        except (OSError, RuntimeError):
            service._dispatch({"command": "shutdown"})
        service_thread.join(timeout=3)
        http.shutdown()
        http.server_close()
        http_thread.join(timeout=3)
        assert not service_thread.is_alive()



class _SlowPayloadHandler(BaseHTTPRequestHandler):
    payload = b"MediaGrab independent UI lifecycle payload\n" * 8192

    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.payload)))
        self.send_header("Content-Type", "application/octet-stream")
        self.end_headers()
        for offset in range(0, len(self.payload), 1024):
            self.wfile.write(self.payload[offset:offset + 1024])
            self.wfile.flush()
            time.sleep(0.02)

    def log_message(self, *_args: object) -> None:
        pass


def test_bridge_process_can_exit_and_reconnect_while_service_finishes(
    monkeypatch, tmp_path: Path,
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "runtime"))
    destination = tmp_path / "bridge-downloads"
    destination.mkdir()
    http = ThreadingHTTPServer(("127.0.0.1", 0), _SlowPayloadHandler)
    http_thread = threading.Thread(target=http.serve_forever, daemon=True)
    http_thread.start()

    env = os.environ.copy()
    service_process = subprocess.Popen(
        [sys.executable, "-m", "mediagrab.transfer_service"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, env=env, start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            try:
                TransferClient(start=False)
                break
            except (OSError, RuntimeError):
                if service_process.poll() is not None:
                    raise AssertionError("transfer service exited before becoming ready")
                time.sleep(0.05)
        else:
            raise AssertionError("transfer service did not become ready")

        task_id = "bridge-process-lifecycle"
        url = f"http://127.0.0.1:{http.server_port}/slow-payload.bin"
        gui_process_script = "\n".join([
            "import json, time",
            "from mediagrab.transfer_bridge import TransferBridge",
            "snapshots = []",
            "connections = []",
            "bridge = TransferBridge(lambda callback, *args: callback(*args),",
            "    lambda rows: snapshots.append(rows),",
            "    lambda connected, error: connections.append((connected, error)),",
            "    interval=0.03)",
            "bridge.start()",
            "deadline = time.monotonic() + 5",
            "while not connections or not connections[-1][0]:",
            "    if time.monotonic() > deadline: raise SystemExit('bridge did not connect')",
            "    time.sleep(0.01)",
            f"bridge.submit({task_id!r}, {url!r}, {str(destination)!r}, {{'filename': 'slow-payload.bin'}})",
            "deadline = time.monotonic() + 5",
            "while time.monotonic() < deadline:",
            f"    record = next((item for rows in snapshots for item in rows if item['task_id'] == {task_id!r}), None)",
            "    if record and record['state'] == 'Running':",
            "        bridge.stop(wait=True)",
            "        print(json.dumps({'state': record['state'], 'service_pid': record['process_pid']}))",
            "        break",
            "    time.sleep(0.01)",
            "else:",
            "    bridge.stop(wait=True)",
            "    raise SystemExit('bridge did not observe active service task')",
        ])
        ui_exit = subprocess.run(
            [sys.executable, "-c", gui_process_script],
            check=False, capture_output=True, text=True,
            env=env, timeout=8,
        )
        assert ui_exit.returncode == 0, (
            f"UI bridge process failed: stdout={ui_exit.stdout!r} "
            f"stderr={ui_exit.stderr!r}"
        )
        assert json.loads(ui_exit.stdout)["state"] == "Running"

        # This is a new UI/client process after the first bridge process exited.
        observe_script = "\n".join([
            "import json, time",
            "from mediagrab.transfer_client import TransferClient",
            "client = TransferClient(start=False)",
            f"task_id = {task_id!r}",
            "deadline = time.monotonic() + 12",
            "while time.monotonic() < deadline:",
            "    record = next((item for item in client.list() if item['task_id'] == task_id), None)",
            "    if record and record['state'] in {'Completed', 'Failed'}:",
            "        print(json.dumps(record))",
            "        break",
            "    time.sleep(0.05)",
            "else: raise SystemExit('service task did not finish after UI process exit')",
        ])
        observed = subprocess.run(
            [sys.executable, "-c", observe_script],
            check=True, capture_output=True, text=True,
            env=env, timeout=15,
        )
        record = json.loads(observed.stdout)
        assert record["state"] == "Completed"
        output = destination / "slow-payload.bin"
        assert output.read_bytes() == _SlowPayloadHandler.payload
    finally:
        try:
            _exchange({"command": "shutdown"})
        except (OSError, RuntimeError):
            pass
        try:
            service_process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            service_process.terminate()
            service_process.wait(timeout=3)
        http.shutdown()
        http.server_close()
        http_thread.join(timeout=3)



class _ResumableSlowHandler(BaseHTTPRequestHandler):
    payload = b"MediaGrab pause-resume service integration\n" * 8192
    requests: list[str | None] = []

    def do_GET(self) -> None:
        range_header = self.headers.get("Range")
        type(self).requests.append(range_header)
        offset = 0
        if range_header and range_header.startswith("bytes="):
            try:
                offset = int(range_header.removeprefix("bytes=").split("-", 1)[0])
            except ValueError:
                self.send_error(400)
                return
            if offset >= len(self.payload):
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(self.payload)}")
                self.end_headers()
                return
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {offset}-{len(self.payload) - 1}/{len(self.payload)}")
        else:
            self.send_response(200)
        body = self.payload[offset:]
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", '"mediagrab-pause-resume-v1"')
        self.end_headers()
        try:
            for index in range(0, len(body), 1024):
                self.wfile.write(body[index:index + 1024])
                self.wfile.flush()
                time.sleep(0.003)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *_args: object) -> None:
        pass


def test_service_pause_resume_and_cancel_over_ipc(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "runtime"))
    destination = tmp_path / "downloads"
    destination.mkdir()
    _ResumableSlowHandler.requests = []
    http = ThreadingHTTPServer(("127.0.0.1", 0), _ResumableSlowHandler)
    http_thread = threading.Thread(target=http.serve_forever, daemon=True)
    http_thread.start()

    service = TransferService()
    service_thread = threading.Thread(target=service.serve_forever, daemon=True)
    service_thread.start()
    try:
        client = _wait_for_transfer_client()
        url = f"http://127.0.0.1:{http.server_port}/resumable.bin"
        options = {"filename": "resumable.bin", "connections": 1}
        task_id = "service-pause-resume"
        assert client.submit(task_id, url, str(destination), options)["ok"]

        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            record = next((item for item in client.list() if item["task_id"] == task_id), None)
            if record and record["progress"].get("bytes_received", 0) >= 8192:
                break
            time.sleep(0.03)
        assert record is not None
        assert record["state"] == "Running"
        assert client.pause(task_id)["ok"]

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            record = next(item for item in client.list() if item["task_id"] == task_id)
            if record["state"] == "Paused":
                break
            time.sleep(0.03)
        assert record["state"] == "Paused"
        partial = destination / "resumable.bin.part"
        assert partial.is_file()
        saved_size = partial.stat().st_size
        assert 0 < saved_size < len(_ResumableSlowHandler.payload)

        # Resubmitting the same task ID creates a fresh worker that resumes
        # from the validator-protected partial rather than duplicating bytes.
        assert client.submit(task_id, url, str(destination), options)["ok"]
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            record = next(item for item in client.list() if item["task_id"] == task_id)
            if record["state"] in {"Completed", "Failed"}:
                break
            time.sleep(0.05)
        assert record["state"] == "Completed"
        output = destination / "resumable.bin"
        assert output.read_bytes() == _ResumableSlowHandler.payload
        assert any(
            request == f"bytes={saved_size}-"
            for request in _ResumableSlowHandler.requests
        )

        cancel_id = "service-cancel"
        cancel_url = f"http://127.0.0.1:{http.server_port}/cancel.bin"
        cancel_options = {"filename": "cancel.bin", "connections": 1}
        assert client.submit(cancel_id, cancel_url, str(destination), cancel_options)["ok"]
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            cancelled = next(item for item in client.list() if item["task_id"] == cancel_id)
            if cancelled["progress"].get("bytes_received", 0) >= 4096:
                break
            time.sleep(0.03)
        assert cancelled["state"] == "Running"
        assert client.cancel(cancel_id)["ok"]
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            cancelled = next(item for item in client.list() if item["task_id"] == cancel_id)
            if cancelled["state"] == "Cancelled":
                break
            time.sleep(0.03)
        assert cancelled["state"] == "Cancelled"
        assert (destination / "cancel.bin.part").is_file()
        assert not (destination / "cancel.bin").exists()
    finally:
        try:
            _exchange({"command": "shutdown"})
        except (OSError, RuntimeError):
            service._dispatch({"command": "shutdown"})
        service_thread.join(timeout=3)
        http.shutdown()
        http.server_close()
        http_thread.join(timeout=3)
        assert not service_thread.is_alive()



def test_service_exposes_source_failure_for_gtk_mirror_failover(
    monkeypatch, tmp_path: Path,
) -> None:
    class MissingHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_error(404, "mirror source unavailable")

        def log_message(self, *_args: object) -> None:
            pass

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "runtime"))
    http = ThreadingHTTPServer(("127.0.0.1", 0), MissingHandler)
    http_thread = threading.Thread(target=http.serve_forever, daemon=True)
    http_thread.start()
    service = TransferService()
    service_thread = threading.Thread(target=service.serve_forever, daemon=True)
    service_thread.start()
    try:
        client = _wait_for_transfer_client()
        task_id = "service-source-failure"
        url = f"http://127.0.0.1:{http.server_port}/missing.bin"
        assert client.submit(
            task_id, url, str(tmp_path / "downloads"),
            {"filename": "missing.bin"},
        )["ok"]

        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            record = next(item for item in client.list() if item["task_id"] == task_id)
            if record["state"] in {"Completed", "Failed"}:
                break
            time.sleep(0.03)
        assert record["state"] == "Failed"
        assert record["progress"]["source_failure"] is True
        assert "404" in record["error"]
    finally:
        try:
            _exchange({"command": "shutdown"})
        except (OSError, RuntimeError):
            service._dispatch({"command": "shutdown"})
        service_thread.join(timeout=3)
        http.shutdown()
        http.server_close()
        http_thread.join(timeout=3)
        assert not service_thread.is_alive()



def test_killed_service_reaps_real_ffmpeg_child_after_restart(
    monkeypatch, tmp_path: Path,
) -> None:
    import pytest
    import shutil
    import subprocess

    from mediagrab.task_manager import TaskManager
    from mediagrab.transfer_service import (
        _process_start_identity, _remove_stale_ffmpeg_output,
        _stop_matching_ffmpeg,
    )

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg is not installed")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "runtime"))

    segment = tmp_path / "segment.ts"
    subprocess.run(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=black:s=64x64:r=10",
            "-t", "30", "-c:v", "mpeg2video", "-b:v", "200k",
            "-f", "mpegts", "-y", str(segment),
        ],
        check=True, capture_output=True, timeout=20,
    )
    segment_bytes = segment.read_bytes()
    assert len(segment_bytes) > 32768
    segment_requested = threading.Event()

    class SlowTransportStreamHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path.split("?", 1)[0] != "/segment.ts":
                self.send_error(404)
                return
            segment_requested.set()
            self.send_response(200)
            self.send_header("Content-Length", str(len(segment_bytes)))
            self.send_header("Content-Type", "video/mp2t")
            self.end_headers()
            try:
                for offset in range(0, len(segment_bytes), 512):
                    self.wfile.write(segment_bytes[offset:offset + 512])
                    self.wfile.flush()
                    time.sleep(0.02)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *_args: object) -> None:
            pass

    http = ThreadingHTTPServer(("127.0.0.1", 0), SlowTransportStreamHandler)
    http_thread = threading.Thread(target=http.serve_forever, daemon=True)
    http_thread.start()
    env = os.environ.copy()
    service_process = subprocess.Popen(
        [sys.executable, "-m", "mediagrab.transfer_service"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, env=env, start_new_session=True,
    )
    restarted_pid = None
    child_pid = None
    child_started = None
    temporary_path = None
    try:
        client = None
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            try:
                client = TransferClient(start=False)
                break
            except (OSError, RuntimeError):
                if service_process.poll() is not None:
                    raise AssertionError("transfer service exited before becoming ready")
                time.sleep(0.05)
        assert client is not None

        task_id = "service-hard-crash-ffmpeg"
        url = f"http://127.0.0.1:{http.server_port}/segment.ts"
        destination = tmp_path / "stream-output"
        assert client.submit(
            task_id, url, str(destination),
            {"filename": "orphan.mkv", "output_format": "mkv"},
        )["ok"]

        manager = TaskManager()
        deadline = time.monotonic() + 10
        record = None
        while time.monotonic() < deadline:
            record = manager.get(task_id)
            if (
                record is not None
                and isinstance(record.get("child_process_pid"), int)
                and record.get("child_process_started")
                and segment_requested.is_set()
            ):
                child_pid = record["child_process_pid"]
                child_started = record["child_process_started"]
                temporary_path = record.get("temporary_path")
                break
            time.sleep(0.03)
        assert record is not None
        assert isinstance(child_pid, int), f"FFmpeg child PID was not checkpointed: {record!r}"
        assert isinstance(child_started, str), f"FFmpeg start identity was not checkpointed: {record!r}"
        assert temporary_path
        assert _process_start_identity(child_pid) == child_started
        assert segment_requested.is_set()

        # The FFmpeg child has its own session, so a hard service death must
        # leave it alive long enough for the next service to reconcile it.
        service_process.kill()
        service_process.wait(timeout=3)
        assert _process_start_identity(child_pid) == child_started

        restarted = TransferClient()
        restarted_pid = int(restarted.service["pid"])
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            record = manager.get(task_id)
            if record is not None and record["state"] == "Interrupted":
                break
            time.sleep(0.03)
        assert record is not None
        assert record["state"] == "Interrupted"
        assert record["child_process_pid"] is None
        assert record["child_process_started"] is None
        assert record["temporary_path"] is None
        assert not Path(temporary_path).exists()

        def original_child_is_running() -> bool:
            if _process_start_identity(child_pid) != child_started:
                return False
            try:
                stat_line = Path(f"/proc/{child_pid}/stat").read_text(encoding="ascii")
                state = stat_line[stat_line.rfind(")") + 2:].split()[0]
                return state not in {"Z", "X"}
            except OSError:
                return False

        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and original_child_is_running():
            time.sleep(0.03)
        assert not original_child_is_running()
    finally:
        if service_process.poll() is None:
            service_process.kill()
            service_process.wait(timeout=3)
        if (
            child_pid is not None and child_started is not None
            and temporary_path is not None
            and _process_start_identity(child_pid) == child_started
        ):
            if _stop_matching_ffmpeg(child_pid, child_started, temporary_path):
                _remove_stale_ffmpeg_output(temporary_path)
        if restarted_pid is not None:
            try:
                _exchange({"command": "shutdown"})
            except (OSError, RuntimeError):
                pass
        http.shutdown()
        http.server_close()
        http_thread.join(timeout=3)



def test_failed_source_can_retry_same_task_id_against_mirror(
    monkeypatch, tmp_path: Path,
) -> None:
    """Exercise the service-side retry contract used by GTK mirror failover."""
    payload = b"MediaGrab mirror failover payload\\n" * 2048

    class MirrorHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/primary.bin":
                self.send_error(404, "primary source unavailable")
                return
            if self.path != "/mirror.bin":
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Content-Type", "application/octet-stream")
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args: object) -> None:
            pass

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "runtime"))
    destination = tmp_path / "mirror-downloads"
    destination.mkdir()
    http = ThreadingHTTPServer(("127.0.0.1", 0), MirrorHandler)
    http_thread = threading.Thread(target=http.serve_forever, daemon=True)
    http_thread.start()
    service = TransferService()
    service_thread = threading.Thread(target=service.serve_forever, daemon=True)
    service_thread.start()
    try:
        client = _wait_for_transfer_client()
        task_id = "service-mirror-failover"
        primary = f"http://127.0.0.1:{http.server_port}/primary.bin"
        mirror = f"http://127.0.0.1:{http.server_port}/mirror.bin"
        options = {"filename": "mirror-result.bin", "connections": 1}

        assert client.submit(task_id, primary, str(destination), options)["ok"]
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            record = next(
                item for item in client.list() if item["task_id"] == task_id
            )
            if record["state"] == "Failed":
                break
            time.sleep(0.03)
        assert record["state"] == "Failed"
        assert record["progress"]["source_failure"] is True

        # GTK keeps the row's stable ID when switching to its next mirror.
        # The service must accept that same ID after the failed attempt has
        # fully left the active-worker registry.
        assert client.submit(task_id, mirror, str(destination), options)["ok"]
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            record = next(
                item for item in client.list() if item["task_id"] == task_id
            )
            if record["state"] in {"Completed", "Failed"}:
                break
            time.sleep(0.03)
        assert record["state"] == "Completed"
        output = destination / "mirror-result.bin"
        assert output.read_bytes() == payload
        assert record["output_path"] == str(output)
    finally:
        try:
            _exchange({"command": "shutdown"})
        except (OSError, RuntimeError):
            service._dispatch({"command": "shutdown"})
        service_thread.join(timeout=3)
        http.shutdown()
        http.server_close()
        http_thread.join(timeout=3)
        assert not service_thread.is_alive()
