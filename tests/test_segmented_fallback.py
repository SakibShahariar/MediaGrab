from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from mediagrab.downloader import DownloadTask


PAYLOAD = bytes(range(256)) * 1024


def test_changed_range_validator_discards_segments_and_restarts_safely(tmp_path: Path) -> None:
    observed = {"range_requests": 0, "full_requests": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            range_header = self.headers.get("Range")
            if range_header == "bytes=0-0":
                observed["range_requests"] += 1
                self.send_response(206)
                self.send_header("ETag", '"version-1"')
                self.send_header("Content-Range", f"bytes 0-0/{len(PAYLOAD)}")
                self.send_header("Content-Length", "1")
                self.end_headers()
                self.wfile.write(PAYLOAD[:1])
                return
            if range_header:
                observed["range_requests"] += 1
                start, end = map(int, range_header.removeprefix("bytes=").split("-", 1))
                body = PAYLOAD[start:end + 1]
                self.send_response(206)
                self.send_header("ETag", '"version-2"')
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(PAYLOAD)}")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            observed["full_requests"] += 1
            self.send_response(200)
            self.send_header("ETag", '"version-2"')
            self.send_header("Content-Length", str(len(PAYLOAD)))
            self.end_headers()
            self.wfile.write(PAYLOAD)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        task = DownloadTask(
            f"http://127.0.0.1:{server.server_port}/payload.bin",
            tmp_path,
            connections=2,
        )
        result = task.run()
        assert result.read_bytes() == PAYLOAD
        assert observed["range_requests"] >= 2
        assert observed["full_requests"] == 1
        assert task.state == "completed"
        assert not list(tmp_path.glob("*.seg*"))
        assert not list(tmp_path.glob("*.segments.json"))
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()
