"""Small, independently testable HTTP(S) download core.

This module deliberately has no GTK dependency. UI code can run each DownloadTask
in a worker thread and marshal progress callbacks back to the main loop.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import unquote, urlparse

from mediagrab.checksum import ChecksumMismatchError, parse_expected_checksum, verify_file
from mediagrab.diagnostics import get_logger, log_event


@dataclass(frozen=True)
class DownloadProgress:
    received: int
    total: int | None
    bytes_per_second: float
    state: str


ProgressCallback = Callable[[DownloadProgress], None]

# Keep worker-to-GTK progress scheduling to roughly 6–7 updates per second.
PROGRESS_UPDATE_INTERVAL = 0.15
_LOG = get_logger("downloader")


class _TransferRate:
    """Estimate recent throughput without averaging from the start of a transfer.

    An exponential moving average reacts quickly to throughput changes while
    avoiding the jitter of displaying each short read interval independently.
    """

    _SMOOTHING_SECONDS = 0.4

    def __init__(self, started: float, initial_bytes: int = 0) -> None:
        self.reset(started, initial_bytes)
        self.rate = 0.0

    def reset(self, now: float, received: int = 0) -> None:
        """Start a fresh measurement window, excluding previously saved bytes."""
        self._last_time = now
        self._last_received = received
        self.rate = 0.0

    def update(self, received: int, now: float) -> float:
        elapsed = now - self._last_time
        if elapsed <= 0:
            return self.rate

        delta = max(0, received - self._last_received)
        instantaneous = delta / elapsed
        if self.rate <= 0:
            self.rate = instantaneous
        else:
            alpha = 1.0 - math.exp(-elapsed / self._SMOOTHING_SECONDS)
            self.rate += alpha * (instantaneous - self.rate)

        self._last_time = now
        self._last_received = received
        return self.rate


class DownloadError(Exception):
    """Raised when a download cannot be completed."""


class DownloadPaused(DownloadError):
    """Raised when a direct download is paused without discarding its partial data."""


def safe_output_filename(value: str) -> str:
    """Sanitize a browser-provided title for use as an output filename."""
    cleaned = re.sub(r"[\x00-\x1f/\\]+", "", value).strip().strip(".")
    cleaned = re.sub(r"\s+", " ", cleaned.replace("|", " ").replace("(", "").replace(")", ""))
    return cleaned[:180] or "download"


def filename_from_url(url: str) -> str:
    """Choose a conservative filename from a URL, with a safe fallback."""
    parsed = urlparse(url)
    candidate = unquote(Path(parsed.path).name).strip()
    if candidate in {"", ".", ".."}:
        candidate = parsed.netloc or "download"
    candidate = "".join(
        "_" if char in "/\\\0" or ord(char) < 32 else char
        for char in candidate
    ).strip(" .")
    return candidate or "download"



def unique_output_path(directory: Path, filename: str) -> Path:
    """Choose a non-existing output name while preserving resumable base partials."""
    candidate = directory / filename
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    extension = candidate.suffix
    index = 1
    candidate = directory / f"{stem} ({index}){extension}"
    while candidate.exists() or candidate.with_name(candidate.name + ".part").exists():
        index += 1
        candidate = directory / f"{stem} ({index}){extension}"
    return candidate


class DownloadTask:
    """Download one HTTP(S) resource to a destination directory.

    Cancellation is cooperative. Interrupted transfers retain a .part file.
    Calling run() again on a new task resumes when the server supports byte ranges;
    if the server ignores Range, the partial is safely restarted from byte zero.
    """

    def __init__(
        self,
        url: str,
        destination: str | Path,
        *,
        timeout: float = 30.0,
        chunk_size: int = 128 * 1024,
        user_agent: str = "MediaGrab/0.1",
        expected_checksum: str | None = None,
        max_bytes_per_second: int = 0,
        filename: str | None = None,
        connections: int = 1,
        proxy_url: str | None = None,
        resume_urls: tuple[str, ...] = (),
    ) -> None:
        try:
            parsed = urlparse(url)
            hostname = parsed.hostname
        except ValueError as exc:
            raise ValueError("Only valid HTTP(S) URLs are supported") from exc
        if parsed.scheme not in {"http", "https"} or not hostname:
            raise ValueError("Only valid HTTP(S) URLs are supported")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("URLs with embedded credentials are not accepted")
        if chunk_size < 1:
            raise ValueError("chunk_size must be positive")
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        if isinstance(max_bytes_per_second, bool) or not isinstance(max_bytes_per_second, int) or max_bytes_per_second < 0:
            raise ValueError("max_bytes_per_second must be a non-negative integer")
        if isinstance(connections, bool) or not isinstance(connections, int) or not 1 <= connections <= 16:
            raise ValueError("connections must be an integer between 1 and 16")

        self.url = url
        self.destination = Path(destination)
        self.timeout = timeout
        self.chunk_size = chunk_size
        self.user_agent = user_agent
        self.max_bytes_per_second = max_bytes_per_second
        self.filename = safe_output_filename(filename) if filename else None
        self.connections = connections
        self.proxy_url = proxy_url or None
        # A validated partial may be reused across mirror URLs: the server must
        # still confirm the offset with If-Range/Content-Range before any append.
        self.partial_path: Path | None = None
        self._accepted_partial_hashes = frozenset(
            hashlib.sha256(source.encode()).hexdigest()
            for source in (url, *resume_urls)
        )
        if self.proxy_url:
            self._opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": self.proxy_url, "https": self.proxy_url})
            )
        else:
            self._opener = None
        if expected_checksum is not None:
            parse_expected_checksum(expected_checksum)
        self.expected_checksum = expected_checksum
        self._cancel = threading.Event()
        self._pause = threading.Event()
        self._state_lock = threading.Lock()
        self._state = "queued"

    @property
    def state(self) -> str:
        with self._state_lock:
            return self._state

    def cancel(self) -> None:
        self._cancel.set()

    def pause(self) -> None:
        """Request a cooperative pause; the validated partial is kept for resume."""
        self._pause.set()

    def _set_state(self, state: str) -> None:
        with self._state_lock:
            self._state = state

    def _verify_checksum(self, path: Path) -> None:
        if self.expected_checksum is None:
            return
        try:
            verify_file(path, self.expected_checksum)
        except (ChecksumMismatchError, OSError) as exc:
            raise DownloadError(f"Checksum verification failed: {exc}") from exc

    def _open(self, request: urllib.request.Request):
        if self._opener is not None:
            return self._opener.open(request, timeout=self.timeout)
        return urllib.request.urlopen(request, timeout=self.timeout)

    def _probe_range_total(self) -> int | None:
        """Return the server-reported total size when byte ranges are supported."""
        try:
            request = urllib.request.Request(
                self.url,
                headers={"User-Agent": self.user_agent, "Accept-Encoding": "identity", "Range": "bytes=0-0"},
            )
            with self._open(request) as response:
                if getattr(response, "status", 200) != 206:
                    return None
                match = re.fullmatch(
                    r"bytes 0-0/(\d+)", response.headers.get("Content-Range", "")
                )
                return int(match.group(1)) if match else None
        except (OSError, ValueError, urllib.error.URLError):
            return None

    def _download_range(
        self, start: int, end: int, target: Path, rate: float,
        progress: dict[str, int], progress_lock: threading.Lock,
        errors: list[BaseException], on_progress: ProgressCallback | None,
        total: int, started: float, last_progress: dict[str, float],
        speedometer: _TransferRate,
    ) -> None:
        try:
            # Resume a partial segment instead of discarding it. The server
            # must confirm the exact range before any bytes are appended.
            existing = 0
            try:
                if target.exists():
                    existing = target.stat().st_size
                    if not 0 <= existing <= end - start + 1:
                        existing = 0
                        target.write_bytes(b"")
            except OSError:
                existing = 0
            range_start = start + existing
            request = urllib.request.Request(
                self.url,
                headers={
                    "User-Agent": self.user_agent,
                    "Accept-Encoding": "identity",
                    "Range": f"bytes={range_start}-{end}",
                },
            )
            with self._open(request) as response:
                if getattr(response, "status", 200) != 206:
                    raise DownloadError("Server ignored a ranged request")
                match = re.fullmatch(
                    r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", "")
                )
                if not match or (int(match.group(1)), int(match.group(2))) != (range_start, end):
                    raise DownloadError("Server returned an inconsistent Content-Range")
                received = existing
                throttle_start = time.monotonic()
                with target.open("ab" if existing else "wb") as output:
                    while True:
                        if self._cancel.is_set():
                            raise DownloadError("Download cancelled")
                        if self._pause.is_set():
                            raise DownloadPaused("Download paused")
                        chunk = response.read(self.chunk_size)
                        if not chunk:
                            break
                        output.write(chunk)
                        received += len(chunk)
                        with progress_lock:
                            progress["bytes"] += len(chunk)
                            now = time.monotonic()
                            if on_progress is not None and now - last_progress["at"] >= PROGRESS_UPDATE_INTERVAL:
                                on_progress(DownloadProgress(
                                    received=progress["bytes"], total=total,
                                    bytes_per_second=speedometer.update(progress["bytes"], now),
                                    state="downloading",
                                ))
                                last_progress["at"] = now
                        if rate:
                            target_time = throttle_start + received / rate
                            remaining = target_time - time.monotonic()
                            if remaining > 0:
                                time.sleep(min(remaining, 0.25))
                    output.flush()
                    os.fsync(output.fileno())
                if received != end - start + 1:
                    raise DownloadError("Incomplete ranged segment")
        except BaseException as exc:  # reported to the caller after join
            errors.append(exc)

    def _segmented_download(
        self, partial: Path, on_progress: ProgressCallback | None, started: float,
        speedometer: _TransferRate,
    ) -> tuple[int, int] | None:
        """Try a parallel ranged download; None means fall back to one connection."""
        total = self._probe_range_total()
        if total is None or total < self.connections * 16 * 1024:
            return None
        count = min(self.connections, max(1, total // (16 * 1024)))
        step = total // count
        ranges = [
            (i * step, (i + 1) * step - 1 if i < count - 1 else total - 1)
            for i in range(count)
        ]
        segments = [partial.with_name(f"{partial.name}.seg{i}") for i in range(count)]
        plan = partial.with_name(f"{partial.name}.segments.json")
        try:
            plan.write_text(json.dumps({"count": count, "ranges": ranges}), encoding="utf-8")
        except OSError:
            plan = None
        resumed = 0
        for path in segments:
            try:
                resumed += path.stat().st_size
            except OSError:
                pass
        progress: dict[str, int] = {"bytes": resumed}
        speedometer.reset(time.monotonic(), resumed)
        last_progress: dict[str, float] = {"at": 0.0}
        progress_lock = threading.Lock()
        errors: list[BaseException] = []
        rate = self.max_bytes_per_second / count if self.max_bytes_per_second else 0
        threads = []
        for (start, end), path in zip(ranges, segments):
            # Reuse a complete segment from a prior attempt; verify exact size.
            try:
                if path.exists() and path.stat().st_size == end - start + 1:
                    continue
            except OSError:
                pass
            thread = threading.Thread(
                target=self._download_range,
                args=(start, end, path, rate, progress, progress_lock, errors,
                      on_progress, total, started, last_progress, speedometer),
                daemon=True,
            )
            thread.start()
            threads.append(thread)
        for thread in threads:
            thread.join()
        try:
            if self._cancel.is_set():
                self._set_state("cancelled")
                raise DownloadError("Download cancelled")
            if self._pause.is_set():
                self._set_state("paused")
                raise DownloadPaused("Download paused")
            if errors:
                raise errors[0]
            # A paused/cancelled worker may have appended after checks; re-verify sizes.
            for (start, end), path in zip(ranges, segments):
                if not path.exists() or path.stat().st_size != end - start + 1:
                    raise DownloadError("Incomplete ranged segment")
            with partial.open("wb") as output:
                for path in segments:
                    with path.open("rb") as source:
                        while chunk := source.read(self.chunk_size):
                            output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
            if partial.stat().st_size != total:
                raise DownloadError("Assembled download has the wrong size")
            for path in segments:
                path.unlink(missing_ok=True)
            if plan is not None:
                plan.unlink(missing_ok=True)
            return total, total
        except DownloadPaused:
            # Keep completed and partial segments for a later retry.
            raise
        except DownloadError:
            if self._cancel.is_set() or self._pause.is_set():
                raise
            for path in segments:
                path.unlink(missing_ok=True)
            if plan is not None:
                plan.unlink(missing_ok=True)
            return None

    def run(self, on_progress: ProgressCallback | None = None) -> Path:
        """Perform the transfer. Call from a worker thread, not the GTK thread."""
        if self.state != "queued":
            raise DownloadError(f"Task cannot start from state {self.state!r}")
        if self._cancel.is_set():
            self._set_state("cancelled")
            raise DownloadError("Download cancelled before start")
        if self._pause.is_set():
            self._set_state("paused")
            raise DownloadPaused("Download paused before start")

        self.destination.mkdir(parents=True, exist_ok=True)
        filename = filename_from_url(self.url)
        if self.filename:
            suffix = Path(filename).suffix
            filename = self.filename + suffix if suffix and not self.filename.lower().endswith(suffix.lower()) else self.filename
        target = unique_output_path(self.destination, filename)
        partial = self.destination / f"{target.name}.part"
        self.partial_path = partial
        metadata = partial.with_name(f"{partial.name}.json")

        offset = partial.stat().st_size if partial.exists() else 0
        validator: tuple[str, str] | None = None
        if offset and metadata.exists():
            try:
                saved = json.loads(metadata.read_text(encoding="utf-8"))
                if saved.get("url_sha256") in self._accepted_partial_hashes:
                    etag = saved.get("etag")
                    modified = saved.get("last_modified")
                    if etag and not etag.startswith("W/"):
                        validator = ("If-Range", etag)
                    elif modified:
                        validator = ("If-Range", modified)
                else:
                    offset = 0
            except (OSError, ValueError, TypeError):
                offset = 0
        # Never append bytes from an unvalidated partial.
        if offset and validator is None:
            offset = 0

        if self._cancel.is_set():
            self._set_state("cancelled")
            raise DownloadError("Download cancelled before start")

        started = time.monotonic()
        speedometer = _TransferRate(started, offset)
        speedometer_started = False
        throttle_started = started
        throttle_bytes = 0
        last_progress_at: float | None = None
        received = offset
        total: int | None = None
        self._set_state("downloading")
        segmented: tuple[int, int] | None = None
        if self.connections > 1 and offset == 0:
            segmented = self._segmented_download(partial, on_progress, started, speedometer)
            speedometer_started = segmented is not None
            if segmented is not None:
                total, received = segmented

        try:
            if segmented is None:
                while True:
                    headers = {"User-Agent": self.user_agent, "Accept-Encoding": "identity"}
                    if offset:
                        headers["Range"] = f"bytes={offset}-"
                        if validator is not None:
                            headers[validator[0]] = validator[1]
                    request = urllib.request.Request(self.url, headers=headers)

                    with self._open(request) as response:
                        get_final_url = getattr(response, "geturl", None)
                        final_url = get_final_url() if callable(get_final_url) else request.full_url
                        if final_url != request.full_url:
                            log_event(
                                _LOG,
                                "download_redirected",
                                source_url=request.full_url,
                                target_url=final_url,
                            )
                        status = getattr(response, "status", 200)
                        if status < 200 or status >= 300:
                            raise DownloadError(f"Unexpected HTTP status: {status}")

                        append = offset > 0 and status == 206
                        if status == 206 and offset == 0:
                            raise DownloadError(
                                "Server returned HTTP 206 without a requested byte range"
                            )
                        if offset and status == 200:
                            # If-Range failed or Range was ignored: discard old bytes.
                            offset = 0
                            received = 0
                        elif offset and status != 206:
                            raise DownloadError(
                                f"Server cannot resume this download (HTTP {status})"
                            )

                        range_end: int | None = None
                        if append:
                            content_range = response.headers.get("Content-Range", "")
                            range_match = re.fullmatch(
                                r"bytes (\d+)-(\d+)/(\d+)", content_range
                            )
                            if range_match is None:
                                raise DownloadError(
                                    "Server returned an invalid Content-Range for resume"
                                )
                            range_start, range_end, range_total = map(
                                int, range_match.groups()
                            )
                            if (
                                range_start != offset
                                or range_end < range_start
                                or range_total <= range_end
                                or (total is not None and range_total != total)
                            ):
                                raise DownloadError(
                                    "Server returned an inconsistent Content-Range for resume"
                                )
                            total = range_total

                        etag = response.headers.get("ETag")
                        last_modified = response.headers.get("Last-Modified")
                        if etag or last_modified:
                            metadata_tmp = metadata.with_name(f"{metadata.name}.tmp")
                            try:
                                metadata_tmp.write_text(
                                    json.dumps({
                                        "url_sha256": hashlib.sha256(
                                            self.url.encode()
                                        ).hexdigest(),
                                        "etag": etag,
                                        "last_modified": last_modified,
                                    }),
                                    encoding="utf-8",
                                )
                                os.replace(metadata_tmp, metadata)
                                if etag and not etag.startswith("W/"):
                                    validator = ("If-Range", etag)
                                elif last_modified:
                                    validator = ("If-Range", last_modified)
                            except OSError:
                                try:
                                    metadata_tmp.unlink(missing_ok=True)
                                except OSError:
                                    pass
                                # Metadata failure must not fail an otherwise valid transfer.

                        content_length = response.headers.get("Content-Length")
                        response_length: int | None = None
                        if content_length is not None:
                            if re.fullmatch(r"\d+", content_length) is None:
                                raise DownloadError("Server returned an invalid Content-Length")
                            response_length = int(content_length)

                        if append:
                            segment_length = range_end - range_start + 1
                            if (
                                response_length is not None
                                and response_length != segment_length
                            ):
                                raise DownloadError(
                                    "Content-Length does not match Content-Range"
                                )
                        else:
                            total = response_length

                        mode = "ab" if append else "wb"
                        received = offset if append else 0
                        if not speedometer_started:
                            speedometer.reset(time.monotonic(), received)
                            speedometer_started = True
                        segment_received = 0
                        with partial.open(mode) as output:
                            while True:
                                if self._cancel.is_set():
                                    self._set_state("cancelled")
                                    raise DownloadError("Download cancelled")
                                if self._pause.is_set():
                                    self._set_state("paused")
                                    raise DownloadPaused("Download paused")
                                chunk = response.read(self.chunk_size)
                                if not chunk:
                                    break
                                output.write(chunk)
                                # Make the partial visible to a restarted process even if this
                                # process exits before the transfer reaches its final flush.
                                output.flush()
                                received += len(chunk)
                                segment_received += len(chunk)
                                if self.max_bytes_per_second:
                                    throttle_bytes += len(chunk)
                                    deadline = throttle_started + throttle_bytes / self.max_bytes_per_second
                                    while True:
                                        remaining = deadline - time.monotonic()
                                        if remaining <= 0 or self._cancel.is_set() or self._pause.is_set():
                                            break
                                        time.sleep(min(remaining, 0.25))
                                now = time.monotonic()
                                elapsed = max(now - started, 0.001)
                                if on_progress is not None and (
                                    last_progress_at is None
                                    or now - last_progress_at >= PROGRESS_UPDATE_INTERVAL
                                ):
                                    on_progress(
                                        DownloadProgress(
                                            received=received,
                                            total=total,
                                            bytes_per_second=speedometer.update(received, now),
                                            state="downloading",
                                        )
                                    )
                                    last_progress_at = now
                            output.flush()
                            os.fsync(output.fileno())

                        if append and segment_received != range_end - range_start + 1:
                            raise DownloadError(
                                "Incomplete range response: expected "
                                f"{range_end - range_start + 1} bytes, received {segment_received}"
                            )
                        if not append and total is not None and received != total:
                            raise DownloadError(
                                f"Incomplete response: expected {total} bytes, received {received}"
                            )

                    if self._cancel.is_set():
                        self._set_state("cancelled")
                        raise DownloadError("Download cancelled")

                    # A valid 206 may contain only a bounded segment. Keep requesting
                    # from the next byte until the server-reported representation ends.
                    if append and total is not None and range_end is not None:
                        if range_end < total - 1:
                            offset = received
                            continue
                        if received != total:
                            raise DownloadError(
                                f"Incomplete response: expected {total} bytes, received {received}"
                            )
                    break

            self._verify_checksum(partial)
            os.replace(partial, target)
            try:
                metadata.unlink(missing_ok=True)
            except OSError:
                pass
            self._set_state("completed")
            if on_progress is not None:
                speedometer.update(received, time.monotonic())
                on_progress(
                    DownloadProgress(
                        received=received,
                        total=total if total is not None else received,
                        bytes_per_second=speedometer.rate,
                        state="completed",
                    )
                )
            return target

        except urllib.error.HTTPError as exc:
            if exc.code == 416 and offset > 0 and partial.exists():
                match = re.fullmatch(
                    r"bytes \*/(\d+)", exc.headers.get("Content-Range", "")
                )
                try:
                    partial_size = partial.stat().st_size
                except OSError:
                    partial_size = -1
                if match is not None and partial_size == int(match.group(1)):
                    try:
                        exc.close()
                        if self._cancel.is_set():
                            self._set_state("cancelled")
                            raise DownloadError("Download cancelled")
                        self._verify_checksum(partial)
                        os.replace(partial, target)
                        try:
                            metadata.unlink(missing_ok=True)
                        except OSError:
                            pass
                        self._set_state("completed")
                        if on_progress is not None:
                            size = target.stat().st_size
                            on_progress(
                                DownloadProgress(
                                    received=size,
                                    total=size,
                                    bytes_per_second=0.0,
                                    state="completed",
                                )
                            )
                        return target
                    except OSError as file_error:
                        self._set_state("failed")
                        raise DownloadError(
                            f"Could not finalize completed partial download: {file_error}"
                        ) from file_error
            self._set_state("failed")
            raise DownloadError(f"HTTP error {exc.code}: {exc.reason}") from exc
        except urllib.error.URLError as exc:
            self._set_state("failed")
            raise DownloadError(f"Network error: {exc.reason}") from exc
        except http.client.HTTPException as exc:
            self._set_state("failed")
            raise DownloadError(f"HTTP protocol error: {exc}") from exc
        except DownloadPaused:
            self._set_state("paused")
            raise
        except DownloadError:
            if self.state not in {"cancelled", "paused"}:
                self._set_state("failed")
            raise
        except OSError as exc:
            self._set_state("failed")
            raise DownloadError(f"File or network I/O error: {exc}") from exc
