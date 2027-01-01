"""Tests for the HTTP download core using a local server."""

from __future__ import annotations

import http.client
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from mediagrab.downloader import (
    DownloadError,
    DownloadSourceError,
    DownloadTask,
    filename_from_url,
    _RangeRequestControl,
    _TransferRate,
)


PAYLOAD = b"MediaGrab test payload\\n" * 4096


class Handler(BaseHTTPRequestHandler):
    def do_HEAD(self) -> None:  # noqa: N802
        if self.path.startswith("/payload"):
            self.send_response(200)
            self.send_header("Content-Length", str(len(PAYLOAD)))
            self.end_headers()
        elif self.path.startswith("/norange"):
            self.send_error(405, "HEAD not supported")
        else:
            self.send_error(404, "Not found")

    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/redirect"):
            self.send_response(302)
            self.send_header("Location", "/payload.bin?token=target-secret")
            self.end_headers()
            return
        if self.path.startswith("/missing"):
            self.send_error(404, "Not found")
            return
        range_header = self.headers.get("Range")
        if self.path.startswith("/norange"):
            range_header = None
        body = PAYLOAD
        if range_header and range_header.startswith("bytes="):
            try:
                first, _, last_text = range_header.removeprefix("bytes=").partition("-")
                offset = int(first)
                last = min(int(last_text), len(PAYLOAD) - 1) if last_text else len(PAYLOAD) - 1
            except ValueError:
                self.send_error(400, "Invalid Range")
                return
            if offset >= len(PAYLOAD) or last < offset:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(PAYLOAD)}")
                self.end_headers()
                return
            body = PAYLOAD[offset:last + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {offset}-{last}/{len(PAYLOAD)}")
        else:
            self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except BrokenPipeError:
            pass

    def log_message(self, _format: str, *_args: object) -> None:
        pass


@pytest.fixture()
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}"
    finally:
        httpd.shutdown()
        thread.join(timeout=2)
        httpd.server_close()


def test_direct_download_uses_sanitized_source_page_referer(tmp_path: Path) -> None:
    task = DownloadTask(
        "https://cdn.example.test/video.mp4", tmp_path,
        source_page_url="https://watch.example.test/watch/672?session=private#player",
    )
    requests = []

    class Response:
        headers = {"Content-Length": "1234"}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    def fake_open(request):
        requests.append(request)
        return Response()

    task._open = fake_open
    assert task.probe_size() == 1234
    assert len(requests) == 1
    assert requests[0].get_header("Referer") == "https://watch.example.test/watch/672"
    assert requests[0].get_header("Cookie") is None
    assert task.source_page_url == "https://watch.example.test/watch/672"


def test_direct_download_suppresses_unsafe_source_referers(tmp_path: Path) -> None:
    downgraded = DownloadTask(
        "http://cdn.example.test/video.mp4", tmp_path,
        source_page_url="https://watch.example.test/watch/672?secret=private",
    )
    self_referrer = DownloadTask(
        "https://watch.example.test/watch/672", tmp_path,
        source_page_url="https://watch.example.test/watch/672?secret=private",
    )
    assert downgraded.source_page_url is None
    assert self_referrer.source_page_url is None


def test_filename_from_url() -> None:
    assert filename_from_url("https://example.test/files/my%20file.zip?token=abc") == "my file.zip"
    assert filename_from_url("https://example.test/") == "example.test"


def test_rejects_non_http_urls(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        DownloadTask("file:///etc/passwd", tmp_path)



def test_probe_size_uses_head_without_downloading_body(tmp_path: Path, server: str) -> None:
    task = DownloadTask(f"{server}/payload.bin", tmp_path)
    assert task.probe_size() == len(PAYLOAD)
    assert task.state == "queued"


def test_probe_size_uses_content_length_when_server_ignores_range(tmp_path: Path, server: str) -> None:
    task = DownloadTask(f"{server}/norange.bin", tmp_path)
    assert task.probe_size() == len(PAYLOAD)


def test_download_writes_file_and_reports_completion(tmp_path: Path, server: str) -> None:
    progress = []
    task = DownloadTask(f"{server}/payload.bin", tmp_path, chunk_size=4096)
    result = task.run(progress.append)

    assert result.name == "payload.bin"
    assert result.read_bytes() == PAYLOAD
    assert task.state == "completed"
    assert progress
    assert progress[-1].state == "completed"
    assert progress[-1].received == len(PAYLOAD)


def test_redirects_are_logged_without_leaking_signed_urls(tmp_path: Path, server: str) -> None:
    from mediagrab.diagnostics import configure_logging, read_diagnostics, shutdown_logging

    log_path = tmp_path / "diagnostics.jsonl"
    url = f"{server}/redirect?token=source-secret"
    try:
        configure_logging("INFO", log_path)
        result = DownloadTask(url, tmp_path / "downloads").run()
        assert result.read_bytes() == PAYLOAD
        records = read_diagnostics(log_path)
        assert "download_redirected" in records
        assert "127.0.0.1" in records
        assert "source-secret" not in records
        assert "target-secret" not in records
    finally:
        shutdown_logging()


def test_killed_process_leaves_a_resumable_partial(tmp_path: Path, server: str) -> None:
    url = f"{server}/payload.bin"
    destination = tmp_path / "downloads"
    script = """
import sys
import time
import urllib.request
from mediagrab.downloader import DownloadTask

payload = (b"MediaGrab test payload" + bytes([92, 110])) * 4096

class Response:
    status = 200
    headers = {"Content-Length": str(len(payload)), "ETag": '"payload-v1"'}

    def __init__(self):
        self.offset = 0

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, size):
        if self.offset:
            time.sleep(60)
            return b""
        chunk = payload[:size]
        self.offset = len(chunk)
        return chunk

urllib.request.urlopen = lambda *_args, **_kwargs: Response()
DownloadTask(sys.argv[1], sys.argv[2], chunk_size=16384).run()
"""
    process = subprocess.Popen(
        [sys.executable, "-c", script, url, str(destination)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    partial = destination / "payload.bin.part"
    metadata = partial.with_name(partial.name + ".json")
    deadline = time.monotonic() + 30
    try:
        while time.monotonic() < deadline:
            if partial.exists() and partial.stat().st_size >= 8192 and metadata.exists():
                break
            if process.poll() is not None:
                stdout, stderr = process.communicate(timeout=5)
                pytest.fail(
                    "Child download exited before creating a resumable partial "
                    f"(exit {process.returncode}). stdout={stdout.decode(errors='replace')} "
                    f"stderr={stderr.decode(errors='replace')}"
                )
            time.sleep(0.02)
        else:
            pytest.fail("Child download did not create a partial file in time.")
        process.kill()
        process.wait(timeout=5)
        saved_size = partial.stat().st_size
        assert 0 < saved_size < len(PAYLOAD)
        assert metadata.exists()

        result = DownloadTask(url, destination, chunk_size=4096).run()
        assert result.read_bytes() == PAYLOAD
        assert not partial.exists()
        assert not metadata.exists()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)



def test_http_error_is_classified_as_a_source_failure(tmp_path: Path, server: str) -> None:
    task = DownloadTask(f"{server}/missing", tmp_path)
    with pytest.raises(DownloadSourceError, match="HTTP error 404"):
        task.run()
    assert task.state == "failed"


def test_existing_destination_is_preserved_and_download_gets_unique_name(tmp_path: Path, server: str) -> None:
    existing = tmp_path / "payload.bin"
    existing.write_bytes(b"keep me")
    task = DownloadTask(f"{server}/payload.bin", tmp_path)

    result = task.run()

    assert result.name == "payload (1).bin"
    assert existing.read_bytes() == b"keep me"
    assert result.read_bytes() == PAYLOAD



def test_cancel_before_start_does_not_create_destination(tmp_path: Path) -> None:
    destination = tmp_path / "not-created"
    task = DownloadTask("https://example.test/file.bin", destination)
    task.cancel()

    with pytest.raises(DownloadError, match="cancelled before start"):
        task.run()

    assert task.state == "cancelled"
    assert not destination.exists()



def test_resumes_existing_partial_file(tmp_path: Path, server: str) -> None:
    import hashlib
    import json

    url = f"{server}/payload.bin"
    partial = tmp_path / "payload.bin.part"
    offset = len(PAYLOAD) // 3
    partial.write_bytes(PAYLOAD[:offset])
    partial.with_name(f"{partial.name}.json").write_text(json.dumps({
        "url_sha256": hashlib.sha256(url.encode()).hexdigest(),
        "etag": '"payload-v1"',
        "last_modified": None,
    }), encoding="utf-8")

    task = DownloadTask(url, tmp_path, chunk_size=2048)
    result = task.run()

    assert result.read_bytes() == PAYLOAD
    assert task.state == "completed"
    assert not partial.exists()



def test_download_continues_across_bounded_range_responses(tmp_path: Path) -> None:
    requests = []

    class BoundedRangeHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            range_header = self.headers.get("Range")
            requests.append(range_header)
            if not range_header:
                self.send_response(200)
                self.send_header("ETag", '"payload-v1"')
                self.send_header("Content-Length", str(len(PAYLOAD)))
                self.end_headers()
                self.wfile.write(PAYLOAD)
                return

            offset = int(range_header.removeprefix("bytes=").split("-", 1)[0])
            if offset >= len(PAYLOAD):
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(PAYLOAD)}")
                self.end_headers()
                return

            end = min(offset + 1023, len(PAYLOAD) - 1)
            body = PAYLOAD[offset:end + 1]
            self.send_response(206)
            self.send_header("ETag", '"payload-v1"')
            self.send_header("Content-Range", f"bytes {offset}-{end}/{len(PAYLOAD)}")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), BoundedRangeHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{httpd.server_port}/payload.bin"
        partial = tmp_path / "payload.bin.part"
        offset = 19
        partial.write_bytes(PAYLOAD[:offset])
        import hashlib
        import json
        partial.with_name(f"{partial.name}.json").write_text(json.dumps({
            "url_sha256": hashlib.sha256(url.encode()).hexdigest(),
            "etag": '"payload-v1"',
            "last_modified": None,
        }), encoding="utf-8")

        result = DownloadTask(url, tmp_path, chunk_size=257).run()

        assert result.read_bytes() == PAYLOAD
        assert len(requests) > 1
        assert requests[0] == f"bytes={offset}-"
        assert requests[1] == f"bytes={offset + 1024}-"
        assert not partial.exists()
    finally:
        httpd.shutdown()
        thread.join(timeout=2)
        httpd.server_close()

def test_server_ignoring_range_restarts_without_duplicate_bytes(tmp_path: Path) -> None:
    class IgnoreRangeHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Length", str(len(PAYLOAD)))
            self.end_headers()
            self.wfile.write(PAYLOAD)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), IgnoreRangeHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        partial = tmp_path / "payload.bin.part"
        partial.write_bytes(b"old partial data")
        task = DownloadTask(f"http://127.0.0.1:{httpd.server_port}/payload.bin", tmp_path)
        result = task.run()
        assert result.read_bytes() == PAYLOAD
    finally:
        httpd.shutdown()
        thread.join(timeout=2)
        httpd.server_close()

def test_rejects_inconsistent_content_range_on_resume(tmp_path: Path) -> None:
    class BadRangeHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(206)
            self.send_header("Content-Range", f"bytes 0-{len(PAYLOAD) - 2}/{len(PAYLOAD)}")
            self.send_header("Content-Length", str(len(PAYLOAD) - 1))
            self.end_headers()
            self.wfile.write(PAYLOAD[1:])

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), BadRangeHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        import hashlib
        import json

        partial = tmp_path / "payload.bin.part"
        partial.write_bytes(PAYLOAD[:10])
        url = f"http://127.0.0.1:{httpd.server_port}/payload.bin"
        partial.with_name(f"{partial.name}.json").write_text(json.dumps({
            "url_sha256": hashlib.sha256(url.encode()).hexdigest(),
            "etag": '"payload-v1"',
            "last_modified": None,
        }), encoding="utf-8")
        task = DownloadTask(url, tmp_path)

        with pytest.raises(DownloadError, match="Content-Range for resume"):
            task.run()

        assert partial.read_bytes() == PAYLOAD[:10]
        assert not (tmp_path / "payload.bin").exists()
    finally:
        httpd.shutdown()
        thread.join(timeout=2)
        httpd.server_close()

def test_finalizes_partial_when_server_reports_range_already_complete(tmp_path: Path) -> None:
    class CompleteRangeHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{len(PAYLOAD)}")
            self.end_headers()

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), CompleteRangeHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        import hashlib
        import json

        partial = tmp_path / "payload.bin.part"
        partial.write_bytes(PAYLOAD)
        url = f"http://127.0.0.1:{httpd.server_port}/payload.bin"
        partial.with_name(f"{partial.name}.json").write_text(json.dumps({
            "url_sha256": hashlib.sha256(url.encode()).hexdigest(),
            "etag": '"payload-v1"',
            "last_modified": None,
        }), encoding="utf-8")
        task = DownloadTask(url, tmp_path)

        result = task.run()

        assert result.read_bytes() == PAYLOAD
        assert task.state == "completed"
        assert not partial.exists()
    finally:
        httpd.shutdown()
        thread.join(timeout=2)
        httpd.server_close()


def test_does_not_finalize_partial_when_416_total_does_not_match(tmp_path: Path) -> None:
    class IncompleteRangeHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{len(PAYLOAD)}")
            self.end_headers()

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), IncompleteRangeHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        partial = tmp_path / "payload.bin.part"
        partial.write_bytes(PAYLOAD[:-1])
        task = DownloadTask(f"http://127.0.0.1:{httpd.server_port}/payload.bin", tmp_path)

        with pytest.raises(DownloadError, match="HTTP error 416"):
            task.run()

        assert partial.read_bytes() == PAYLOAD[:-1]
        assert not (tmp_path / "payload.bin").exists()
        assert task.state == "failed"
    finally:
        httpd.shutdown()
        thread.join(timeout=2)
        httpd.server_close()



def test_resume_sends_if_range_from_saved_etag(tmp_path: Path) -> None:
    import hashlib
    import json

    observed = {}

    class ValidatorHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            observed["range"] = self.headers.get("Range")
            observed["if_range"] = self.headers.get("If-Range")
            offset = int(self.headers.get("Range", "bytes=0-").removeprefix("bytes=").split("-", 1)[0])
            body = PAYLOAD[offset:]
            self.send_response(206)
            self.send_header("ETag", '"payload-v1"')
            self.send_header("Content-Range", f"bytes {offset}-{len(PAYLOAD) - 1}/{len(PAYLOAD)}")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), ValidatorHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{httpd.server_port}/payload.bin"
        partial = tmp_path / "payload.bin.part"
        offset = 37
        partial.write_bytes(PAYLOAD[:offset])
        metadata = partial.with_name(f"{partial.name}.json")
        metadata.write_text(json.dumps({
            "url_sha256": hashlib.sha256(url.encode()).hexdigest(),
            "etag": '"payload-v1"',
            "last_modified": None,
        }), encoding="utf-8")

        result = DownloadTask(url, tmp_path).run()

        assert observed["range"] == f"bytes={offset}-"
        assert observed["if_range"] == '"payload-v1"'
        assert result.read_bytes() == PAYLOAD
        assert not metadata.exists()
    finally:
        httpd.shutdown()
        thread.join(timeout=2)
        httpd.server_close()


def test_does_not_resume_partial_for_different_url(tmp_path: Path) -> None:
    import hashlib
    import json

    observed = {}

    class FreshResponseHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            observed["range"] = self.headers.get("Range")
            self.send_response(200)
            self.send_header("Content-Length", str(len(PAYLOAD)))
            self.end_headers()
            self.wfile.write(PAYLOAD)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), FreshResponseHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{httpd.server_port}/payload.bin"
        partial = tmp_path / "payload.bin.part"
        partial.write_bytes(b"stale bytes")
        partial.with_name(f"{partial.name}.json").write_text(json.dumps({
            "url_sha256": hashlib.sha256(b"http://different.example/payload.bin").hexdigest(),
            "etag": '"old-version"',
            "last_modified": None,
        }), encoding="utf-8")

        result = DownloadTask(url, tmp_path).run()

        assert observed["range"] is None
        assert result.read_bytes() == PAYLOAD
    finally:
        httpd.shutdown()
        thread.join(timeout=2)
        httpd.server_close()


def test_legacy_partial_without_validator_restarts_from_zero(tmp_path: Path) -> None:
    observed = {}

    class NoValidatorHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            observed["range"] = self.headers.get("Range")
            self.send_response(200)
            self.send_header("Content-Length", str(len(PAYLOAD)))
            self.end_headers()
            self.wfile.write(PAYLOAD)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), NoValidatorHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        partial = tmp_path / "payload.bin.part"
        partial.write_bytes(b"unvalidated old bytes")
        url = f"http://127.0.0.1:{httpd.server_port}/payload.bin"

        result = DownloadTask(url, tmp_path).run()

        assert observed["range"] is None
        assert result.read_bytes() == PAYLOAD
    finally:
        httpd.shutdown()
        thread.join(timeout=2)
        httpd.server_close()


def test_rejects_partial_response_without_requested_range(tmp_path: Path) -> None:
    class UnsolicitedPartialHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            body = PAYLOAD[:128]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes 0-{len(body) - 1}/{len(PAYLOAD)}")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), UnsolicitedPartialHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        task = DownloadTask(
            f"http://127.0.0.1:{httpd.server_port}/payload.bin", tmp_path
        )

        with pytest.raises(DownloadError, match="HTTP 206 without a requested byte range"):
            task.run()

        assert not (tmp_path / "payload.bin").exists()
        assert task.state == "failed"
    finally:
        httpd.shutdown()
        thread.join(timeout=2)
        httpd.server_close()


def test_rejects_invalid_content_length(tmp_path: Path) -> None:
    class InvalidLengthHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Length", "not-a-number")
            self.end_headers()
            self.wfile.write(PAYLOAD)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), InvalidLengthHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        task = DownloadTask(
            f"http://127.0.0.1:{httpd.server_port}/payload.bin", tmp_path
        )

        with pytest.raises(DownloadError, match="invalid Content-Length"):
            task.run()

        assert not (tmp_path / "payload.bin").exists()
        assert task.state == "failed"
    finally:
        httpd.shutdown()
        thread.join(timeout=2)
        httpd.server_close()


def test_rejects_nonpositive_timeout(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="timeout must be positive"):
        DownloadTask("https://example.test/file.bin", tmp_path, timeout=0)


def test_rejects_changed_total_between_range_segments(tmp_path: Path) -> None:
    import hashlib
    import json

    requests = 0

    class ChangingTotalHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            nonlocal requests
            requests += 1
            offset = int(
                self.headers.get("Range", "bytes=0-")
                .removeprefix("bytes=")
                .split("-", 1)[0]
            )
            if requests == 1:
                end = offset + 15
                total = len(PAYLOAD)
            else:
                end = min(offset + 15, len(PAYLOAD) - 1)
                total = len(PAYLOAD) + 1
            body = PAYLOAD[offset:end + 1]
            self.send_response(206)
            self.send_header("ETag", '"payload-v1"')
            self.send_header("Content-Range", f"bytes {offset}-{end}/{total}")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), ChangingTotalHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{httpd.server_port}/payload.bin"
        partial = tmp_path / "payload.bin.part"
        partial.write_bytes(PAYLOAD[:8])
        partial.with_name(f"{partial.name}.json").write_text(json.dumps({
            "url_sha256": hashlib.sha256(url.encode()).hexdigest(),
            "etag": '"payload-v1"',
            "last_modified": None,
        }), encoding="utf-8")

        with pytest.raises(DownloadError, match="inconsistent Content-Range"):
            DownloadTask(url, tmp_path).run()

        assert not (tmp_path / "payload.bin").exists()
        assert partial.read_bytes() == PAYLOAD[:24]
    finally:
        httpd.shutdown()
        thread.join(timeout=2)
        httpd.server_close()



def test_http_protocol_errors_mark_task_failed(tmp_path: Path, monkeypatch) -> None:
    def broken_response(*_args, **_kwargs):
        raise http.client.IncompleteRead(b"partial", 10)

    monkeypatch.setattr("mediagrab.downloader.urllib.request.urlopen", broken_response)
    task = DownloadTask("https://example.test/file.bin", tmp_path)

    with pytest.raises(DownloadError, match="HTTP protocol error"):
        task.run()

    assert task.state == "failed"


def test_unique_filename_skips_existing_output_and_partial(tmp_path: Path) -> None:
    from mediagrab.downloader import unique_output_path

    (tmp_path / "archive.zip").write_bytes(b"existing")
    (tmp_path / "archive (1).zip.part").write_bytes(b"partial")
    assert unique_output_path(tmp_path, "archive.zip").name == "archive (2).zip"


def test_pause_preserves_partial_and_new_task_resumes(tmp_path: Path) -> None:
    import hashlib
    import json

    class SlowRangeHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            offset = 0
            range_header = self.headers.get("Range")
            if range_header:
                offset = int(range_header.removeprefix("bytes=").split("-", 1)[0])
                body = PAYLOAD[offset:]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {offset}-{len(PAYLOAD) - 1}/{len(PAYLOAD)}")
            else:
                body = PAYLOAD
                self.send_response(200)
            self.send_header("ETag", '"payload-v1"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            for start in range(0, len(body), 512):
                try:
                    self.wfile.write(body[start:start + 512])
                    self.wfile.flush()
                    threading.Event().wait(0.002)
                except (BrokenPipeError, ConnectionResetError):
                    break

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), SlowRangeHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        from mediagrab.downloader import DownloadPaused

        url = f"http://127.0.0.1:{httpd.server_port}/payload.bin"
        task = DownloadTask(url, tmp_path, chunk_size=512, timeout=2)
        paused = False

        def pause_after_first_chunk(progress) -> None:
            nonlocal paused
            if not paused and progress.state == "downloading":
                paused = True
                task.pause()

        with pytest.raises(DownloadPaused, match="Download paused"):
            task.run(pause_after_first_chunk)

        partial = tmp_path / "payload.bin.part"
        metadata = partial.with_name(partial.name + ".json")
        assert task.state == "paused"
        assert partial.exists() and 0 < partial.stat().st_size < len(PAYLOAD)
        assert json.loads(metadata.read_text(encoding="utf-8"))["url_sha256"] == hashlib.sha256(url.encode()).hexdigest()

        result = DownloadTask(url, tmp_path, chunk_size=512).run()
        assert result.read_bytes() == PAYLOAD
        assert not partial.exists()
        assert not metadata.exists()
    finally:
        httpd.shutdown()
        thread.join(timeout=2)
        httpd.server_close()


@pytest.mark.parametrize("url", ["https://user:secret@example.test/file.bin", "https://[malformed/file.bin", "https:///missing-host.bin"])
def test_rejects_malformed_or_credentialed_urls(tmp_path: Path, url: str) -> None:
    with pytest.raises(ValueError, match="valid HTTP|embedded credentials"):
        DownloadTask(url, tmp_path)

def test_progress_callbacks_are_throttled_and_completion_is_always_reported(
    tmp_path: Path, monkeypatch
) -> None:
    from types import SimpleNamespace

    from mediagrab.downloader import PROGRESS_UPDATE_INTERVAL

    payload = b"x" * 1000
    clock = [0.0]

    class ChunkedResponse:
        status = 200
        headers = {"Content-Length": str(len(payload))}

        def __init__(self) -> None:
            self.offset = 0

        def __enter__(self):
            return self

        def __exit__(self, *_args: object) -> bool:
            return False

        def read(self, size: int) -> bytes:
            clock[0] += 0.01
            chunk = payload[self.offset : self.offset + size]
            self.offset += len(chunk)
            return chunk

    monkeypatch.setattr(
        "mediagrab.downloader.urllib.request.urlopen",
        lambda *_args, **_kwargs: ChunkedResponse(),
    )
    monkeypatch.setattr(
        "mediagrab.downloader.time", SimpleNamespace(monotonic=lambda: clock[0])
    )

    progress = []
    task = DownloadTask("https://example.test/payload.bin", tmp_path, chunk_size=10)
    result = task.run(progress.append)

    intermediate = [item for item in progress if item.state == "downloading"]
    assert PROGRESS_UPDATE_INTERVAL == 0.15
    assert 5 <= len(intermediate) <= 8
    assert intermediate[0].received == 10
    assert progress[-1].state == "completed"
    assert progress[-1].received == len(payload)
    assert progress[-1].total == len(payload)
    assert result.read_bytes() == payload



def test_download_rate_limit_throttles_transfer(server: str, tmp_path: Path) -> None:
    rate = 16 * 1024
    started = time.monotonic()
    path = DownloadTask(
        f"{server}/payload.bin", tmp_path, max_bytes_per_second=rate
    ).run()
    duration = time.monotonic() - started
    assert path.read_bytes() == PAYLOAD
    assert duration >= len(PAYLOAD) / rate * 0.8


def test_download_rate_limit_rejects_invalid_values(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="max_bytes_per_second"):
        DownloadTask("https://example.test/a.bin", tmp_path, max_bytes_per_second=-1)


def test_supplied_filename_is_sanitized_and_used(tmp_path: Path, server: str) -> None:
    from mediagrab.downloader import safe_output_filename
    assert safe_output_filename("../evil/name") == "evilname"
    path = DownloadTask(
        f"{server}/payload.bin", tmp_path,
        filename="My Video:v2",
    ).run()
    assert path.name == "My Video:v2.bin"


def test_supplied_filename_extension_overrides_url_extension(tmp_path: Path, server: str) -> None:
    path = DownloadTask(
        f"{server}/payload.bin", tmp_path,
        filename="actual-video.mkv",
    ).run()
    assert path.name == "actual-video.mkv"


def test_multi_connection_download_assembles_valid_file(server: str, tmp_path: Path) -> None:
    path = DownloadTask(
        f"{server}/payload.bin", tmp_path, connections=4
    ).run()
    assert path.read_bytes() == PAYLOAD
    assert not list(tmp_path.glob("*.seg*"))


def test_connection_count_is_validated(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="connections"):
        DownloadTask("https://example.test/a", tmp_path, connections=0)


def test_multi_connection_falls_back_when_ranges_unsupported(server: str, tmp_path: Path) -> None:
    path = DownloadTask(
        f"{server}/norange/payload.bin", tmp_path, connections=4
    ).run()
    assert path.read_bytes() == PAYLOAD


def test_mirror_resumes_partial_validated_by_previous_source(tmp_path: Path) -> None:
    """A failover mirror can continue a partial validated by the primary URL."""
    import hashlib
    import json

    requests: list[str | None] = []

    class MirrorHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            range_header = self.headers.get("Range")
            if self.headers.get("If-Range") != '"payload-v1"':
                self.send_error(412)
                return
            requests.append(range_header)
            if not range_header:
                self.send_response(200)
                self.send_header("ETag", '"payload-v1"')
                self.send_header("Content-Length", str(len(PAYLOAD)))
                self.end_headers()
                self.wfile.write(PAYLOAD)
                return
            offset = int(range_header.removeprefix("bytes=").split("-", 1)[0])
            body = PAYLOAD[offset:]
            self.send_response(206)
            self.send_header("ETag", '"payload-v1"')
            self.send_header("Content-Range", f"bytes {offset}-{len(PAYLOAD) - 1}/{len(PAYLOAD)}")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), MirrorHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        primary = "https://primary.example.invalid/payload.bin"
        mirror = f"http://127.0.0.1:{httpd.server_port}/payload.bin"
        offset = 37
        partial = tmp_path / "payload.bin.part"
        partial.write_bytes(PAYLOAD[:offset])
        partial.with_name(f"{partial.name}.json").write_text(json.dumps({
            "url_sha256": hashlib.sha256(primary.encode()).hexdigest(),
            "etag": '"payload-v1"',
            "last_modified": None,
        }), encoding="utf-8")

        result = DownloadTask(
            mirror, tmp_path, chunk_size=2048, resume_urls=(primary,)
        ).run()

        assert result.read_bytes() == PAYLOAD
        assert requests and requests[0] == f"bytes={offset}-"
        assert not partial.exists()
    finally:
        httpd.shutdown()
        thread.join(timeout=2)
        httpd.server_close()


def test_segmented_download_resumes_partial_segment(tmp_path: Path) -> None:
    """A partial .segN file is continued from its byte offset, not restarted."""
    ranges_seen: list[str] = []

    class SegmentHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            header = self.headers.get("Range", "")
            ranges_seen.append(header)
            if header.startswith("bytes="):
                start, _, end = header.removeprefix("bytes=").partition("-")
                first = int(start)
                last = int(end) if end else len(PAYLOAD) - 1
                body = PAYLOAD[first:last + 1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {first}-{last}/{len(PAYLOAD)}")
            else:
                body = PAYLOAD
                self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("ETag", '"segment-payload-v1"')
            self.end_headers()
            try:
                self.wfile.write(body)
            except BrokenPipeError:
                pass

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), SegmentHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{httpd.server_port}/payload.bin"
        partial = tmp_path / "payload.bin.part"
        import hashlib
        import json

        first_segment = partial.with_name("payload.bin.part.seg00000")
        resumed_bytes = 128
        first_segment.write_bytes(PAYLOAD[:resumed_bytes])
        segment_size = 16 * 1024
        ranges = [
            [offset, min(offset + segment_size, len(PAYLOAD)) - 1]
            for offset in range(0, len(PAYLOAD), segment_size)
        ]
        partial.with_name(f"{partial.name}.segments.json").write_text(
            json.dumps({
                "version": 2,
                "url_sha256": hashlib.sha256(url.encode()).hexdigest(),
                "total": len(PAYLOAD),
                "etag": '"segment-payload-v1"',
                "last_modified": None,
                "ranges": ranges,
            }),
            encoding="utf-8",
        )

        result = DownloadTask(url, tmp_path, connections=2, chunk_size=4096).run()

        assert result.read_bytes() == PAYLOAD
        assert any(
            item.startswith(f"bytes={resumed_bytes}-")
            for item in ranges_seen
        ), ranges_seen
        assert not first_segment.exists()
        ranged_requests = [item for item in ranges_seen if item != "bytes=0-0"]
        assert len(ranged_requests) > 2, ranged_requests
    finally:
        httpd.shutdown()
        thread.join(timeout=2)
        httpd.server_close()


def test_segmented_download_discards_orphaned_segments(server: str, tmp_path: Path) -> None:
    """Segment bytes without a matching manifest must never be reused."""
    orphan = tmp_path / "payload.bin.part.seg00000"
    orphan.write_bytes(b"X" * (16 * 1024))

    result = DownloadTask(
        f"{server}/payload.bin", tmp_path, connections=4, chunk_size=4096
    ).run()

    assert result.read_bytes() == PAYLOAD
    assert not orphan.exists()
    assert not (tmp_path / "payload.bin.part.segments.json").exists()



def test_segmented_resume_uses_explicit_v3_segment_paths(
    tmp_path: Path,
) -> None:
    import hashlib
    import json

    payload = b"stable-v3-segment-path-" * 21000
    chunk = (len(payload) + 2) // 3
    ranges = [
        [0, chunk - 1],
        [chunk, chunk * 2 - 1],
        [chunk * 2, len(payload) - 1],
    ]
    names = [
        "payload.bin.part.seg00000",
        "payload.bin.part.seg00009",
        "payload.bin.part.seg00002",
    ]
    requested: list[str] = []

    class V3ResumeHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            header = self.headers.get("Range", "")
            requested.append(header)
            first, _, last_text = header.removeprefix("bytes=").partition("-")
            start = int(first)
            end = min(int(last_text), len(payload) - 1)
            body = payload[start : end + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("ETag", '"v3-resume-layout"')
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), V3ResumeHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/payload.bin"
        partial = tmp_path / "payload.bin.part"
        (tmp_path / names[0]).write_bytes(payload[:123])
        (tmp_path / names[1]).write_bytes(payload[ranges[1][0] : ranges[1][1] + 1])
        (tmp_path / names[2]).write_bytes(payload[ranges[2][0] : ranges[2][0] + 77])
        (tmp_path / "payload.bin.part.segments.json").write_text(
            json.dumps({
                "version": 3,
                "url_sha256": hashlib.sha256(url.encode()).hexdigest(),
                "total": len(payload),
                "etag": '"v3-resume-layout"',
                "last_modified": None,
                "ranges": ranges,
                "segments": names,
            }),
            encoding="utf-8",
        )

        result = DownloadTask(url, tmp_path, connections=2, chunk_size=8192).run()

        assert result.read_bytes() == payload
        assert f"bytes=123-{ranges[0][1]}" in requested
        assert f"bytes={ranges[2][0] + 77}-{ranges[2][1]}" in requested
        assert not list(tmp_path.glob("*.seg*"))
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()



def test_range_scheduler_prioritizes_largest_remaining_bytes(
    tmp_path: Path,
) -> None:
    from mediagrab.downloader import _prioritize_range_jobs

    small = tmp_path / "small.seg"
    large = tmp_path / "large.seg"
    resumed = tmp_path / "resumed.seg"
    small.write_bytes(b"x" * 10)
    large.write_bytes(b"x" * 5)
    resumed.write_bytes(b"x" * 70)

    jobs = [
        (0, 99, small),
        (100, 199, large),
        (200, 299, resumed),
    ]

    ordered = _prioritize_range_jobs(jobs)

    assert [path for _, _, path in ordered] == [large, small, resumed]
    assert _prioritize_range_jobs(ordered) == ordered


def test_range_scheduler_uses_lowest_offset_as_stable_tiebreaker(
    tmp_path: Path,
) -> None:
    from mediagrab.downloader import _prioritize_range_jobs

    later = tmp_path / "later.seg"
    earlier = tmp_path / "earlier.seg"
    jobs = [(100, 199, later), (0, 99, earlier)]

    assert [path for _, _, path in _prioritize_range_jobs(jobs)] == [earlier, later]


def test_segmented_download_falls_back_when_representation_changes(tmp_path: Path) -> None:
    changed_payload = bytes((value + 1) % 256 for value in PAYLOAD)

    class ChangingRepresentationHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            header = self.headers.get("Range", "")
            if header == "bytes=0-0":
                body = PAYLOAD[:1]
                self.send_response(206)
                self.send_header("ETag", '"version-one"')
                self.send_header("Content-Range", f"bytes 0-0/{len(PAYLOAD)}")
            elif header.startswith("bytes="):
                first, last = map(int, header.removeprefix("bytes=").split("-", 1))
                body = changed_payload[first:last + 1]
                self.send_response(206)
                self.send_header("ETag", '"version-two"')
                self.send_header("Content-Range", f"bytes {first}-{last}/{len(changed_payload)}")
            else:
                # A validator change must discard segmented chunks and restart
                # from one complete response, never assemble mixed versions.
                body = changed_payload
                self.send_response(200)
                self.send_header("ETag", '"version-two"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), ChangingRepresentationHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        task = DownloadTask(
            f"http://127.0.0.1:{httpd.server_port}/payload.bin",
            tmp_path,
            connections=2,
        )
        result = task.run()
        assert result.read_bytes() == changed_payload
        assert not (tmp_path / "payload.bin.part.segments.json").exists()
        assert not list(tmp_path.glob("*.seg*"))
    finally:
        httpd.shutdown()
        thread.join(timeout=2)
        httpd.server_close()


def test_segmented_resume_keeps_saved_layout_when_connection_count_changes(
    tmp_path: Path,
) -> None:
    import hashlib
    import json

    payload = b"range-resume-" * 80000
    ranges_seen: list[str] = []

    class ResumeLayoutHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            header = self.headers.get("Range", "")
            ranges_seen.append(header)
            if not header.startswith("bytes="):
                self.send_response(200)
                body = payload
            else:
                first, _, last_text = header.removeprefix("bytes=").partition("-")
                start = int(first)
                end = min(int(last_text), len(payload) - 1) if last_text else len(payload) - 1
                body = payload[start:end + 1]
                self.send_response(206)
                self.send_header(
                    "Content-Range", f"bytes {start}-{end}/{len(payload)}"
                )
            self.send_header("Content-Length", str(len(body)))
            self.send_header("ETag", '"resume-layout-v1"')
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), ResumeLayoutHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{httpd.server_port}/large.bin"
        partial = tmp_path / "large.bin.part"
        original_chunk_size = 128 * 1024
        original_ranges = [
            [offset, min(offset + original_chunk_size, len(payload)) - 1]
            for offset in range(0, len(payload), original_chunk_size)
        ]
        resumed_bytes = 123
        partial.with_name(f"{partial.name}.seg00000").write_bytes(
            payload[:resumed_bytes]
        )
        partial.with_name(f"{partial.name}.segments.json").write_text(
            json.dumps({
                "version": 2,
                "url_sha256": hashlib.sha256(url.encode()).hexdigest(),
                "total": len(payload),
                "etag": '"resume-layout-v1"',
                "last_modified": None,
                "ranges": original_ranges,
            }),
            encoding="utf-8",
        )

        result = DownloadTask(url, tmp_path, connections=4, chunk_size=8192).run()

        assert result.read_bytes() == payload
        assert f"bytes={resumed_bytes}-{original_ranges[0][1]}" in ranges_seen
        assert not list(tmp_path.glob("*.seg*"))
    finally:
        httpd.shutdown()
        thread.join(timeout=2)
        httpd.server_close()


def test_segmented_download_retries_from_last_written_byte_after_truncated_response(
    tmp_path: Path,
) -> None:
    payload = b"interrupted-range-" * 60000
    first_attempt = True
    requested_ranges: list[str] = []

    class TruncatedRangeHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            nonlocal first_attempt
            header = self.headers.get("Range", "")
            if header == "bytes=0-0":
                body = payload[:1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes 0-0/{len(payload)}")
                self.send_header("Content-Length", "1")
                self.send_header("ETag", '"truncated-payload-v1"')
                self.end_headers()
                self.wfile.write(body)
                return

            requested_ranges.append(header)
            first, _, last_text = header.removeprefix("bytes=").partition("-")
            start = int(first)
            end = min(int(last_text), len(payload) - 1)
            body = payload[start:end + 1]
            self.send_response(206)
            self.send_header(
                "Content-Range", f"bytes {start}-{end}/{len(payload)}"
            )
            self.send_header("Content-Length", str(len(body)))
            self.send_header("ETag", '"truncated-payload-v1"')
            self.end_headers()

            if start == 0 and first_attempt:
                first_attempt = False
                self.wfile.write(body[:8192])
                self.wfile.flush()
                self.close_connection = True
                return
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), TruncatedRangeHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        task = DownloadTask(
            f"http://127.0.0.1:{httpd.server_port}/large.bin",
            tmp_path,
            connections=2,
            chunk_size=8192,
        )
        result = task.run()

        assert result.read_bytes() == payload
        assert "bytes=8192-134999" in requested_ranges
    finally:
        httpd.shutdown()
        thread.join(timeout=2)
        httpd.server_close()



def test_segmented_rate_limit_excludes_bytes_already_resumed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from mediagrab.downloader import _TransferRate

    total = 128 * 1024
    resumed = 64 * 1024
    payload = b"x" * total
    target = tmp_path / "payload.seg00000"
    target.write_bytes(payload[:resumed])

    class Response:
        status = 206
        headers = {
            "Content-Range": f"bytes {resumed}-{total - 1}/{total}",
            "Content-Length": str(total - resumed),
        }

        def __init__(self) -> None:
            self.offset = resumed

        def __enter__(self):
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def read(self, size: int) -> bytes:
            block = payload[self.offset : self.offset + size]
            self.offset += len(block)
            return block

    clock = [0.0]
    sleeps: list[float] = []

    def sleep(duration: float) -> None:
        sleeps.append(duration)
        clock[0] += duration

    task = DownloadTask("https://example.test/payload.bin", tmp_path)
    monkeypatch.setattr(task, "_open", lambda _request: Response())
    monkeypatch.setattr(
        "mediagrab.downloader.time",
        SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep),
    )

    errors: list[BaseException] = []
    task._download_range(
        0,
        total - 1,
        target,
        64 * 1024,
        {"bytes": resumed},
        threading.Lock(),
        errors,
        None,
        total,
        {"at": 0.0},
        _TransferRate(0.0, resumed),
        None,
        None,
    )

    assert errors == []
    assert target.read_bytes() == payload
    # Only the 64 KiB transferred in this attempt is charged to the rate cap.
    assert sum(sleeps) == pytest.approx(1.0)



def test_slow_nonfinal_range_recovery_beats_the_straggler_baseline() -> None:
    from scripts.benchmark_downloads import benchmark_case

    options = {
        "size_bytes": 4 * 1024 * 1024,
        "connections": 2,
        "latency_ms": 0,
        "repeats": 1,
        "final_range_delay_ms": 2500,
        "slow_range_offset": 0,
    }
    baseline = benchmark_case(**options, recover_slow_ranges=False)
    recovered = benchmark_case(**options, recover_slow_ranges=True)

    assert baseline["verified"] is True
    assert recovered["verified"] is True
    assert recovered["median_seconds"] < baseline["median_seconds"] - 0.5
    assert recovered["max_active_requests"] <= 2
    assert recovered["requests_per_run"] > baseline["requests_per_run"]


def test_repeated_slow_range_recovery_handles_two_sequential_stragglers() -> None:
    from scripts.benchmark_downloads import benchmark_case

    options = {
        "size_bytes": 4 * 1024 * 1024,
        "connections": 2,
        "latency_ms": 0,
        "repeats": 1,
        "final_range_delay_ms": 3000,
        # Both markers start in the first 512 KiB range. The first split
        # leaves the second marker in a child range, forcing another recovery.
        "slow_range_offsets": (0, 384 * 1024),
    }
    baseline = benchmark_case(**options, recover_slow_ranges=False)
    recovered = benchmark_case(**options, recover_slow_ranges=True)

    assert baseline["verified"] is True
    assert recovered["verified"] is True
    assert recovered["max_active_requests"] <= 2
    # Each recovery replaces one request with two non-overlapping child jobs.
    assert recovered["requests_per_run"] >= baseline["requests_per_run"] + 2
    assert recovered["median_seconds"] < baseline["median_seconds"] - 0.15


@pytest.mark.parametrize(
    ("status", "headers", "expected_calls", "expected_delays"),
    [
        (503, {"Retry-After": "2"}, 2, [0.25] * 8),
        (404, {}, 1, []),
    ],
)
def test_segmented_http_errors_use_transient_retry_policy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    headers: dict[str, str],
    expected_calls: int,
    expected_delays: list[float],
) -> None:
    from types import SimpleNamespace
    from urllib.error import HTTPError

    payload = b"r" * 16_384

    class Response:
        status = 206
        headers = {
            "Content-Range": f"bytes 0-{len(payload) - 1}/{len(payload)}",
            "Content-Length": str(len(payload)),
        }

        def __enter__(self):
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def read(self, _size: int) -> bytes:
            nonlocal payload
            block, payload = payload, b""
            return block

    calls = 0
    delays: list[float] = []

    def open_response(_request):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise HTTPError(
                "https://example.test/payload.bin",
                status,
                "test response",
                headers,
                None,
            )
        return Response()

    clock = [0.0]

    def fake_sleep(duration: float) -> None:
        delays.append(duration)
        clock[0] += duration

    task = DownloadTask("https://example.test/payload.bin", tmp_path)
    monkeypatch.setattr(task, "_open", open_response)
    monkeypatch.setattr(
        "mediagrab.downloader.time",
        SimpleNamespace(monotonic=lambda: clock[0], sleep=fake_sleep),
    )

    target = tmp_path / "payload.seg00000"
    errors: list[BaseException] = []
    progress = {"bytes": 0}
    task._download_range(
        0,
        len(payload) - 1,
        target,
        0,
        progress,
        threading.Lock(),
        errors,
        None,
        len(payload),
        {"at": 0.0},
        None,
        None,
        None,
    )

    assert calls == expected_calls
    assert delays == expected_delays
    if status == 503:
        assert errors == []
        assert progress["overloaded"] == 1
        assert target.read_bytes() == b"r" * 16_384
    else:
        assert len(errors) == 1
        assert isinstance(errors[0], HTTPError)



def test_segmented_download_falls_back_without_representation_validator(
    tmp_path: Path,
) -> None:
    import hashlib
    import json

    payload = b"no-validator-content-" * 13000
    requested_ranges: list[str] = []

    class NoValidatorHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            header = self.headers.get("Range", "")
            requested_ranges.append(header)
            if header == "bytes=0-0":
                start, end = 0, 0
                body = payload[:1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes 0-0/{len(payload)}")
            elif header.startswith("bytes="):
                first, _, last_text = header.removeprefix("bytes=").partition("-")
                start = int(first)
                end = min(int(last_text), len(payload) - 1)
                body = payload[start : end + 1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
            else:
                body = payload
                self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), NoValidatorHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{httpd.server_port}/large.bin"
        partial = tmp_path / "large.bin.part"
        partial.with_name(f"{partial.name}.seg00000").write_bytes(payload[:123])
        chunk_size = (len(payload) + 3) // 4
        ranges = [
            [start, min(start + chunk_size, len(payload)) - 1]
            for start in range(0, len(payload), chunk_size)
        ]
        partial.with_name(f"{partial.name}.segments.json").write_text(
            json.dumps({
                "version": 2,
                "url_sha256": hashlib.sha256(url.encode()).hexdigest(),
                "total": len(payload),
                "etag": None,
                "last_modified": None,
                "ranges": ranges,
            }),
            encoding="utf-8",
        )

        result = DownloadTask(url, tmp_path, connections=2).run()

        assert result.read_bytes() == payload
        assert "bytes=0-0" in requested_ranges
        assert "" in requested_ranges
        assert not any(header.startswith("bytes=123-") for header in requested_ranges)
        assert not list(tmp_path.glob("*.seg*"))
    finally:
        httpd.shutdown()
        thread.join(timeout=2)
        httpd.server_close()



def test_segmented_retry_after_wait_stops_promptly_when_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace
    from urllib.error import HTTPError

    task = DownloadTask("https://example.test/payload.bin", tmp_path, connections=2)
    calls = 0
    clock = [0.0]
    delays: list[float] = []

    def open_response(_request):
        nonlocal calls
        calls += 1
        raise HTTPError(
            "https://example.test/payload.bin",
            503,
            "temporarily unavailable",
            {"Retry-After": "20"},
            None,
        )

    def sleep(duration: float) -> None:
        delays.append(duration)
        clock[0] += duration
        task.cancel()

    monkeypatch.setattr(task, "_open", open_response)
    monkeypatch.setattr(
        "mediagrab.downloader.time",
        SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep),
    )

    errors: list[BaseException] = []
    task._download_range(
        0,
        1023,
        tmp_path / "payload.seg00000",
        0,
        {"bytes": 0},
        threading.Lock(),
        errors,
        None,
        1024,
        {"at": 0.0},
        None,
        None,
        None,
    )

    assert calls == 1
    assert delays == [0.25]
    assert len(errors) == 1
    assert isinstance(errors[0], DownloadError)
    assert str(errors[0]) == "Download cancelled"



def test_single_stream_retries_transient_http_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from urllib.error import HTTPError

    payload = b"retryable-single-stream" * 2048

    class Response:
        status = 200
        headers = {"Content-Length": str(len(payload))}

        def __init__(self) -> None:
            self.sent = False

        def __enter__(self):
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def read(self, _size: int) -> bytes:
            if self.sent:
                return b""
            self.sent = True
            return payload

    calls = 0

    def open_response(_request):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise HTTPError(
                "https://example.test/payload.bin",
                503,
                "temporarily unavailable",
                {"Retry-After": "0"},
                None,
            )
        return Response()

    task = DownloadTask("https://example.test/payload.bin", tmp_path)
    monkeypatch.setattr(task, "_open", open_response)

    result = task.run()

    assert calls == 2
    assert result.read_bytes() == payload
    assert task.state == "completed"



def test_single_stream_retry_backoff_preserves_cancelled_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace
    from urllib.error import HTTPError

    task = DownloadTask("https://example.test/payload.bin", tmp_path)
    calls = 0
    clock = [0.0]

    def open_response(_request):
        nonlocal calls
        calls += 1
        raise HTTPError(
            "https://example.test/payload.bin",
            503,
            "temporarily unavailable",
            {"Retry-After": "20"},
            None,
        )

    def sleep(duration: float) -> None:
        clock[0] += duration
        task.cancel()

    monkeypatch.setattr(task, "_open", open_response)
    monkeypatch.setattr(
        "mediagrab.downloader.time",
        SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep),
    )

    with pytest.raises(DownloadError, match="Download cancelled"):
        task.run()

    assert calls == 1
    assert task.state == "cancelled"


def test_segmented_socket_retry_backoff_stops_promptly_when_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    task = DownloadTask("https://example.test/payload.bin", tmp_path, connections=2)
    calls = 0
    clock = [0.0]
    delays: list[float] = []

    def open_response(_request):
        nonlocal calls
        calls += 1
        raise ConnectionResetError("connection reset")

    def sleep(duration: float) -> None:
        delays.append(duration)
        clock[0] += duration
        task.cancel()

    monkeypatch.setattr(task, "_open", open_response)
    monkeypatch.setattr(
        "mediagrab.downloader.time",
        SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep),
    )

    errors: list[BaseException] = []
    task._download_range(
        0,
        1023,
        tmp_path / "payload.seg00000",
        0,
        {"bytes": 0},
        threading.Lock(),
        errors,
        None,
        1024,
        {"at": 0.0},
        None,
        None,
        None,
    )

    assert calls == 1
    assert delays == [0.2]
    assert len(errors) == 1
    assert isinstance(errors[0], DownloadError)
    assert str(errors[0]) == "Download cancelled"


def test_range_probe_retries_transient_http_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from urllib.error import HTTPError

    class Response:
        status = 206
        headers = {
            "Content-Range": "bytes 0-0/65536",
            "ETag": '"probe-v1"',
        }

        def __enter__(self):
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    calls = 0

    def open_response(_request):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise HTTPError(
                "https://example.test/payload.bin",
                503,
                "temporarily unavailable",
                {"Retry-After": "0"},
                None,
            )
        return Response()

    task = DownloadTask(
        "https://example.test/payload.bin", tmp_path, connections=4
    )
    monkeypatch.setattr(task, "_open", open_response)

    assert task._probe_range_info() == (65536, '"probe-v1"', None)
    assert calls == 2



def test_single_stream_resumes_truncated_response_with_validator(tmp_path: Path) -> None:
    payload = b"single-stream-resume-" * 12000
    first_attempt = True
    requested_ranges: list[str] = []

    class TruncatedSingleStreamHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            nonlocal first_attempt
            header = self.headers.get("Range")
            if header:
                requested_ranges.append(header)
                start = int(header.removeprefix("bytes=").split("-", 1)[0])
                body = payload[start:]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{len(payload) - 1}/{len(payload)}")
            else:
                body = payload
                self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("ETag", '"single-stream-v1"')
            self.end_headers()
            if not header and first_attempt:
                first_attempt = False
                self.wfile.write(body[:8192])
                self.wfile.flush()
                self.close_connection = True
                return
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), TruncatedSingleStreamHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        task = DownloadTask(
            f"http://127.0.0.1:{httpd.server_port}/payload.bin",
            tmp_path,
            chunk_size=4096,
        )
        result = task.run()

        assert result.read_bytes() == payload
        assert requested_ranges == ["bytes=8192-"]
        assert task.state == "completed"
    finally:
        httpd.shutdown()
        thread.join(timeout=2)
        httpd.server_close()


def test_single_stream_restarts_after_truncation_without_validator(tmp_path: Path) -> None:
    payload = b"restart-without-validator-" * 6000
    first_attempt = True
    requested_ranges: list[str | None] = []

    class TruncatedUnvalidatedHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            nonlocal first_attempt
            header = self.headers.get("Range")
            requested_ranges.append(header)
            self.send_response(206 if header else 200)
            if header:
                start = int(header.removeprefix("bytes=").split("-", 1)[0])
                body = payload[start:]
                self.send_header("Content-Range", f"bytes {start}-{len(payload) - 1}/{len(payload)}")
            else:
                body = payload
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if not header and first_attempt:
                first_attempt = False
                self.wfile.write(body[:8192])
                self.wfile.flush()
                self.close_connection = True
                return
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), TruncatedUnvalidatedHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        task = DownloadTask(
            f"http://127.0.0.1:{httpd.server_port}/payload.bin",
            tmp_path,
            chunk_size=4096,
        )
        result = task.run()

        assert result.read_bytes() == payload
        assert requested_ranges == [None, None]
        assert task.state == "completed"
    finally:
        httpd.shutdown()
        thread.join(timeout=2)
        httpd.server_close()



def test_single_stream_rejects_changed_validator_on_resume(tmp_path: Path) -> None:
    payload = b"representation-change-" * 12000
    first_attempt = True

    class ChangedValidatorHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            nonlocal first_attempt
            header = self.headers.get("Range")
            if header:
                start = int(header.removeprefix("bytes=").split("-", 1)[0])
                body = payload[start:]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{len(payload) - 1}/{len(payload)}")
                self.send_header("ETag", '"version-two"')
            else:
                body = payload
                self.send_response(200)
                self.send_header("ETag", '"version-one"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if not header and first_attempt:
                first_attempt = False
                self.wfile.write(body[:8192])
                self.wfile.flush()
                self.close_connection = True
                return
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), ChangedValidatorHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        task = DownloadTask(
            f"http://127.0.0.1:{httpd.server_port}/payload.bin",
            tmp_path,
            chunk_size=4096,
        )

        with pytest.raises(DownloadError, match="validator changed"):
            task.run()

        assert task.state == "failed"
        assert (tmp_path / "payload.bin.part").stat().st_size == 8192
    finally:
        httpd.shutdown()
        thread.join(timeout=2)
        httpd.server_close()



def test_redirected_transfer_resumes_at_final_resource(tmp_path: Path) -> None:
    payload = b"redirected-resume-" * 12000
    first_attempt = True
    final_ranges: list[str] = []

    class RedirectResumeHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            nonlocal first_attempt
            if self.path == "/start":
                self.send_response(302)
                self.send_header("Location", "/cdn/payload.bin")
                self.end_headers()
                return

            range_header = self.headers.get("Range")
            if range_header:
                final_ranges.append(range_header)
                start = int(range_header.removeprefix("bytes=").split("-", 1)[0])
                body = payload[start:]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{len(payload) - 1}/{len(payload)}")
            else:
                body = payload
                self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("ETag", '"redirected-v1"')
            self.end_headers()
            if not range_header and first_attempt:
                first_attempt = False
                self.wfile.write(body[:8192])
                self.wfile.flush()
                self.close_connection = True
                return
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), RedirectResumeHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        task = DownloadTask(
            f"http://127.0.0.1:{httpd.server_port}/start",
            tmp_path,
            chunk_size=4096,
        )
        result = task.run()

        assert result.read_bytes() == payload
        assert final_ranges == ["bytes=8192-"]
        assert task.state == "completed"
    finally:
        httpd.shutdown()
        thread.join(timeout=2)
        httpd.server_close()


def test_mirror_can_resume_partial_from_previous_source(tmp_path: Path) -> None:
    import hashlib
    import json

    payload = b"mirror-resume-" * 12000
    primary_url = "https://primary.example.test/payload.bin"
    partial = tmp_path / "payload.bin.part"
    partial.write_bytes(payload[:8192])
    partial.with_name(partial.name + ".json").write_text(
        json.dumps({
            "url_sha256": hashlib.sha256(primary_url.encode()).hexdigest(),
            "etag": '"shared-object-v1"',
            "last_modified": None,
        }),
        encoding="utf-8",
    )
    requested_ranges: list[str] = []

    class MirrorHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            header = self.headers.get("Range")
            requested_ranges.append(header or "")
            assert self.headers.get("If-Range") == '"shared-object-v1"'
            start = int(header.removeprefix("bytes=").split("-", 1)[0])
            body = payload[start:]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(payload) - 1}/{len(payload)}")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("ETag", '"shared-object-v1"')
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), MirrorHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        mirror_url = f"http://127.0.0.1:{httpd.server_port}/payload.bin"
        task = DownloadTask(
            mirror_url,
            tmp_path,
            chunk_size=4096,
            resume_urls=(primary_url,),
        )
        result = task.run()

        assert result.read_bytes() == payload
        assert requested_ranges == ["bytes=8192-"]
        assert task.state == "completed"
    finally:
        httpd.shutdown()
        thread.join(timeout=2)
        httpd.server_close()



def test_resume_uses_last_modified_as_exact_validator(tmp_path: Path) -> None:
    import hashlib
    import json

    payload = b"last-modified-resume-" * 10000
    url = "https://origin.example.test/payload.bin"
    partial = tmp_path / "payload.bin.part"
    partial.write_bytes(payload[:4096])
    partial.with_name(partial.name + ".json").write_text(
        json.dumps({
            "url_sha256": hashlib.sha256(url.encode()).hexdigest(),
            "etag": 'W/"weak-v1"',
            "last_modified": "Sun, 06 Dec 2026 00:00:00 GMT",
        }),
        encoding="utf-8",
    )

    class LastModifiedHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            assert self.headers.get("Range") == "bytes=4096-"
            assert self.headers.get("If-Range") == "Sun, 06 Dec 2026 00:00:00 GMT"
            start = 4096
            body = payload[start:]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(payload) - 1}/{len(payload)}")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("ETag", 'W/"weak-v1"')
            self.send_header("Last-Modified", "Sun, 06 Dec 2026 00:00:00 GMT")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), LastModifiedHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        task = DownloadTask(
            f"http://127.0.0.1:{httpd.server_port}/payload.bin",
            tmp_path,
            resume_urls=(url,),
        )
        result = task.run()

        assert result.read_bytes() == payload
        assert task.state == "completed"
    finally:
        httpd.shutdown()
        thread.join(timeout=2)
        httpd.server_close()


def test_segmented_download_stops_assigning_chunks_after_first_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mediagrab.downloader import _TransferRate

    task = DownloadTask(
        "https://example.test/payload.bin", tmp_path, connections=1
    )
    monkeypatch.setattr(
        task, "_probe_range_info", lambda: (128 * 1024, '"stable-v1"', None)
    )
    started: list[tuple[int, int]] = []

    def fail_first_range(
        start: int, end: int, _target: Path, _rate: float,
        _progress: dict[str, int], _progress_lock: threading.Lock,
        errors: list[BaseException], _on_progress: object, _total: int,
        _last_progress: dict[str, float], _speedometer: object,
        _etag: str | None, _last_modified: str | None, control: object = None,
    ) -> None:
        started.append((start, end))
        errors.append(DownloadSourceError("permanent range failure"))

    monkeypatch.setattr(task, "_download_range", fail_first_range)
    with pytest.raises(DownloadSourceError, match="Segmented download failed"):
        task._segmented_download(
            tmp_path / "payload.bin.part", None, time.monotonic(), _TransferRate(time.monotonic())
        )

    assert len(started) == 1



def test_concurrent_run_starts_only_one_direct_transfer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = DownloadTask("https://example.test/file.bin", tmp_path)
    request_started = threading.Event()
    allow_response = threading.Event()
    calls = []

    class BlockingResponse:
        status = 200
        headers = {"Content-Length": "1"}

        def __init__(self):
            self.reads = 0

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def geturl(self):
            return "https://example.test/file.bin"

        def read(self, _size):
            self.reads += 1
            if self.reads == 1:
                request_started.set()
                assert allow_response.wait(timeout=2)
                return b"x"
            return b""

    response = BlockingResponse()

    def open_request(_request):
        calls.append(1)
        return response

    monkeypatch.setattr(task, "_open_with_retry", open_request)
    errors = []

    def first_run():
        try:
            task.run()
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=first_run)
    worker.start()
    assert request_started.wait(timeout=1)

    with pytest.raises(DownloadError, match="cannot start"):
        task.run()

    allow_response.set()
    worker.join(timeout=2)

    assert not worker.is_alive()
    assert not errors
    assert calls == [1]
    assert (tmp_path / "file.bin").read_bytes() == b"x"
    assert task.state == "completed"


def test_segmented_setup_io_error_marks_task_failed(tmp_path: Path, monkeypatch) -> None:
    task = DownloadTask(
        "https://cdn.example/payload.bin", tmp_path, connections=2
    )

    def fail_segmented(*_args, **_kwargs):
        raise OSError("disk became unavailable")

    monkeypatch.setattr(task, "_segmented_download", fail_segmented)

    with pytest.raises(DownloadError, match="File or network I/O error: disk became unavailable"):
        task.run()

    assert task.state == "failed"



def test_concurrent_tasks_reserve_distinct_partial_and_final_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    class Response:
        status = 200

        def __init__(self, payload: bytes) -> None:
            self.headers = {"Content-Length": str(len(payload)), "ETag": '"stable"'}
            self.payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self, _size: int = -1) -> bytes:
            payload, self.payload = self.payload, b""
            return payload

    both_opened = threading.Event()
    lock = threading.Lock()
    opened = 0
    payloads = (b"first payload", b"second payload")
    tasks = [
        DownloadTask("https://one.example/same.bin", tmp_path, filename="same.bin"),
        DownloadTask("https://two.example/same.bin", tmp_path, filename="same.bin"),
    ]
    errors: list[BaseException] = []

    for task, payload in zip(tasks, payloads):
        def open_response(_request, body=payload):
            nonlocal opened
            with lock:
                opened += 1
                if opened == 2:
                    both_opened.set()
            assert both_opened.wait(timeout=2)
            return Response(body)
        monkeypatch.setattr(task, "_open", open_response)

    results: list[Path] = []

    def run(task: DownloadTask) -> None:
        try:
            results.append(task.run())
        except BaseException as exc:
            errors.append(exc)

    workers = [threading.Thread(target=run, args=(task,)) for task in tasks]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=3)

    assert all(not worker.is_alive() for worker in workers)
    assert not errors
    assert len(results) == 2
    assert len({path.name for path in results}) == 2
    assert {path.read_bytes() for path in results} == set(payloads)
    assert not list(tmp_path.glob("*.part"))



def test_adaptive_worker_pool_exits_when_shared_range_queue_is_exhausted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mediagrab.downloader import _TransferRate

    payload = b"adaptive-range-test-" * 7000
    task = DownloadTask(
        "https://example.test/payload.bin", tmp_path, connections=4, chunk_size=4096
    )
    monkeypatch.setattr(
        task, "_probe_range_info", lambda: (len(payload), '"stable-adaptive-v1"', None)
    )

    def write_range(
        start: int, end: int, target: Path, _rate: float,
        progress: dict[str, int], progress_lock: threading.Lock,
        errors: list[BaseException], _on_progress: object, _total: int,
        _last_progress: dict[str, float], _speedometer: object,
        _etag: str | None, _last_modified: str | None, control: object = None,
    ) -> None:
        target.write_bytes(payload[start : end + 1])
        with progress_lock:
            progress["bytes"] += end - start + 1

    monkeypatch.setattr(task, "_download_range", write_range)
    partial = tmp_path / "payload.bin.part"
    started = time.monotonic()
    result = task._segmented_download(
        partial, None, started, _TransferRate(started)
    )

    assert result == (len(payload), len(payload))
    assert partial.read_bytes() == payload
    assert time.monotonic() - started < 5



def test_fresh_segment_layout_queues_four_chunks_per_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mediagrab.downloader import _TransferRate

    payload = b"q" * (10 * 1024 * 1024)
    task = DownloadTask(
        "https://example.test/large.bin", tmp_path, connections=4, chunk_size=64 * 1024
    )
    monkeypatch.setattr(
        task, "_probe_range_info", lambda: (len(payload), '"stable-layout-v1"', None)
    )
    claimed: list[tuple[int, int]] = []

    def write_range(
        start: int, end: int, target: Path, _rate: float,
        progress: dict[str, int], progress_lock: threading.Lock,
        _errors: list[BaseException], _on_progress: object, _total: int,
        _last_progress: dict[str, float], _speedometer: object,
        _etag: str | None, _last_modified: str | None, control: object = None,
    ) -> None:
        claimed.append((start, end))
        target.write_bytes(payload[start : end + 1])
        with progress_lock:
            progress["bytes"] += end - start + 1

    monkeypatch.setattr(task, "_download_range", write_range)
    started = time.monotonic()
    partial = tmp_path / "large.bin.part"
    result = task._segmented_download(
        partial, None, started, _TransferRate(started)
    )

    assert result == (len(payload), len(payload))
    assert len(claimed) >= 4 * task.connections
    assert max(end - start + 1 for start, end in claimed) <= 2 * 1024 * 1024
    assert partial.read_bytes() == payload

def test_slow_final_range_recovery_beats_the_straggler_baseline() -> None:
    from scripts.benchmark_downloads import benchmark_case

    baseline = benchmark_case(
        size_bytes=4 * 1024 * 1024,
        connections=2,
        latency_ms=0,
        repeats=1,
        final_range_delay_ms=2500,
        recover_slow_ranges=False,
    )
    recovered = benchmark_case(
        size_bytes=4 * 1024 * 1024,
        connections=2,
        latency_ms=0,
        repeats=1,
        final_range_delay_ms=2500,
        recover_slow_ranges=True,
    )

    assert baseline["verified"] is True
    assert recovered["verified"] is True
    assert baseline["slow_range_recovery"] is False
    assert recovered["slow_range_recovery"] is True
    assert recovered["median_seconds"] < baseline["median_seconds"] - 0.5
    assert recovered["max_active_requests"] <= 2
    assert recovered["requests_per_run"] > baseline["requests_per_run"]



@pytest.mark.parametrize("status", [429, 503])
def test_repeated_origin_overload_retries_and_cools_down_followup_transfers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import mediagrab.downloader as downloader_module
    from mediagrab.downloader import _TransferRate

    payload = b"overload-recovery-" * 4096
    state = {"overloads": 0, "successful_ranges": 0}

    class OverloadHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if state["overloads"] < 2:
                state["overloads"] += 1
                self.send_response(status)
                self.send_header("Retry-After", "0")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            range_header = self.headers.get("Range", "")
            start_text, end_text = range_header.removeprefix("bytes=").split("-", 1)
            start, end = int(start_text), int(end_text)
            body = payload[start:end + 1]
            state["successful_ranges"] += 1
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("ETag", '"overload-test-v1"')
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), OverloadHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host = f"127.0.0.1:{server.server_port}"
    downloader_module._HOST_CONNECTION_TUNER.clear()
    try:
        task = DownloadTask(
            f"http://{host}/payload.bin", tmp_path, connections=4, timeout=3
        )
        errors: list[BaseException] = []
        progress = {"bytes": 0}
        progress_lock = threading.Lock()
        task._download_range(
            0, len(payload) - 1, tmp_path / "range.part", 0,
            progress, progress_lock, errors, None, len(payload),
            {"at": 0.0}, _TransferRate(time.monotonic()), '"overload-test-v1"', None,
        )
        assert errors == []
        assert (tmp_path / "range.part").read_bytes() == payload
        assert state["overloads"] == 2
        assert state["successful_ranges"] == 1
        assert downloader_module._HOST_CONNECTION_TUNER.select(host, 4) == 1
    finally:
        downloader_module._HOST_CONNECTION_TUNER.clear()
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()



def test_individual_range_request_can_be_cancelled_without_failing_transfer(
    tmp_path: Path,
) -> None:
    task = DownloadTask("https://example.test/payload.bin", tmp_path, timeout=2)
    control = _RangeRequestControl()
    read_started = threading.Event()
    closed = threading.Event()
    errors: list[BaseException] = []

    class BlockingResponse:
        status = 206
        headers = {
            "Content-Range": "bytes 0-3/4",
            "Content-Length": "4",
            "ETag": '"range-cancel-v1"',
        }

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, _size: int) -> bytes:
            read_started.set()
            assert closed.wait(timeout=2)
            raise OSError("response closed")

        def close(self) -> None:
            closed.set()

    response = BlockingResponse()
    task._open = lambda _request: response  # type: ignore[method-assign]
    progress = {"bytes": 0}
    progress_lock = threading.Lock()
    worker = threading.Thread(
        target=task._download_range,
        args=(
            0, 3, tmp_path / "range.part", 0, progress, progress_lock,
            errors, None, 4, {"at": 0.0}, _TransferRate(time.monotonic()),
            '"range-cancel-v1"', None, control,
        ),
    )
    worker.start()
    assert read_started.wait(timeout=1)

    control.cancel()
    worker.join(timeout=2)

    assert not worker.is_alive()
    assert errors == []
    assert progress["bytes"] == 0
    partial = tmp_path / "range.part"
    assert not partial.exists() or partial.stat().st_size == 0



def test_split_segment_manifest_resumes_after_interrupted_recovery(
    tmp_path: Path,
) -> None:
    import hashlib
    import json

    payload = bytes(range(256)) * 1024
    url = "http://127.0.0.1:0/recovered.bin"
    ranges = [[0, 128 * 1024 - 1], [128 * 1024, len(payload) - 1]]
    requested: list[str] = []

    class RecoveryResumeHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            header = self.headers.get("Range", "")
            requested.append(header)
            if not header:
                self.send_response(200)
                body = payload
            else:
                start_text, end_text = header.removeprefix("bytes=").split("-", 1)
                start = int(start_text)
                end = int(end_text) if end_text else len(payload) - 1
                body = payload[start:end + 1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("ETag", '"recovery-resume-v1"')
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), RecoveryResumeHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/recovered.bin"
        partial = tmp_path / "recovered.bin.part"
        first_prefix = 48 * 1024
        second_prefix = 24 * 1024
        partial.with_name(f"{partial.name}.seg00000").write_bytes(
            payload[:first_prefix]
        )
        partial.with_name(f"{partial.name}.seg00001").write_bytes(
            payload[128 * 1024:128 * 1024 + second_prefix]
        )
        partial.with_name(f"{partial.name}.segments.json").write_text(
            json.dumps({
                "version": 2,
                "url_sha256": hashlib.sha256(url.encode()).hexdigest(),
                "total": len(payload),
                "etag": '"recovery-resume-v1"',
                "last_modified": None,
                "ranges": ranges,
            }),
            encoding="utf-8",
        )

        result = DownloadTask(url, tmp_path, connections=2).run()

        assert result.read_bytes() == payload
        assert f"bytes={first_prefix}-{ranges[0][1]}" in requested
        assert f"bytes={128 * 1024 + second_prefix}-{ranges[1][1]}" in requested
        assert not list(tmp_path.glob("*.seg*"))
        assert not partial.with_name(f"{partial.name}.segments.json").exists()
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def test_pause_interrupts_a_blocked_single_response_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mediagrab.downloader import DownloadPaused

    task = DownloadTask("https://example.test/file.bin", tmp_path, timeout=10)
    read_started = threading.Event()
    response_closed = threading.Event()

    class BlockingResponse:
        status = 200
        headers = {"Content-Length": "4"}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def close(self):
            response_closed.set()

        def geturl(self):
            return "https://example.test/file.bin"

        def read(self, _size):
            read_started.set()
            if not response_closed.wait(timeout=2):
                raise AssertionError("pause did not close the blocked response")
            raise OSError("response closed by pause")

    monkeypatch.setattr(task, "_open_with_retry", lambda _request: BlockingResponse())
    errors: list[BaseException] = []

    def run_download() -> None:
        try:
            task.run()
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=run_download)
    worker.start()
    assert read_started.wait(timeout=1)
    task.pause()
    worker.join(timeout=2)

    assert not worker.is_alive()
    assert response_closed.is_set()
    assert len(errors) == 1
    assert isinstance(errors[0], DownloadPaused)
    assert task.state == "paused"
    assert (tmp_path / "file.bin.part").exists()
    assert not (tmp_path / "file.bin").exists()



def test_output_reservation_is_released_when_direct_task_is_cancelled_before_start(
    tmp_path: Path,
) -> None:
    from mediagrab.downloader import release_output_path, reserve_output_path

    task = DownloadTask(
        "https://example.test/same.bin", tmp_path, filename="same.bin"
    )
    task.cancel()
    with pytest.raises(DownloadError, match="cancelled before start"):
        task.run()

    # A later task must be able to claim the original name. The failed
    # attempt must not strand an in-memory reservation.
    claimed = reserve_output_path(tmp_path, "same.bin")
    try:
        assert claimed == tmp_path / "same.bin"
    finally:
        release_output_path(claimed)
