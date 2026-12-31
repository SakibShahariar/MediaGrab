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
        submit_script = (
            "import json\\n"
            "from mediagrab.transfer_client import TransferClient\\n"
            f"result = TransferClient(start=False).submit({task_id!r}, {url!r}, {str(destination)!r}, {{'filename': 'payload.bin'}})\\n"
            "print(json.dumps(result))"
        )
        submitted = subprocess.run(
            [sys.executable, "-c", submit_script],
            check=True, capture_output=True, text=True,
            env=os.environ.copy(), timeout=5,
        )
        assert json.loads(submitted.stdout)["ok"] is True

        # A second process reconnects after the submitter has exited and waits
        # for the exact same task to finish under service ownership.
        observe_script = (
            "import json, time\\n"
            "from mediagrab.transfer_client import TransferClient\\n"
            "client = TransferClient(start=False)\\n"
            f"task_id = {task_id!r}\\n"
            "deadline = time.monotonic() + 10\\n"
            "while time.monotonic() < deadline:\\n"
            "    record = next((item for item in client.list() if item['task_id'] == task_id), None)\\n"
            "    if record and record['state'] in {'Completed', 'Failed'}:\\n"
            "        print(json.dumps(record))\\n"
            "        break\\n"
            "    time.sleep(0.05)\\n"
            "else:\\n"
            "    raise SystemExit('service task did not reach a terminal state')"
        )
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
