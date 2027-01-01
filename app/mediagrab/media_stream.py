"""FFmpeg-backed HLS/DASH download task with optional external tracks."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from mediagrab.checksum import ChecksumMismatchError, parse_expected_checksum, verify_file
from mediagrab.downloader import DownloadError, DownloadSourceError, DownloadProgress, filename_from_url, output_path_reservation, safe_output_filename
from mediagrab.diagnostics import get_logger, log_event

_LOG = get_logger("media_stream")

ProgressCallback = Callable[[DownloadProgress], None]
_OUTPUT_FORMATS = {"mkv": "matroska", "mp4": "mp4", "m4a": "mp4", "vtt": "webvtt"}


def _process_start_identity(pid: int) -> str | None:
    """Read Linux process start ticks so persisted child PIDs resist reuse."""
    try:
        stat_line = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
        return stat_line[stat_line.rfind(")") + 2:].split()[19]
    except (OSError, IndexError, UnicodeError):
        return None


def _safe_ffmpeg_stderr(lines: list[str]) -> str:
    """Return a bounded FFmpeg diagnostic without leaking signed media URLs."""
    text = " ".join(line.strip() for line in lines if line.strip())
    text = re.sub(r"https?://\S+", "[media URL redacted]", text)
    return text[-4000:]

def _classify_ffmpeg_failure(stderr: str) -> tuple[str, str]:
    """Classify only explicit FFmpeg diagnostics; never infer cause from exit code."""
    diagnostic = stderr.lower()
    http_codes = {
        int(code) for code in re.findall(
            r"(?:http error|server returned)\s+(\d{3})",
            diagnostic,
        )
    }
    if http_codes & {401, 403}:
        return ("authentication", "The media server denied access. The page may require a browser session or the selected media URL may not carry the required authorization.")
    if http_codes & {404, 410}:
        return ("missing_or_expired", "The media resource was not found or is no longer available. Re-scan the page to obtain a fresh media URL.")
    if 429 in http_codes or any(500 <= code <= 599 for code in http_codes):
        return ("server_or_rate_limit", "The media server is temporarily refusing requests or is unavailable. Wait before retrying; repeated retries may make rate limiting worse.")
    if any(token in diagnostic for token in (
        "connection refused", "connection reset", "network is unreachable",
        "temporary failure in name resolution", "name or service not known",
        "operation timed out", "i/o timeout", "connection timed out",
    )):
        return ("network", "A network or DNS failure interrupted the stream. Check connectivity and retry.")
    if any(token in diagnostic for token in (
        "invalid data found when processing input", "could not find codec parameters",
        "playlist parsing failed", "failed to parse",
    )):
        return ("invalid_media_data", "FFmpeg could not parse the supplied media data. The manifest may be malformed, incomplete, or unsupported; re-scan the page and verify the selected stream.")
    if any(token in diagnostic for token in (
        "could not write header", "muxer does not support", "codec not currently supported",
        "not currently supported in container", "could not find tag for codec",
    )):
        return ("container_incompatibility", "The selected streams are not compatible with the chosen output container. Try MKV, or choose a different audio/subtitle combination. MediaGrab does not re-encode streams to force compatibility.")
    return ("unknown", "The FFmpeg diagnostic does not identify the cause. Check the full diagnostic below before changing stream selection or retrying.")


def _validate_http_url(url: str, label: str = "URL") -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"{label} must be a valid HTTP(S) URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(f"{label}s with embedded credentials are not accepted")


def _safe_source_referer(source_page_url: str | None, target_url: str) -> str | None:
    """Sanitize the originating page URL before using it as an HTTP Referer."""
    if not source_page_url:
        return None
    try:
        from urllib.parse import urlunsplit
        source = urlparse(source_page_url)
        target = urlparse(target_url)
        if (
            source.scheme not in {"http", "https"} or not source.hostname
            or source.username is not None or source.password is not None
            or target.scheme not in {"http", "https"} or not target.hostname
            or target.username is not None or target.password is not None
            or (source.scheme == "https" and target.scheme == "http")
            or (source.scheme == target.scheme and source.netloc == target.netloc and source.path == target.path)
        ):
            return None
        return urlunsplit((source.scheme, source.netloc, source.path or "/", "", ""))
    except (TypeError, ValueError):
        return None


def build_ffmpeg_command(
    ffmpeg_path: str,
    video_url: str,
    temporary_output: str | Path,
    *,
    audio_url: str | None = None,
    subtitle_url: str | None = None,
    output_format: str = "mkv",
    dash_video_stream_index: int | None = None,
    audio_only: bool = False,
    proxy_url: str | None = None,
    source_page_url: str | None = None,
) -> list[str]:
    """Build a stream-copy command for a supported output container."""
    if output_format not in _OUTPUT_FORMATS:
        raise ValueError("output_format must be 'mkv', 'mp4', 'm4a' or 'vtt'")
    if audio_only:
        output_format = "m4a"
    if dash_video_stream_index is not None and (isinstance(dash_video_stream_index, bool) or not isinstance(dash_video_stream_index, int) or dash_video_stream_index < 0):
        raise ValueError("dash_video_stream_index must be a non-negative integer or null")
    _validate_http_url(video_url, "Video URL")
    if audio_url:
        _validate_http_url(audio_url, "Audio URL")
    if subtitle_url:
        _validate_http_url(subtitle_url, "Subtitle URL")

    command = [
        ffmpeg_path, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-stats_period", "0.5", "-progress", "pipe:1",
    ]

    def add_http_input(url: str) -> None:
        # FFmpeg retries transient HTTP/network failures for each manifest,
        # playlist, segment, and selected external track. These are input
        # options, so they must appear immediately before each -i.
        command.extend([
            "-rw_timeout", "15000000",
            "-reconnect", "1",
            "-reconnect_streamed", "1",
            "-reconnect_on_network_error", "1",
            "-reconnect_on_http_error", "429,5xx",
            "-reconnect_delay_max", "10",
            "-reconnect_max_retries", "5",
            "-respect_retry_after", "1",
        ])
        if proxy_url:
            command.extend(["-http_proxy", proxy_url])
        referer = _safe_source_referer(source_page_url, url)
        if referer:
            command.extend(["-referer", referer])
        command.extend(["-i", url])

    add_http_input(video_url)
    next_input = 1
    audio_index: int | None = None
    subtitle_index: int | None = None
    if audio_url:
        audio_index = next_input
        add_http_input(audio_url)
        next_input += 1
    if subtitle_url:
        subtitle_index = next_input
        add_http_input(subtitle_url)

    # Explicit selections replace that media type from the video input. Mapping
    # all of input 0 as well would silently include duplicate/default audio or
    # subtitle streams alongside the user's selected track.
    if output_format == "vtt":
        command.extend(["-map", "0:s:0?"])
    elif audio_only:
        command.extend(["-map", f"{audio_index}:a:0?" if audio_index is not None else "0:a?"])
    elif dash_video_stream_index is not None:
        command.extend(["-map", "0:" + str(dash_video_stream_index), "-map", "0:a?", "-map", "0:s?"])
    elif audio_index is None and subtitle_index is None:
        # Real-world manifests can expose data streams alongside A/V. Mapping
        # all of input 0 makes the Matroska/MP4 muxer fail on those streams.
        command.extend(["-map", "0:v?", "-map", "0:a?", "-map", "0:s?"])
    else:
        command.extend(["-map", "0:v?"])
        if audio_index is None:
            command.extend(["-map", "0:a?"])
        else:
            command.extend(["-map", f"{audio_index}:a:0?"])
        if subtitle_index is None:
            command.extend(["-map", "0:s?"])
        else:
            command.extend(["-map", f"{subtitle_index}:s:0?"])

    if output_format == "mp4" and subtitle_url:
        command.extend(["-c", "copy", "-c:s", "mov_text"])
    else:
        command.extend(["-c", "copy"])
    command.extend(["-f", _OUTPUT_FORMATS[output_format], "-n", str(temporary_output)])
    return command


class MediaStreamTask:
    """Download a stream with FFmpeg, optional selected tracks, cancellation and safe finalize."""

    def __init__(
        self,
        url: str,
        destination: str | Path,
        *,
        audio_url: str | None = None,
        subtitle_url: str | None = None,
        ffmpeg_path: str | None = None,
        expected_checksum: str | None = None,
        output_format: str = "mkv",
        dash_video_stream_index: int | None = None,
        filename: str | None = None,
        proxy_url: str | None = None,
        audio_only: bool = False,
        source_page_url: str | None = None,
    ) -> None:
        _validate_http_url(url)
        if output_format not in _OUTPUT_FORMATS:
            raise ValueError("output_format must be 'mkv', 'mp4', 'm4a' or 'vtt'")
        if dash_video_stream_index is not None and (isinstance(dash_video_stream_index, bool) or not isinstance(dash_video_stream_index, int) or dash_video_stream_index < 0):
            raise ValueError("dash_video_stream_index must be a non-negative integer or null")
        if audio_url:
            _validate_http_url(audio_url, "Audio URL")
        if subtitle_url:
            _validate_http_url(subtitle_url, "Subtitle URL")
        self.url = url
        self.audio_url = audio_url or None
        self.subtitle_url = subtitle_url or None
        self.destination = Path(destination)
        if expected_checksum is not None:
            parse_expected_checksum(expected_checksum)
        self.expected_checksum = expected_checksum
        self.output_format = output_format
        self.filename = safe_output_filename(filename) if filename else None
        self.proxy_url = proxy_url or None
        self.source_page_url = source_page_url or None
        self.audio_only = audio_only
        self.dash_video_stream_index = dash_video_stream_index
        self.ffmpeg_path = ffmpeg_path or shutil.which("ffmpeg")
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._started = False
        self._process_lock = threading.Lock()
        self._process: subprocess.Popen[str] | None = None
        self.process_pid: int | None = None
        self.process_started: str | None = None
        self.partial_path: Path | None = None
        self._state = "queued"
        if not self.ffmpeg_path:
            raise ValueError("FFmpeg is required for HLS/DASH downloads; install it with: sudo dnf install ffmpeg")

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    def _set_state(self, value: str) -> None:
        with self._lock:
            self._state = value

    @staticmethod
    def _terminate_process(process: subprocess.Popen[str]) -> None:
        try:
            if process.poll() is None:
                process.terminate()
        except OSError:
            # The process may have exited between poll() and terminate().
            return

        def force_kill_if_needed() -> None:
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                except OSError:
                    pass
            except OSError:
                pass

        # Escalate outside the GTK thread if FFmpeg ignores SIGTERM.
        threading.Thread(
            target=force_kill_if_needed,
            daemon=True,
            name="mediagrab-ffmpeg-stop",
        ).start()

    def cancel(self) -> None:
        self._cancel.set()
        with self._process_lock:
            process = self._process
        if process is not None:
            self._terminate_process(process)

    def _target_filename(self) -> str:
        original = filename_from_url(self.url)
        stem = Path(original).stem or "media"
        if self.filename:
            stem = Path(self.filename).stem or "media"
        extension = "m4a" if self.audio_only else self.output_format
        return f"{stem}.{extension}"

    @output_path_reservation(lambda task: task._target_filename())
    def run(self, on_progress: ProgressCallback | None = None) -> Path:
        # Claim this task atomically. Checking state and changing it later
        # leaves a window in which concurrent callers can both launch FFmpeg.
        with self._lock:
            if self._state != "queued" or self._started:
                raise DownloadError(f"Task cannot start from state {self._state!r}")
            self._started = True
            if self._cancel.is_set():
                self._state = "cancelled"
                raise DownloadError("Download cancelled before start")

        self.destination.mkdir(parents=True, exist_ok=True)
        target = self._reserved_output_path
        temporary = self.destination / f".{target.stem}.mediagrab-part.{self.output_format}"
        self.partial_path = temporary
        if temporary.exists():
            try:
                temporary.unlink()
            except OSError as exc:
                self._set_state("failed")
                raise DownloadError(f"Could not clear previous incomplete stream output: {exc}") from exc

        command = build_ffmpeg_command(
            self.ffmpeg_path, self.url, temporary,
            audio_url=self.audio_url, subtitle_url=self.subtitle_url,
            output_format=self.output_format,
            dash_video_stream_index=self.dash_video_stream_index,
            audio_only=self.audio_only,
            proxy_url=self.proxy_url,
            source_page_url=self.source_page_url,
        )
        self._set_state("downloading")
        if on_progress:
            # Publish the deterministic temporary path before FFmpeg starts so
            # the service can checkpoint it even if FFmpeg emits no progress.
            on_progress(DownloadProgress(0, None, 0.0, "starting"))
        started = time.monotonic()
        last_bytes = 0
        last_time = started
        process: subprocess.Popen[str] | None = None
        stderr_lines: list[str] = []
        stderr_reader: threading.Thread | None = None
        try:
            process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding="utf-8",
                errors="replace", bufsize=1, start_new_session=True,
                env={**os.environ, **({"http_proxy": self.proxy_url, "https_proxy": self.proxy_url} if self.proxy_url else {})},
            )
            stderr_stream = getattr(process, "stderr", None)
            if stderr_stream is not None:
                def collect_stderr() -> None:
                    for diagnostic_line in stderr_stream:
                        stderr_lines.append(diagnostic_line.rstrip())
                        if len(stderr_lines) > 80:
                            del stderr_lines[:-80]
                stderr_reader = threading.Thread(
                    target=collect_stderr, name="mediagrab-ffmpeg-stderr", daemon=True,
                )
                stderr_reader.start()
            with self._process_lock:
                self._process = process
                self.process_pid = getattr(process, "pid", None)
                self.process_started = (
                    _process_start_identity(self.process_pid)
                    if isinstance(self.process_pid, int) and self.process_pid > 0
                    else None
                )
            if on_progress:
                on_progress(DownloadProgress(0, None, 0.0, "starting"))
            log_event(_LOG, "ffmpeg_process_started", pid=os.getpid(), ppid=os.getppid(), ffmpeg_pid=getattr(process, "pid", None), output_name=target.name, url=self.url)
            if self._cancel.is_set():
                self._terminate_process(process)
            assert process.stdout is not None
            for line in process.stdout:
                if self._cancel.is_set():
                    process.terminate()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                    self._set_state("cancelled")
                    raise DownloadError("Stream download cancelled")
                key, separator, value = line.strip().partition("=")
                if separator and key == "total_size" and value.isdigit() and on_progress:
                    current = int(value)
                    now = time.monotonic()
                    speed = max(0, current - last_bytes) / max(now - last_time, 0.001)
                    on_progress(DownloadProgress(current, None, speed, "downloading"))
                    last_bytes, last_time = current, now
            return_code = process.wait()
            if stderr_reader is not None:
                stderr_reader.join(timeout=2)
            stderr_summary = _safe_ffmpeg_stderr(stderr_lines)
            log_event(
                _LOG, "ffmpeg_process_exited", pid=os.getpid(),
                ffmpeg_pid=getattr(process, "pid", None), return_code=return_code,
                stderr=stderr_summary, output_name=target.name, url=self.url,
            )
            if self._cancel.is_set():
                self._set_state("cancelled")
                raise DownloadError("Stream download cancelled")
            if return_code != 0:
                self._set_state("failed")
                failure_kind, guidance = _classify_ffmpeg_failure(stderr_summary)
                log_event(
                    _LOG, "ffmpeg_failure_classified", pid=os.getpid(),
                    ffmpeg_pid=getattr(process, "pid", None),
                    return_code=return_code, failure_kind=failure_kind,
                    output_name=target.name,
                )
                detail = f" FFmpeg says: {stderr_summary}" if stderr_summary else ""
                error_message = (
                    f"FFmpeg could not download this stream (exit code {return_code}; "
                    f"diagnostic: {failure_kind}). {guidance}{detail}"
                )
                # Only source-specific HTTP failures should advance an explicitly
                # configured mirror. Rate limits, network errors, malformed media,
                # and muxer failures keep their own retry/failure semantics.
                error_type = (
                    DownloadSourceError
                    if failure_kind in {"authentication", "missing_or_expired"}
                    else DownloadError
                )
                raise error_type(error_message)
            if not temporary.is_file() or temporary.stat().st_size == 0:
                self._set_state("failed")
                raise DownloadError("FFmpeg finished without producing a media file")
            if target.exists():
                self._set_state("failed")
                raise DownloadError(f"Destination already exists: {target}")
            if self.expected_checksum is not None:
                try:
                    verify_file(temporary, self.expected_checksum)
                except (ChecksumMismatchError, OSError) as exc:
                    raise DownloadError(f"Checksum verification failed: {exc}") from exc
            os.replace(temporary, target)
            self._set_state("completed")
            if on_progress:
                size = target.stat().st_size
                elapsed = max(time.monotonic() - started, 0.001)
                on_progress(DownloadProgress(size, size, size / elapsed, "completed"))
            return target
        except DownloadError:
            if self.state != "cancelled":
                self._set_state("failed")
            raise
        except FileNotFoundError as exc:
            self._set_state("failed")
            raise DownloadError("FFmpeg executable was not found; install FFmpeg and retry") from exc
        except OSError as exc:
            self._set_state("failed")
            raise DownloadError(f"Could not run FFmpeg: {exc}") from exc
        finally:
            if process is not None and process.poll() is None:
                log_event(_LOG, "ffmpeg_process_forced_cleanup", pid=os.getpid(), ffmpeg_pid=getattr(process, "pid", None), output_name=target.name, url=self.url)
                process.kill()
                process.wait()
            if self.state != "completed":
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
            with self._process_lock:
                if self._process is process:
                    self._process = None
            self.partial_path = None
