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
            time.sleep(0.004)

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
        gui_process_script = "\\n".join([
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
            check=True, capture_output=True, text=True,
            env=env, timeout=8,
        )
        assert json.loads(ui_exit.stdout)["state"] == "Running"

        # This is a new UI/client process after the first bridge process exited.
        observe_script = "\\n".join([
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
