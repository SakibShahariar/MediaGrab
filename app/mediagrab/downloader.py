"""Small, independently testable HTTP(S) download core.

This module deliberately has no GTK dependency. UI code can run each DownloadTask
in a worker thread and marshal progress callbacks back to the main loop.
"""

from __future__ import annotations

import hashlib
import http.client
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import math
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import unquote, urlparse

from mediagrab.checksum import ChecksumMismatchError, parse_expected_checksum, verify_file
from mediagrab.diagnostics import get_logger, log_event
from mediagrab.download_tuning import AdaptiveConcurrencyController, HostConnectionTuner
from mediagrab.request_context import safe_source_referer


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

# Learning is process-local; user limits remain authoritative.
_HOST_CONNECTION_TUNER = HostConnectionTuner()


class _TransferRate:
    """Display a stable recent-throughput estimate rather than read-burst speed.

    A short warm-up prevents the first small socket read from appearing as a
    huge speed spike. A time-based EMA then smooths normal network burstiness
    while still following sustained changes in throughput.
    """

    _WARMUP_SECONDS = 0.6
    _SMOOTHING_SECONDS = 1.8

    def __init__(self, started: float, initial_bytes: int = 0) -> None:
        self.reset(started, initial_bytes)

    def reset(self, now: float, received: int = 0) -> None:
        """Start a fresh measurement window, excluding previously saved bytes."""
        self._start_time = now
        self._start_received = received
        self._last_time = now
        self._last_received = received
        self._warmed_up = False
        self.rate = 0.0

    def update(self, received: int, now: float) -> float:
        elapsed = now - self._last_time
        if elapsed <= 0:
            return self.rate

        if not self._warmed_up:
            warmup_elapsed = now - self._start_time
            if warmup_elapsed < self._WARMUP_SECONDS:
                return self.rate
            measured_bytes = max(0, received - self._start_received)
            self.rate = measured_bytes / warmup_elapsed
            self._warmed_up = True
        else:
            delta = max(0, received - self._last_received)
            instantaneous = delta / elapsed
            alpha = 1.0 - math.exp(-elapsed / self._SMOOTHING_SECONDS)
            self.rate += alpha * (instantaneous - self.rate)

        self._last_time = now
        self._last_received = received
        return self.rate


class DownloadError(Exception):
    """Raised when a download cannot be completed."""


class DownloadSourceError(DownloadError):
    """A remote source or its transport failed; trying a mirror may help."""


class DownloadPaused(DownloadError):
    """Raised when a direct download is paused without discarding its partial data."""


class _RangeCancelled(Exception):
    """An individual range lost ownership and should stop without failing the task."""


class _RangeRequestControl:
    """Own one HTTP response so a scheduler can cancel only that range request."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancelled = threading.Event()
        self._response = None

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    def cancel(self) -> None:
        self._cancelled.set()
        with self._lock:
            response = self._response
            self._response = None
        if response is not None:
            # Shutdown the underlying socket first: closing a buffered
            # response from another thread alone can wait on the read lock
            # instead of interrupting a blocked read.
            current = response
            for _ in range(6):
                candidates = (current, getattr(current, "raw", None))
                interrupted = False
                for candidate in candidates:
                    sock = getattr(candidate, "_sock", None)
                    if sock is not None and hasattr(sock, "shutdown"):
                        try:
                            sock.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass
                        interrupted = True
                        break
                if interrupted:
                    break
                current = getattr(current, "fp", None)
                if current is None:
                    break
            try:
                response.close()
            except Exception:
                pass

    @contextmanager
    def track(self, response):
        with self._lock:
            if self._cancelled.is_set():
                close_now = True
            else:
                self._response = response
                close_now = False
        if close_now:
            try:
                response.close()
            except Exception:
                pass
            raise _RangeCancelled()
        try:
            with response as active_response:
                yield active_response
        finally:
            with self._lock:
                if self._response is response:
                    self._response = None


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



_OUTPUT_PATH_LOCK = threading.Lock()
_OUTPUT_PATH_RESERVATIONS: set[Path] = set()


def reserve_output_path(directory: Path, filename: str) -> Path:
    """Atomically reserve a collision-free target for one active transfer.

    Existing .part files remain eligible for resume when no other task owns
    the corresponding final target.
    """
    candidate = directory / filename
    with _OUTPUT_PATH_LOCK:
        if candidate.exists() or candidate.resolve() in _OUTPUT_PATH_RESERVATIONS:
            stem, extension = candidate.stem, candidate.suffix
            index = 1
            while candidate.exists() or candidate.resolve() in _OUTPUT_PATH_RESERVATIONS:
                candidate = directory / f"{stem} ({index}){extension}"
                index += 1
        _OUTPUT_PATH_RESERVATIONS.add(candidate.resolve())
    return candidate


def release_output_path(path: Path) -> None:
    """Release a target reservation after its worker has stopped."""
    with _OUTPUT_PATH_LOCK:
        _OUTPUT_PATH_RESERVATIONS.discard(path.resolve())


def output_path_reservation(filename_for):
    """Reserve a task's target for the complete duration of its run method."""
    from functools import wraps

    def decorate(run):
        @wraps(run)
        def wrapped(self, *args, **kwargs):
            # Reserve paths without creating the destination. The task must
            # first claim its queued state and honor pre-start cancellation.
            target = reserve_output_path(self.destination, filename_for(self))
            self._reserved_output_path = target
            self.final_path = target
            try:
                return run(self, *args, **kwargs)
            finally:
                release_output_path(target)
                self._reserved_output_path = None
        return wrapped
    return decorate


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


def _prioritize_range_jobs(
    jobs: list[tuple[int, int, Path]],
) -> list[tuple[int, int, Path]]:
    """Schedule the largest remaining byte ranges first, deterministically.

    IDM-style largest-range-first scheduling prevents small tail/resume chunks
    from occupying workers while substantially more work remains queued.
    Completed bytes already present in a segment are excluded from its priority.
    """
    def remaining(job: tuple[int, int, Path]) -> tuple[int, int]:
        start, end, path = job
        try:
            completed = path.stat().st_size
        except OSError:
            completed = 0
        length = max(0, end - start + 1)
        return max(0, length - min(length, completed)), -start

    return sorted(jobs, key=remaining, reverse=True)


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
        source_page_url: str | None = None,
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
        self._recover_slow_ranges = True
        self.proxy_url = proxy_url or None
        self.source_page_url = safe_source_referer(source_page_url, url)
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
        self._single_response_lock = threading.Lock()
        self._single_response_control: _RangeRequestControl | None = None
        self._started = False
        self._state = "queued"

    @property
    def state(self) -> str:
        with self._state_lock:
            return self._state

    def _interrupt_single_response(self) -> None:
        with self._single_response_lock:
            control = self._single_response_control
        if control is not None:
            control.cancel()

    @contextmanager
    def _track_single_response(self, response):
        control = _RangeRequestControl()
        with self._single_response_lock:
            self._single_response_control = control
        try:
            with control.track(response) as active_response:
                yield active_response
        finally:
            with self._single_response_lock:
                if self._single_response_control is control:
                    self._single_response_control = None

    def cancel(self) -> None:
        self._cancel.set()
        self._interrupt_single_response()

    def pause(self) -> None:
        """Pause promptly by interrupting a blocked read while keeping its partial."""
        self._pause.set()
        self._interrupt_single_response()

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

    def _request_headers(self, headers: dict[str, str]) -> dict[str, str]:
        """Add only a sanitized page Referer; never forward cookies or browser headers."""
        result = dict(headers)
        referer = safe_source_referer(self.source_page_url, self.url)
        if referer:
            result["Referer"] = referer
        return result


    @staticmethod
    def _retry_after_seconds(error: urllib.error.HTTPError, attempt: int) -> float:
        """Return a bounded delay for a transient HTTP response."""
        delay = 0.2 * (attempt + 1)
        retry_after = error.headers.get("Retry-After") if error.headers else None
        if retry_after:
            try:
                delay = min(30.0, max(0.0, float(retry_after)))
            except ValueError:
                try:
                    retry_at = parsedate_to_datetime(retry_after)
                    if retry_at.tzinfo is None:
                        retry_at = retry_at.replace(tzinfo=timezone.utc)
                    delay = min(
                        30.0,
                        max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds()),
                    )
                except (TypeError, ValueError, OverflowError):
                    pass
        return delay

    def _wait_for_retry(self, delay: float) -> bool:
        """Wait interruptibly; return false when the task is paused or cancelled."""
        deadline = time.monotonic() + delay
        while not self._cancel.is_set() and not self._pause.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True
            time.sleep(min(remaining, 0.25))
        return False

    def _open_with_retry(self, request: urllib.request.Request):
        """Open a single-stream response, retrying temporary HTTP statuses."""
        retryable_statuses = {408, 425, 429, 500, 502, 503, 504}
        for attempt in range(3):
            if self._cancel.is_set():
                self._set_state("cancelled")
                raise DownloadError("Download cancelled")
            if self._pause.is_set():
                self._set_state("paused")
                raise DownloadPaused("Download paused")
            try:
                return self._open(request)
            except urllib.error.HTTPError as exc:
                if exc.code not in retryable_statuses or attempt == 2:
                    raise
                delay = self._retry_after_seconds(exc, attempt)
                exc.close()
                if not self._wait_for_retry(delay):
                    if self._pause.is_set():
                        self._set_state("paused")
                        raise DownloadPaused("Download paused")
                    self._set_state("cancelled")
                    raise DownloadError("Download cancelled")
        raise DownloadError("HTTP retry attempts exhausted")

    def probe_size(self) -> int | None:
        """Probe a direct resource's total size without downloading its body."""
        for request in (
            urllib.request.Request(
                self.url,
                headers=self._request_headers({"User-Agent": self.user_agent, "Accept-Encoding": "identity"}),
                method="HEAD",
            ),
            urllib.request.Request(
                self.url,
                headers=self._request_headers({"User-Agent": self.user_agent, "Accept-Encoding": "identity", "Range": "bytes=0-0"}),
            ),
        ):
            try:
                with self._open(request) as response:
                    if request.get_method() == "HEAD":
                        value = response.headers.get("Content-Length", "")
                        if value.isdigit():
                            return int(value)
                        continue
                    status = getattr(response, "status", 200)
                    if status == 206:
                        match = re.fullmatch(
                            r"bytes\s+0-0/(\d+)",
                            response.headers.get("Content-Range", ""),
                        )
                        if match:
                            return int(match.group(1))
                    elif status == 200:
                        # Some servers ignore Range but still return the full
                        # representation length. Accept it only with identity
                        # encoding so compression cannot misstate the file size.
                        encoding = response.headers.get("Content-Encoding", "").strip().lower()
                        value = response.headers.get("Content-Length", "")
                        if value.isdigit() and encoding in {"", "identity"}:
                            return int(value)
            except (OSError, ValueError, urllib.error.URLError, http.client.HTTPException):
                continue
        return None

    def _probe_range_info(self) -> tuple[int, str | None, str | None] | None:
        """Return the size and representation validators for a ranged resource."""
        try:
            request = urllib.request.Request(
                self.url,
                headers=self._request_headers({"User-Agent": self.user_agent, "Accept-Encoding": "identity", "Range": "bytes=0-0"}),
            )
            with self._open_with_retry(request) as response:
                if getattr(response, "status", 200) != 206:
                    return None
                match = re.fullmatch(
                    r"bytes 0-0/(\d+)", response.headers.get("Content-Range", "")
                )
                if not match:
                    return None
                return (
                    int(match.group(1)),
                    response.headers.get("ETag"),
                    response.headers.get("Last-Modified"),
                )
        except (OSError, ValueError, urllib.error.URLError, http.client.HTTPException):
            return None

    def _download_range(
        self, start: int, end: int, target: Path, rate: float,
        progress: dict[str, int], progress_lock: threading.Lock,
        errors: list[BaseException], on_progress: ProgressCallback | None,
        total: int, last_progress: dict[str, float],
        speedometer: _TransferRate, etag: str | None, last_modified: str | None,
        control: _RangeRequestControl | None = None,
    ) -> None:
        """Download one independently resumable chunk, retrying transient failures."""
        for attempt in range(3):
            if control is not None and control.cancelled:
                return
            if self._cancel.is_set():
                errors.append(DownloadError("Download cancelled"))
                return
            if self._pause.is_set():
                errors.append(DownloadPaused("Download paused"))
                return
            try:
                existing = 0
                if target.exists():
                    existing = target.stat().st_size
                    if not 0 <= existing <= end - start + 1:
                        target.unlink(missing_ok=True)
                        existing = 0
                if existing == end - start + 1:
                    return

                range_start = start + existing
                headers = self._request_headers({
                    "User-Agent": self.user_agent,
                    "Accept-Encoding": "identity",
                    "Range": f"bytes={range_start}-{end}",
                })
                if etag and not etag.startswith("W/"):
                    headers["If-Range"] = etag
                elif last_modified:
                    headers["If-Range"] = last_modified

                request = urllib.request.Request(self.url, headers=headers)
                response_context = self._open(request)
                response_manager = control.track(response_context) if control is not None else response_context
                with response_manager as response:
                    if getattr(response, "status", 200) != 206:
                        raise DownloadSourceError("Server ignored a ranged request")
                    match = re.fullmatch(
                        r"bytes (\d+)-(\d+)/(\d+)",
                        response.headers.get("Content-Range", ""),
                    )
                    if not match:
                        raise DownloadSourceError("Server returned an invalid Content-Range")
                    actual_start, actual_end, actual_total = map(int, match.groups())
                    if (actual_start, actual_end, actual_total) != (range_start, end, total):
                        raise DownloadSourceError("Server returned a range for a different representation")
                    if etag is not None and response.headers.get("ETag") != etag:
                        raise DownloadSourceError("Server ETag changed during segmented download")
                    if last_modified is not None and response.headers.get("Last-Modified") != last_modified:
                        raise DownloadSourceError("Server Last-Modified changed during segmented download")
                    content_length = response.headers.get("Content-Length")
                    expected_length = end - range_start + 1
                    if content_length is not None and (
                        not re.fullmatch(r"\d+", content_length)
                        or int(content_length) != expected_length
                    ):
                        raise DownloadSourceError("Content-Length does not match requested range")

                    received = existing
                    # Only bytes transferred in this attempt count toward its
                    # throttle deadline. Resumed bytes were downloaded earlier.
                    attempt_received = 0
                    throttle_start = time.monotonic()
                    with target.open("ab" if existing else "wb") as output:
                        while True:
                            if control is not None and control.cancelled:
                                raise _RangeCancelled()
                            if self._cancel.is_set():
                                raise DownloadError("Download cancelled")
                            if self._pause.is_set():
                                raise DownloadPaused("Download paused")
                            chunk = response.read(self.chunk_size)
                            if control is not None and control.cancelled:
                                raise _RangeCancelled()
                            if not chunk:
                                break
                            output.write(chunk)
                            received += len(chunk)
                            attempt_received += len(chunk)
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
                                target_time = throttle_start + attempt_received / rate
                                while True:
                                    remaining = target_time - time.monotonic()
                                    if (
                                        remaining <= 0
                                        or self._cancel.is_set()
                                        or self._pause.is_set()
                                        or (control is not None and control.cancelled)
                                    ):
                                        break
                                    time.sleep(min(remaining, 0.25))
                        output.flush()
                        os.fsync(output.fileno())
                    if received != end - start + 1:
                        raise ConnectionError("Incomplete ranged chunk")
                return
            except _RangeCancelled:
                return
            except DownloadPaused:
                if control is not None and control.cancelled:
                    return
                errors.append(DownloadPaused("Download paused"))
                return
            except DownloadError as exc:
                if control is not None and control.cancelled:
                    return
                errors.append(exc)
                return
            except urllib.error.HTTPError as exc:
                if control is not None and control.cancelled:
                    return
                # Retry only statuses that commonly represent temporary
                # server/load conditions. Retrying permanent 4xx responses
                # just delays a failure that cannot recover on its own.
                retryable = exc.code in {408, 425, 429, 500, 502, 503, 504}
                if exc.code in {429, 503}:
                    with progress_lock:
                        progress["overloaded"] = 1
                    _HOST_CONNECTION_TUNER.report_overload(
                        urlparse(self.url).netloc.lower()
                    )
                if not retryable or attempt == 2 or self._cancel.is_set() or self._pause.is_set():
                    errors.append(exc)
                    return

                delay = self._retry_after_seconds(exc, attempt)
                exc.close()
                if not self._wait_for_retry(delay):
                    if self._pause.is_set():
                        errors.append(DownloadPaused("Download paused"))
                    else:
                        errors.append(DownloadError("Download cancelled"))
                    return
            except (OSError, urllib.error.URLError, http.client.HTTPException) as exc:
                if control is not None and control.cancelled:
                    return
                if attempt == 2 or self._cancel.is_set() or self._pause.is_set():
                    if isinstance(
                        exc,
                        (ConnectionError, TimeoutError, urllib.error.URLError, http.client.HTTPException),
                    ):
                        errors.append(exc)
                    else:
                        errors.append(exc)
                    return
                # Socket failures use the same interruptible backoff as HTTP
                # retries so a long retry delay never blocks pause/cancel.
                if not self._wait_for_retry(0.2 * (attempt + 1)):
                    if self._pause.is_set():
                        errors.append(DownloadPaused("Download paused"))
                    else:
                        errors.append(DownloadError("Download cancelled"))
                    return
            except BaseException as exc:
                if control is not None and control.cancelled:
                    return
                errors.append(exc)
                return

    def _segmented_download(
        self, partial: Path, on_progress: ProgressCallback | None, started: float,
        speedometer: _TransferRate,
    ) -> tuple[int, int] | None:
        """Download byte ranges through a shared chunk queue.

        The manifest binds resumable chunks to the URL and probed representation.
        Workers claim another chunk as soon as they finish, avoiding one large
        fixed range per worker and preserving completed chunks after failures.
        """
        probe = self._probe_range_info()
        if probe is None:
            return None
        total, etag, last_modified = probe
        if total < self.connections * 16 * 1024:
            return None

        plan = partial.with_name(f"{partial.name}.segments.json")
        url_hash = hashlib.sha256(self.url.encode()).hexdigest()
        saved_manifest = None
        try:
            saved_manifest = json.loads(plan.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            pass

        # Reuse a saved range layout only when the representation has a
        # validator suitable for byte-for-byte resume. A weak ETag alone is
        # not sufficient for If-Range; without a strong ETag or Last-Modified,
        # old segments must be fetched again rather than risk mixing versions.
        has_resume_validator = bool(
            (etag and not etag.startswith("W/")) or last_modified
        )
        if not has_resume_validator:
            # Parallel ranges can otherwise combine bytes from different
            # versions of a same-sized resource. Fall back to one response
            # when the server cannot identify the representation reliably.
            for path in partial.parent.glob(f"{partial.name}.seg*"):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            plan.unlink(missing_ok=True)
            return None

        # Reuse a valid saved range layout even when the user changes the
        # connection count. Otherwise a harmless settings change would discard
        # every completed segment and defeat resumability.
        ranges: list[tuple[int, int]] = []
        saved_segment_names: list[str] | None = None
        if (
            isinstance(saved_manifest, dict)
            and saved_manifest.get("version") in {2, 3}
            and saved_manifest.get("url_sha256") == url_hash
            and saved_manifest.get("total") == total
            and saved_manifest.get("etag") == etag
            and saved_manifest.get("last_modified") == last_modified
            and isinstance(saved_manifest.get("ranges"), list)
            and 0 < len(saved_manifest["ranges"]) <= 1_000_000
        ):
            expected_start = 0
            valid_layout = True
            for item in saved_manifest["ranges"]:
                if (
                    not isinstance(item, list)
                    or len(item) != 2
                    or any(type(value) is not int for value in item)
                ):
                    valid_layout = False
                    break
                start, end = item
                if start != expected_start or end < start or end >= total:
                    valid_layout = False
                    break
                ranges.append((start, end))
                expected_start = end + 1
            if not valid_layout or expected_start != total:
                ranges.clear()
            elif saved_manifest.get("version") == 3:
                names = saved_manifest.get("segments")
                if (
                    not isinstance(names, list)
                    or len(names) != len(ranges)
                    or any(
                        not isinstance(name, str)
                        or Path(name).name != name
                        or not name.startswith(f"{partial.name}.seg")
                        for name in names
                    )
                    or len(set(names)) != len(names)
                ):
                    ranges.clear()
                else:
                    saved_segment_names = names

        if not ranges:
            # Keep one spare chunk per worker for load balancing, but avoid
            # multiplying request/connection setup overhead on high-latency
            # servers. The 4 MiB ceiling still bounds individual range files.
            # More, smaller independently resumable chunks reduce the
            # amount of work trapped behind a single slow range at the tail.
            # Four chunks per configured worker provide queue depth for
            # adaptive ramp-up and load balancing without duplicating requests.
            chunk_size = max(
                16 * 1024,
                min(2 * 1024 * 1024, math.ceil(total / (self.connections * 4))),
            )
            ranges = [
                (start, min(start + chunk_size, total) - 1)
                for start in range(0, total, chunk_size)
            ]

        segments = (
            [partial.with_name(name) for name in saved_segment_names]
            if saved_segment_names is not None
            else [
                partial.with_name(f"{partial.name}.seg{index:05d}")
                for index in range(len(ranges))
            ]
        )
        manifest = {
            "version": 3 if saved_segment_names is not None else 2,
            "url_sha256": url_hash,
            "total": total,
            "etag": etag,
            "last_modified": last_modified,
            "ranges": [[start, end] for start, end in ranges],
        }
        if saved_segment_names is not None:
            manifest["segments"] = [path.name for path in segments]

        if saved_manifest != manifest:
            # Orphaned segment files are never trusted without a matching plan.
            for path in partial.parent.glob(f"{partial.name}.seg*"):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
        try:
            temporary_plan = plan.with_name(f"{plan.name}.tmp")
            temporary_plan.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
            os.replace(temporary_plan, plan)
        except OSError:
            for path in partial.parent.glob(f"{partial.name}.seg*"):
                path.unlink(missing_ok=True)
            return None

        resumed = 0
        for (start, end), path in zip(ranges, segments):
            try:
                size = path.stat().st_size
                if size > end - start + 1:
                    path.unlink(missing_ok=True)
                else:
                    resumed += size
            except OSError:
                pass

        progress: dict[str, int] = {"bytes": resumed}
        speedometer.reset(time.monotonic(), resumed)
        last_progress: dict[str, float] = {"at": 0.0}
        progress_lock = threading.Lock()
        errors: list[BaseException] = []
        jobs = _prioritize_range_jobs([
            (start, end, path)
            for (start, end), path in zip(ranges, segments)
            if not (path.exists() and path.stat().st_size == end - start + 1)
        ])
        host = urlparse(self.url).netloc.lower()
        selected_connections = _HOST_CONNECTION_TUNER.select(host, self.connections)
        max_workers = min(selected_connections, len(jobs))
        has_learned_connections = _HOST_CONNECTION_TUNER.has_measurement(
            host, self.connections
        )
        # New origins start conservatively and ramp up. Once an origin has a
        # measured optimum, reuse that proven worker count immediately rather
        # than repeating the same slow warm-up on every subsequent download.
        initial_workers = (
            max_workers
            if self.max_bytes_per_second or has_learned_connections
            else min(2, max_workers)
        )
        controller = AdaptiveConcurrencyController(
            max_workers, initial_connections=initial_workers
        )
        measurement_started = time.monotonic()
        rate = (
            self.max_bytes_per_second / max_workers
            if self.max_bytes_per_second and max_workers
            else 0
        )
        next_job = {"index": 0}
        worker_condition = threading.Condition()
        stop_assigning = threading.Event()
        allowed_workers = {"count": initial_workers}
        active_ranges: dict[int, dict[str, object]] = {}
        recovery_pending = {"value": False}
        recovery_count = {"value": 0}
        max_recoveries = 3

        def worker(worker_index: int) -> None:
            while True:
                with worker_condition:
                    while True:
                        while worker_index >= allowed_workers["count"]:
                            if (
                                stop_assigning.is_set() or errors
                                or self._cancel.is_set() or self._pause.is_set()
                            ):
                                return
                            if (
                                next_job["index"] >= len(jobs)
                                and not active_ranges
                                and not recovery_pending["value"]
                            ):
                                return
                            worker_condition.wait(timeout=0.25)
                        if (
                            stop_assigning.is_set() or errors
                            or self._cancel.is_set() or self._pause.is_set()
                        ):
                            return
                        index = next_job["index"]
                        if index < len(jobs):
                            next_job["index"] += 1
                            start, end, path = jobs[index]
                            control = _RangeRequestControl()
                            try:
                                initial_size = path.stat().st_size
                            except OSError:
                                initial_size = 0
                            active_ranges[worker_index] = {
                                "start": start, "end": end, "path": path,
                                "control": control, "last_size": initial_size,
                                "last_change": time.monotonic(),
                            }
                            break
                        if not active_ranges and not recovery_pending["value"]:
                            return
                        worker_condition.wait(timeout=0.25)

                self._download_range(
                    start, end, path, rate, progress, progress_lock, errors,
                    on_progress, total, last_progress, speedometer, etag, last_modified,
                    control,
                )
                with worker_condition:
                    active_ranges.pop(worker_index, None)
                    worker_condition.notify_all()
                if errors:
                    stop_assigning.set()
                    with worker_condition:
                        worker_condition.notify_all()

        workers = [
            threading.Thread(target=worker, args=(index,), daemon=True)
            for index in range(max_workers)
        ]
        for thread in workers:
            thread.start()

        # Sample actual transfer progress while workers are active. The
        # controller normally changes only admission for queued ranges; the
        # one-shot straggler recovery below is the sole path that cancels and
        # safely re-partitions an active range.
        previous_bytes = progress["bytes"]
        previous_sample_at = time.monotonic()
        overload_seen = False
        while any(thread.is_alive() for thread in workers):
            time.sleep(0.25)
            now = time.monotonic()
            with progress_lock:
                current_bytes = progress["bytes"]
                overloaded = bool(progress.pop("overloaded", 0))
            overload_seen = overload_seen or overloaded
            sample_bytes = max(0, current_bytes - previous_bytes)
            elapsed_sample = max(0.001, now - previous_sample_at)
            if now - previous_sample_at >= 1.0:
                if not self.max_bytes_per_second and (not errors or overloaded):
                    new_limit = controller.observe(
                        sample_bytes / elapsed_sample,
                        sample_bytes,
                        overloaded=overloaded,
                    )
                    with worker_condition:
                        if new_limit != allowed_workers["count"]:
                            allowed_workers["count"] = new_limit
                            worker_condition.notify_all()
                previous_bytes = current_bytes
                previous_sample_at = now

            # Split one stalled range only after all queued work drains.
            # Stop its request first, preserve its durable prefix, then publish
            # a new manifest before scheduling non-overlapping child ranges.
            candidate = None
            with worker_condition:
                if (
                    self._recover_slow_ranges
                    and recovery_count["value"] < max_recoveries
                    and not recovery_pending["value"]
                    and not self.max_bytes_per_second
                    and not overload_seen
                    and not errors
                    and not self._cancel.is_set()
                    and not self._pause.is_set()
                    and max_workers >= 2
                    and next_job["index"] >= len(jobs)
                    and len(active_ranges) == 1
                ):
                    worker_id, active = next(iter(active_ranges.items()))
                    active_path = active["path"]
                    if (
                        active_path in segments
                        and not active["control"].cancelled
                    ):
                        try:
                            current_size = active_path.stat().st_size
                        except OSError:
                            current_size = 0
                        if current_size != active["last_size"]:
                            active["last_size"] = current_size
                            active["last_change"] = now
                        elif (
                            now - float(active["last_change"]) >= 1.25
                            and int(active["end"]) - int(active["start"]) + 1 - current_size
                            >= 128 * 1024
                        ):
                            recovery_pending["value"] = True
                            candidate = (worker_id, active)

            if candidate is not None:
                worker_id, active = candidate
                control = active["control"]
                assert isinstance(control, _RangeRequestControl)
                control.cancel()
                with worker_condition:
                    deadline = time.monotonic() + self.timeout
                    while worker_id in active_ranges and time.monotonic() < deadline:
                        worker_condition.wait(timeout=0.05)
                    request_stopped = worker_id not in active_ranges
                try:
                    if not request_stopped:
                        errors.append(DownloadError(
                            "A stalled range request could not be stopped safely"
                        ))
                        stop_assigning.set()
                    elif self._cancel.is_set() or self._pause.is_set():
                        pass
                    else:
                        original_start = int(active["start"])
                        original_end = int(active["end"])
                        original_path = active["path"]
                        original_length = original_end - original_start + 1
                        try:
                            prefix_size = original_path.stat().st_size
                        except OSError:
                            prefix_size = 0
                        remaining = original_length - prefix_size
                        minimum_child = 64 * 1024
                        if remaining >= minimum_child * 2 and prefix_size <= original_length:
                            if original_path.exists():
                                with original_path.open("rb") as prefix_file:
                                    os.fsync(prefix_file.fileno())
                            first_length = max(prefix_size, original_length // 2)
                            first_length = min(first_length, original_length - minimum_child)
                            split_end = original_start + first_length - 1
                            second_start = split_end + 1
                            second_path = partial.with_name(
                                f"{partial.name}.seg{len(segments):05d}"
                            )
                            # This path is not referenced by the current manifest;
                            # never trust an orphan left by an interrupted older run.
                            second_path.unlink(missing_ok=True)
                            if hasattr(os, "O_DIRECTORY"):
                                directory_fd = os.open(
                                    plan.parent, os.O_RDONLY | os.O_DIRECTORY
                                )
                                try:
                                    os.fsync(directory_fd)
                                finally:
                                    os.close(directory_fd)
                            range_index = segments.index(original_path)
                            updated_ranges = list(ranges)
                            updated_ranges[range_index] = (original_start, split_end)
                            updated_ranges.insert(range_index + 1, (second_start, original_end))
                            updated_segments = list(segments)
                            updated_segments.insert(range_index + 1, second_path)
                            updated_manifest = dict(manifest)
                            updated_manifest["version"] = 3
                            updated_manifest["ranges"] = [
                                [range_start, range_end]
                                for range_start, range_end in updated_ranges
                            ]
                            updated_manifest["segments"] = [
                                segment.name for segment in updated_segments
                            ]
                            temporary_plan = plan.with_name(f"{plan.name}.recovery.tmp")
                            with temporary_plan.open("w", encoding="utf-8") as manifest_file:
                                json.dump(updated_manifest, manifest_file, sort_keys=True)
                                manifest_file.write("\n")
                                manifest_file.flush()
                                os.fsync(manifest_file.fileno())
                            os.replace(temporary_plan, plan)
                            if hasattr(os, "O_DIRECTORY"):
                                directory_fd = os.open(plan.parent, os.O_RDONLY | os.O_DIRECTORY)
                                try:
                                    os.fsync(directory_fd)
                                finally:
                                    os.close(directory_fd)
                            ranges[:] = updated_ranges
                            segments[:] = updated_segments
                            manifest.clear()
                            manifest.update(updated_manifest)
                            jobs.extend(_prioritize_range_jobs([
                                (original_start, split_end, original_path),
                                (second_start, original_end, second_path),
                            ]))
                            recovery_count["value"] += 1
                            with worker_condition:
                                allowed_workers["count"] = max(2, allowed_workers["count"])
                                worker_condition.notify_all()
                        else:
                            # The range may have advanced between the stall
                            # sample and cancellation. Requeue its exact
                            # remainder instead of leaving a cancelled hole.
                            jobs.append((original_start, original_end, original_path))
                            recovery_count["value"] += 1
                except OSError as exc:
                    errors.append(DownloadError(f"Unable to persist slow-range recovery: {exc}"))
                    stop_assigning.set()
                finally:
                    with worker_condition:
                        recovery_pending["value"] = False
                        worker_condition.notify_all()

        for thread in workers:
            thread.join()

        if self._cancel.is_set():
            self._set_state("cancelled")
            raise DownloadError("Download cancelled")
        if self._pause.is_set() or any(isinstance(error, DownloadPaused) for error in errors):
            self._set_state("paused")
            raise DownloadPaused("Download paused")
        if errors:
            self._set_state("failed")
            error = errors[0]
            message = f"Segmented download failed: {error}"
            source_failures = (
                DownloadSourceError,
                urllib.error.HTTPError,
                urllib.error.URLError,
                http.client.HTTPException,
                ConnectionError,
                TimeoutError,
            )
            if all(isinstance(item, source_failures) for item in errors):
                raise DownloadSourceError(message) from error
            raise DownloadError(message) from error

        for (start, end), path in zip(ranges, segments):
            if not path.exists() or path.stat().st_size != end - start + 1:
                self._set_state("failed")
                raise DownloadError("Incomplete ranged chunk; completed chunks were preserved")

        # Compare only complete trials where every selected worker could run.
        downloaded_bytes = max(0, progress["bytes"] - resumed)
        elapsed = time.monotonic() - measurement_started
        if (
            max_workers == selected_connections
            and controller.best_bytes_per_second is not None
            and downloaded_bytes >= 256 * 1024
            and elapsed >= 0.05
        ):
            _HOST_CONNECTION_TUNER.observe(
                host, controller.best_connections, controller.best_bytes_per_second
            )

        with partial.open("wb") as output:
            for path in segments:
                with path.open("rb") as source:
                    while chunk := source.read(self.chunk_size):
                        output.write(chunk)
            output.flush()
            os.fsync(output.fileno())
        if partial.stat().st_size != total:
            self._set_state("failed")
            raise DownloadError("Assembled download has the wrong size")
        for path in segments:
            path.unlink(missing_ok=True)
        plan.unlink(missing_ok=True)
        return total, total

    def _target_filename(self) -> str:
        filename = filename_from_url(self.url)
        if self.filename:
            suffix = Path(filename).suffix
            filename = self.filename + suffix if suffix and not Path(self.filename).suffix else self.filename
        return filename

    @output_path_reservation(lambda task: task._target_filename())
    def run(self, on_progress: ProgressCallback | None = None) -> Path:
        """Perform the transfer. Call from a worker thread, not the GTK thread."""
        # Claim the task atomically before touching its shared partial files.
        with self._state_lock:
            if self._state != "queued" or self._started:
                raise DownloadError(f"Task cannot start from state {self._state!r}")
            self._started = True
            if self._cancel.is_set():
                self._state = "cancelled"
                raise DownloadError("Download cancelled before start")
            if self._pause.is_set():
                self._state = "paused"
                raise DownloadPaused("Download paused before start")

        self.destination.mkdir(parents=True, exist_ok=True)
        filename = filename_from_url(self.url)
        if self.filename:
            suffix = Path(filename).suffix
            filename = self.filename + suffix if suffix and not Path(self.filename).suffix else self.filename
        target = self._reserved_output_path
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
                        validator = ("ETag", etag)
                    elif modified:
                        validator = ("Last-Modified", modified)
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
        if on_progress:
            # Persist both reserved output and resumable partial paths before
            # the first request so a crash during finalization is reconcilable.
            on_progress(DownloadProgress(received, total, 0.0, "starting"))
        segmented: tuple[int, int] | None = None
        try:
            if self.connections > 1 and offset == 0:
                segmented = self._segmented_download(partial, on_progress, started, speedometer)
                speedometer_started = segmented is not None
                if segmented is not None:
                    total, received = segmented
        except DownloadPaused:
            self._set_state("paused")
            raise
        except DownloadSourceError as exc:
            # A representation can change between the initial range probe and
            # a worker request. Never assemble mixed-version chunks. Discard
            # the segmented plan and retry as one ordinary full response.
            safe_fallback_markers = (
                "representation",
                "ETag changed",
                "Last-Modified changed",
                "invalid Content-Range",
                "different representation",
                "ignored a ranged request",
                "Content-Length does not match",
            )
            if not any(marker in str(exc) for marker in safe_fallback_markers):
                self._set_state("failed")
                raise
            for path in partial.parent.glob(f"{partial.name}.seg*"):
                path.unlink(missing_ok=True)
            partial.with_name(f"{partial.name}.segments.json").unlink(missing_ok=True)
            offset = 0
            received = 0
            total = None
            speedometer.reset(time.monotonic(), 0)
            segmented = None
        except DownloadError:
            if self.state not in {"cancelled", "paused"}:
                self._set_state("failed")
            raise
        except OSError as exc:
            self._set_state("failed")
            raise DownloadError(f"File or network I/O error: {exc}") from exc

        try:
            if segmented is None:
                body_retry_attempts = 0
                while True:
                    headers = self._request_headers({"User-Agent": self.user_agent, "Accept-Encoding": "identity"})
                    if offset:
                        headers["Range"] = f"bytes={offset}-"
                        if validator is not None:
                            headers["If-Range"] = validator[1]
                    request = urllib.request.Request(self.url, headers=headers)

                    with self._track_single_response(self._open_with_retry(request)) as response:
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
                            raise DownloadSourceError(f"Unexpected HTTP status: {status}")

                        append = offset > 0 and status == 206
                        if status == 206 and offset == 0:
                            raise DownloadSourceError(
                                "Server returned HTTP 206 without a requested byte range"
                            )
                        if offset and status == 200:
                            # If-Range failed or Range was ignored: discard old bytes.
                            offset = 0
                            received = 0
                        elif offset and status != 206:
                            raise DownloadSourceError(
                                f"Server cannot resume this download (HTTP {status})"
                            )

                        range_end: int | None = None
                        if append:
                            content_range = response.headers.get("Content-Range", "")
                            range_match = re.fullmatch(
                                r"bytes (\d+)-(\d+)/(\d+)", content_range
                            )
                            if range_match is None:
                                raise DownloadSourceError(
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
                                raise DownloadSourceError(
                                    "Server returned an inconsistent Content-Range for resume"
                                )
                            total = range_total
                            # Compare only the validator kind we sent. A 206
                            # already proves If-Range matched, so servers that
                            # do not echo the header remain resumable; a present
                            # but different value means the representation changed.
                            response_validator = (
                                response.headers.get(validator[0])
                                if validator is not None else None
                            )
                            if (
                                validator is not None
                                and response_validator is not None
                                and response_validator != validator[1]
                            ):
                                raise DownloadSourceError(
                                    "Server representation validator changed during resume"
                                )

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
                                    validator = ("ETag", etag)
                                elif last_modified:
                                    validator = ("Last-Modified", last_modified)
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
                                raise DownloadSourceError("Server returned an invalid Content-Length")
                            response_length = int(content_length)

                        if append:
                            segment_length = range_end - range_start + 1
                            if (
                                response_length is not None
                                and response_length != segment_length
                            ):
                                raise DownloadSourceError(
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
                        retry_body = False
                        with partial.open(mode) as output:
                            while True:
                                if self._cancel.is_set():
                                    self._set_state("cancelled")
                                    raise DownloadError("Download cancelled")
                                if self._pause.is_set():
                                    self._set_state("paused")
                                    raise DownloadPaused("Download paused")
                                try:
                                    chunk = response.read(self.chunk_size)
                                except (OSError, urllib.error.URLError, http.client.HTTPException) as exc:
                                    # IncompleteRead can carry bytes that were read from the
                                    # socket before the connection failed. Persist them before
                                    # calculating the next safe resume offset.
                                    pending = getattr(exc, "partial", b"")
                                    if pending:
                                        output.write(pending)
                                        received += len(pending)
                                        segment_received += len(pending)
                                    output.flush()
                                    os.fsync(output.fileno())
                                    # A pause/cancel deliberately closes the active
                                    # response to wake a blocked read. Preserve any
                                    # bytes carried by the exception, then stop
                                    # without treating the user action as a retryable
                                    # network failure.
                                    if self._pause.is_set():
                                        self._set_state("paused")
                                        raise DownloadPaused("Download paused") from exc
                                    if self._cancel.is_set():
                                        self._set_state("cancelled")
                                        raise DownloadError("Download cancelled") from exc
                                    if body_retry_attempts >= 2:
                                        raise
                                    body_retry_attempts += 1
                                    if validator is not None:
                                        offset = received
                                    else:
                                        # Without a stable representation validator, never
                                        # append after a broken response: restart from byte 0.
                                        offset = 0
                                        received = 0
                                    if not self._wait_for_retry(0.2 * body_retry_attempts):
                                        if self._pause.is_set():
                                            self._set_state("paused")
                                            raise DownloadPaused("Download paused") from exc
                                        self._set_state("cancelled")
                                        raise DownloadError("Download cancelled") from exc
                                    retry_body = True
                                    break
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

                        if retry_body:
                            continue
                        expected_response = (
                            range_end - range_start + 1 if append else total
                        )
                        actual_response = segment_received if append else received
                        if expected_response is not None and actual_response != expected_response:
                            if body_retry_attempts >= 2:
                                raise DownloadSourceError(
                                    f"Incomplete response: expected {expected_response} bytes, received {actual_response}"
                                )
                            body_retry_attempts += 1
                            if validator is not None:
                                offset = received
                            else:
                                offset = 0
                                received = 0
                            if not self._wait_for_retry(0.2 * body_retry_attempts):
                                if self._pause.is_set():
                                    self._set_state("paused")
                                    raise DownloadPaused("Download paused")
                                self._set_state("cancelled")
                                raise DownloadError("Download cancelled")
                            continue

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
                            raise DownloadSourceError(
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
            raise DownloadSourceError(f"HTTP error {exc.code}: {exc.reason}") from exc
        except urllib.error.URLError as exc:
            self._set_state("failed")
            raise DownloadSourceError(f"Network error: {exc.reason}") from exc
        except http.client.HTTPException as exc:
            self._set_state("failed")
            raise DownloadSourceError(f"HTTP protocol error: {exc}") from exc
        except (ConnectionError, TimeoutError) as exc:
            self._set_state("failed")
            raise DownloadSourceError(f"Network error: {exc}") from exc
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
