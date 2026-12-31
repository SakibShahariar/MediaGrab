"""End-to-end tests for the independent transfer service IPC and worker path."""
from __future__ import annotations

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
        first_client = None
        while time.monotonic() < deadline:
            try:
                first_client = TransferClient(start=False)
                break
            except OSError:
                time.sleep(0.01)
        assert first_client is not None
        task_id = "service-http-integration"
        submitted = first_client.submit(
            task_id,
            f"http://127.0.0.1:{http.server_port}/payload.bin",
            str(destination),
            {"filename": "payload.bin"},
        )
        assert submitted["ok"] is True

        # A fresh client represents a newly opened GTK process. It must discover
        # the existing service and see the same task instead of submitting a
        # second transfer or depending on the first client's lifetime.
        reconnected_client = TransferClient(start=False)
        deadline = time.monotonic() + 10
        observed = None
        while time.monotonic() < deadline:
            records = reconnected_client.list()
            observed = next((item for item in records if item["task_id"] == task_id), None)
            if observed and observed["state"] == "Completed":
                break
            if observed and observed["state"] == "Failed":
                raise AssertionError(observed.get("error") or "service transfer failed")
            time.sleep(0.05)

        assert observed is not None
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
