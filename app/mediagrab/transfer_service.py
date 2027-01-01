"""Independent user-session transfer service for MediaGrab.

The service owns transfer workers and their FFmpeg children. The GTK process
communicates over a private Unix-domain socket and may exit independently.
"""
from __future__ import annotations

import errno
import json
import os
import signal
import socket
import stat
import threading
import time
from pathlib import Path
from typing import Any

from mediagrab.checksum import ChecksumMismatchError, verify_file
from mediagrab.downloader import DownloadError, DownloadPaused, DownloadSourceError
from mediagrab.task_factory import create_download_task
from mediagrab.task_manager import TaskManager
from mediagrab.diagnostics import configure_logging, default_diagnostics_path, get_logger, log_event

_PROTOCOL_VERSION = 1
_MAX_MESSAGE = 1024 * 1024
_LOCK = threading.RLock()
_LOG = get_logger("transfer_service")


def runtime_dir() -> Path:
    configured = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if configured and Path(configured).is_absolute():
        root = Path(configured) / "mediagrab"
    else:
        state = os.environ.get("XDG_STATE_HOME", "").strip()
        base = Path(state) if state and Path(state).is_absolute() else Path.home() / ".local" / "state"
        root = base / "mediagrab" / "runtime"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    if root.stat().st_uid != os.getuid():
        raise PermissionError("MediaGrab runtime directory is not owned by this user")
    return root


def socket_path() -> Path:
    return runtime_dir() / "service.sock"


def _process_start_identity(pid: int) -> str | None:
    """Return Linux /proc start-time ticks, resistant to PID reuse."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    try:
        stat_line = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
        # comm is parenthesized and may itself contain spaces or parentheses.
        fields = stat_line[stat_line.rfind(")") + 2:].split()
        return fields[19]  # field 22 overall: process start time since boot
    except (OSError, IndexError, UnicodeError):
        return None


def _stop_matching_ffmpeg(pid: int, started: str, temporary_path: str | None) -> bool:
    """Stop only the exact FFmpeg child, using a pidfd to prevent PID-reuse races."""
    if not temporary_path or _process_start_identity(pid) != started:
        return False
    pidfd_open = getattr(os, "pidfd_open", None)
    pidfd_send_signal = getattr(signal, "pidfd_send_signal", None)
    # If the kernel/runtime cannot pin a process identity, leave it untouched.
    if not callable(pidfd_open) or not callable(pidfd_send_signal):
        return False
    proc = Path(f"/proc/{pid}")
    try:
        executable = os.path.basename(os.readlink(proc / "exe"))
        arguments = (proc / "cmdline").read_bytes().split(b"\0")
    except OSError:
        return False
    if executable not in {"ffmpeg", "ffmpeg_g"}:
        return False
    if os.fsencode(temporary_path) not in arguments:
        return False
    try:
        pidfd = pidfd_open(pid, 0)
    except OSError:
        return False
    try:
        # The pidfd now pins the process object. Recheck its /proc identity
        # before signalling in case the numeric PID changed before pidfd_open.
        if _process_start_identity(pid) != started:
            return False
        try:
            pidfd_send_signal(pidfd, signal.SIGTERM, None, 0)
        except ProcessLookupError:
            return True
        except OSError:
            return False
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            if _process_start_identity(pid) != started:
                return True
            time.sleep(0.05)
        # pidfd_send_signal targets the pinned process even if its PID is reused.
        try:
            pidfd_send_signal(pidfd, signal.SIGKILL, None, 0)
        except ProcessLookupError:
            pass
        except OSError:
            return False
        return True
    finally:
        os.close(pidfd)


def _remove_stale_ffmpeg_output(path: str | None) -> bool:
    """Remove only a user-owned regular MediaGrab FFmpeg temporary output."""
    if not path:
        return False
    candidate = Path(path)
    if ".mediagrab-part." not in candidate.name:
        return False
    try:
        metadata = candidate.lstat()
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid():
            return False
        candidate.unlink()
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return False


def _recovered_completed_output(task: dict[str, Any]) -> tuple[str, int] | None:
    """Recognize an atomic final rename that happened just before service death."""
    final_path = task.get("final_path")
    temporary_path = task.get("temporary_path")
    if not isinstance(final_path, str) or not final_path:
        return None
    if not isinstance(temporary_path, str) or not temporary_path:
        return None
    child_pid = task.get("child_process_pid")
    child_started = task.get("child_process_started")
    if (
        isinstance(child_pid, int) and child_pid > 0
        and isinstance(child_started, str) and child_started
        and _process_start_identity(child_pid) == child_started
    ):
        # A live FFmpeg child cannot have completed its final atomic rename.
        return None
    target = Path(final_path)
    partial = Path(temporary_path)
    try:
        if partial.exists() or partial.is_symlink():
            return None
        metadata = target.lstat()
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid != os.getuid()
        ):
            return None
        expected_bytes = task.get("expected_bytes")
        if isinstance(expected_bytes, int) and expected_bytes != metadata.st_size:
            return None
        payload = task.get("payload")
        options = payload.get("options", {}) if isinstance(payload, dict) else {}
        expected_checksum = options.get("expected_checksum") if isinstance(options, dict) else None
        if expected_checksum:
            verify_file(target, expected_checksum)
        return str(target), metadata.st_size
    except (OSError, ValueError, TypeError, ChecksumMismatchError):
        return None


def _read_message(stream: socket.socket) -> dict[str, Any]:
    data = bytearray()
    while not data.endswith(b"\n"):
        chunk = stream.recv(min(65536, _MAX_MESSAGE + 1 - len(data)))
        if not chunk:
            raise ConnectionError("client disconnected before sending a request")
        data.extend(chunk)
        if len(data) > _MAX_MESSAGE:
            raise ValueError("request exceeds the protocol size limit")
    value = json.loads(data)
    if not isinstance(value, dict) or value.get("version") != _PROTOCOL_VERSION:
        raise ValueError("unsupported MediaGrab IPC request")
    return value


def _send_message(stream: socket.socket, value: dict[str, Any]) -> None:
    payload = json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode() + b"\n"
    if len(payload) > _MAX_MESSAGE:
        raise ValueError("response exceeds the protocol size limit")
    stream.sendall(payload)


class TransferService:
    """Single-user service process owning active transfer task objects."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else socket_path()
        self.manager = TaskManager()
        self._tasks: dict[str, Any] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._progress: dict[str, dict[str, Any]] = {}
        self._stop = threading.Event()
        self._server: socket.socket | None = None

    def serve_forever(self) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._server = server
        try:
            server.bind(str(self.path))
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                server.close()
                raise
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                probe.settimeout(0.25)
                probe.connect(str(self.path))
            except OSError:
                # Only remove a stale socket owned by this user. Never unlink
                # an active service endpoint merely because a second client
                # attempted startup at the same time.
                metadata = self.path.lstat()
                if not stat.S_ISSOCK(metadata.st_mode) or metadata.st_uid != os.getuid():
                    server.close()
                    raise PermissionError("refusing to replace an unowned service endpoint")
                self.path.unlink()
                server.bind(str(self.path))
            else:
                server.close()
                raise RuntimeError("MediaGrab transfer service is already running")
            finally:
                probe.close()
        os.chmod(self.path, 0o600)
        server.listen(16)
        server.settimeout(0.5)
        # A service that successfully acquired the endpoint is the new
        # authority. Any prior Running records belonged to a dead service;
        # they are retryable, not evidence of live workers.
        for stale in self.manager.list({"Running"}):
            old_pid = stale.get("process_pid")
            old_identity = stale.get("process_started")
            if (
                isinstance(old_pid, int)
                and isinstance(old_identity, str) and old_identity
                and _process_start_identity(old_pid) == old_identity
            ):
                server.close()
                try:
                    self.path.unlink()
                except FileNotFoundError:
                    pass
                raise RuntimeError(
                    "A previous MediaGrab service process still matches the recorded identity; "
                    "refusing to start a second transfer owner"
                )
            completed_output = _recovered_completed_output(stale)
            if completed_output is not None:
                final_path, final_size = completed_output
                try:
                    self.manager.transition(
                        stale["task_id"], "Completed",
                        output_path=final_path, final_path=final_path,
                        temporary_path=None, bytes_received=final_size,
                        expected_bytes=final_size, process_pid=None,
                        process_started=None, child_process_pid=None,
                        child_process_started=None, error=None,
                    )
                    continue
                except (KeyError, ValueError):
                    pass
            child_pid = stale.get("child_process_pid")
            child_started = stale.get("child_process_started")
            temporary_path = stale.get("temporary_path")
            temporary_reconciled = False
            if (
                isinstance(child_pid, int) and child_pid > 0
                and isinstance(child_started, str) and child_started
            ):
                matched_child = _stop_matching_ffmpeg(
                    child_pid, child_started, temporary_path
                )
                if matched_child:
                    temporary_reconciled = _remove_stale_ffmpeg_output(temporary_path)
            changes: dict[str, Any] = {
                "process_pid": None,
                "process_started": None,
                "child_process_pid": None,
                "child_process_started": None,
                "error": "Transfer service restarted; task requires reconciliation",
            }
            if temporary_reconciled:
                changes["temporary_path"] = None
            try:
                self.manager.transition(stale["task_id"], "Interrupted", **changes)
            except (KeyError, ValueError):
                pass
        try:
            while not self._stop.is_set():
                try:
                    connection, _ = server.accept()
                except socket.timeout:
                    continue
                threading.Thread(
                    target=self._handle, args=(connection,),
                    name="mediagrab-ipc", daemon=True,
                ).start()
        finally:
            server.close()
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass

    def _handle(self, connection: socket.socket) -> None:
        with connection:
            try:
                request = _read_message(connection)
                response = self._dispatch(request)
            except Exception as exc:
                response = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            try:
                _send_message(connection, response)
            except (OSError, ValueError):
                pass

    def _dispatch(self, request: dict[str, Any]) -> dict[str, Any]:
        command = request.get("command")
        if command == "ping":
            return {"ok": True, "pid": os.getpid(), "version": _PROTOCOL_VERSION}
        if command == "submit":
            try:
                return self._submit(request)
            except (TypeError, ValueError) as exc:
                return {"ok": False, "error": str(exc)}
        if command == "list":
            with _LOCK:
                rows = self.manager.list()
                for row in rows:
                    row["progress"] = dict(self._progress.get(row["task_id"], {}))
            return {"ok": True, "tasks": rows}
        if command in {"cancel", "pause"}:
            task_id = request.get("task_id")
            with _LOCK:
                task = self._tasks.get(task_id)
            if task is None:
                return {"ok": False, "error": "task is not active in this service"}
            if command == "cancel":
                task.cancel()
            else:
                if not hasattr(task, "pause"):
                    return {"ok": False, "error": "pause is unavailable for this transfer"}
                task.pause()
            return {"ok": True}
        if command == "shutdown":
            self._stop.set()
            return {"ok": True}
        return {"ok": False, "error": "unknown command"}

    def _submit(self, request: dict[str, Any]) -> dict[str, Any]:
        task_id = request.get("task_id")
        url = request.get("url")
        options = request.get("options", {})
        if not isinstance(task_id, str) or not task_id or not isinstance(url, str):
            raise ValueError("task_id and url are required")
        if not isinstance(options, dict):
            raise ValueError("options must be an object")
        allowed = {
            "audio_url", "subtitle_url", "expected_checksum", "output_format",
            "dash_video_stream_index", "max_bytes_per_second", "filename",
            "connections", "proxy_url", "audio_only", "resume_urls",
            "source_page_url",
        }
        if set(options) - allowed:
            raise ValueError("unsupported transfer options")
        destination = request.get("destination")
        if not isinstance(destination, str) or not destination:
            raise ValueError("destination is required")
        with _LOCK:
            existing = self.manager.get(task_id)
            if existing is not None and existing["state"] in {"Running", "Completed"}:
                return {"ok": False, "error": "task ID already exists"}
            # FFmpeg cannot safely resume an arbitrary Matroska/MP4 partial.
            # More importantly, a previous child may still own that path when
            # its PID identity could not be verified during service recovery.
            # Never let MediaStreamTask.run() unlink such an output on retry.
            if (
                existing is not None
                and existing.get("engine") == "ffmpeg"
                and isinstance(existing.get("temporary_path"), str)
                and existing["temporary_path"]
            ):
                stale_output = Path(existing["temporary_path"])
                if stale_output.exists() or stale_output.is_symlink():
                    return {
                        "ok": False,
                        "error": (
                            "A previous FFmpeg partial output is still present. "
                            "MediaGrab could not safely verify its former process owner, "
                            "so it will not overwrite that file. Reconcile or remove the "
                            "partial output before retrying this stream."
                        ),
                    }
            task = create_download_task(url, destination, **options)
            if existing is None:
                self.manager.submit(
                    url, task_id=task_id, payload={"options": options},
                    output_path=destination,
                    engine="ffmpeg" if task.__class__.__name__ == "MediaStreamTask" else "http",
                )
            elif existing["state"] not in {"Queued", "Paused", "Interrupted", "Failed", "Cancelled"}:
                return {"ok": False, "error": f"task cannot start from {existing['state']}"}
            else:
                if existing["state"] != "Queued":
                    self.manager.transition(task_id, "Queued", process_pid=None, error=None)
            self.manager.transition(
                task_id, "Running", process_pid=os.getpid(),
                process_started=_process_start_identity(os.getpid()),
                child_process_pid=None, child_process_started=None,
                final_path=None,
            )
            self._tasks[task_id] = task
            self._progress[task_id] = {
                "bytes_received": int(existing.get("bytes_received", 0)) if existing else 0,
                "expected_bytes": existing.get("expected_bytes") if existing else None,
            }
            thread = threading.Thread(
                target=self._run, args=(task_id, task),
                name=f"mediagrab-transfer-{task_id[:8]}", daemon=False,
            )
            self._threads[task_id] = thread
            thread.start()
        return {"ok": True, "task_id": task_id, "service_pid": os.getpid()}

    def _run(self, task_id: str, task: Any) -> None:
        state = "Failed"
        detail = "Transfer failed"
        source_failure = False
        try:
            def progress(value: Any) -> None:
                received = max(0, int(getattr(value, "received", 0)))
                expected = getattr(value, "total", None)
                if not isinstance(expected, int) or expected < 0:
                    expected = None
                with _LOCK:
                    speed = getattr(value, "bytes_per_second", 0.0)
                    try:
                        speed = max(0.0, float(speed))
                    except (TypeError, ValueError):
                        speed = 0.0
                    self._progress[task_id] = {
                        "bytes_received": received,
                        "expected_bytes": expected,
                        "bytes_per_second": speed,
                    }
                temporary = getattr(task, "partial_path", None)
                temporary_path = str(temporary) if isinstance(temporary, Path) else None
                final = getattr(task, "final_path", None)
                final_path = str(final) if isinstance(final, Path) else None
                with _LOCK:
                    self._progress[task_id]["temporary_path"] = temporary_path
                    self._progress[task_id]["final_path"] = final_path
                child_pid = getattr(task, "process_pid", None)
                child_started = getattr(task, "process_started", None)
                try:
                    self.manager.checkpoint(
                        task_id, bytes_received=received, expected_bytes=expected,
                        temporary_path=temporary_path,
                        child_process_pid=child_pid,
                        child_process_started=child_started,
                        final_path=final_path,
                    )
                except (KeyError, ValueError):
                    pass

            target = task.run(progress)
            state, detail = "Completed", str(target)
        except DownloadPaused as exc:
            state, detail = "Paused", str(exc)
        except DownloadSourceError as exc:
            source_failure = True
            state, detail = "Failed", str(exc)
        except DownloadError as exc:
            state = "Cancelled" if getattr(task, "state", "") == "cancelled" else "Failed"
            detail = str(exc)
        except Exception as exc:
            _LOG.exception(
                "Transfer worker raised an unexpected exception",
                extra={"event": "transfer_worker_unexpected_exception", "fields": {"task_id": task_id}},
            )
            state, detail = "Failed", f"{type(exc).__name__}: {exc}"
        finally:
            with _LOCK:
                try:
                    changes: dict[str, Any] = {
                        "process_pid": None, "process_started": None,
                        "child_process_pid": None, "child_process_started": None,
                    }
                    if state == "Completed":
                        changes["output_path"] = detail
                        changes["temporary_path"] = None
                    elif state == "Failed":
                        changes["error"] = detail
                    # FFmpeg removes its temporary stream output on ordinary
                    # failure/cancellation. HTTP failures retain their partial
                    # file for a later resume, so only clear absent paths.
                    if getattr(task, "partial_path", None) is None:
                        changes["temporary_path"] = None
                    self.manager.transition(task_id, state, **changes)
                except (KeyError, ValueError):
                    pass
                self._tasks.pop(task_id, None)
                self._threads.pop(task_id, None)
                self._progress[task_id] = {
                    **self._progress.get(task_id, {}),
                    "state": state, "detail": detail,
                    "source_failure": source_failure,
                }


def main() -> int:
    try:
        service_log = default_diagnostics_path().with_name("service-diagnostics.jsonl")
        configure_logging("INFO", service_log)
        log_event(_LOG, "transfer_service_started", pid=os.getpid(), ppid=os.getppid())
        TransferService().serve_forever()
    except (OSError, PermissionError, RuntimeError) as exc:
        _LOG.exception(
            "Transfer service exited unexpectedly",
            extra={"event": "transfer_service_failed", "fields": {"pid": os.getpid()}},
        )
        print(f"MediaGrab service could not start: {exc}", flush=True)
        return 1
    finally:
        log_event(_LOG, "transfer_service_stopped", pid=os.getpid())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
