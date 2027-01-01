"""Real GTK-process lifecycle coverage for service-owned transfers."""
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


_PAYLOAD = b"MediaGrab GTK process lifecycle payload\n" * 262144


class _GtkLifecycleHandler(BaseHTTPRequestHandler):
    slow = True

    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Length", str(len(_PAYLOAD)))
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Accept-Ranges", "none")
        self.end_headers()
        try:
            for offset in range(0, len(_PAYLOAD), 4096):
                self.wfile.write(_PAYLOAD[offset:offset + 4096])
                self.wfile.flush()
                if type(self).slow:
                    time.sleep(0.02)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *_args: object) -> None:
        pass


def _gui_environment(tmp_path: Path) -> dict[str, str]:
    env = os.environ.copy()
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    runtime = tmp_path / "runtime"
    runtime.mkdir(exist_ok=True)
    runtime.chmod(0o700)
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        path = tmp_path / name.lower()
        path.mkdir(exist_ok=True)
        env[name] = str(path)
    env.update({
        "HOME": str(home),
        "XDG_RUNTIME_DIR": str(runtime),
        "GDK_BACKEND": "x11",
        "GSK_RENDERER": "cairo",
        "NO_AT_BRIDGE": "1",
        "GTK_A11Y": "none",
    })
    return env


def _run_gtk_script(
    script: str, *, env: dict[str, str], timeout: float,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "dbus-run-session", "--", "xvfb-run", "-a",
            sys.executable, "-c", script,
        ],
        check=False, capture_output=True, text=True,
        env=env, timeout=timeout,
    )


def test_real_gtk_process_can_exit_and_reopen_during_transfer(
    tmp_path: Path, monkeypatch,
) -> None:
    """Kill the actual GTK process, then reconnect and project completion/history."""
    import pytest
    pytest.importorskip("gi")

    for executable in ("dbus-run-session", "xvfb-run"):
        if subprocess.run(
            ["sh", "-c", f"command -v {executable} >/dev/null 2>&1"]
        ).returncode:
            pytest.skip(f"{executable} is not installed")

    destination = tmp_path / "downloads"
    destination.mkdir()
    http = ThreadingHTTPServer(("127.0.0.1", 0), _GtkLifecycleHandler)
    server_thread = threading.Thread(target=http.serve_forever, daemon=True)
    server_thread.start()
    env = _gui_environment(tmp_path)
    for key in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR"):
        monkeypatch.setenv(key, env[key])
    url = f"http://127.0.0.1:{http.server_port}/gtk-lifecycle.bin"
    service_process = subprocess.Popen(
        [sys.executable, "-m", "mediagrab.transfer_service"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, env=env, close_fds=True,
        start_new_session=True,
    )
    try:
        service_deadline = time.monotonic() + 8
        while time.monotonic() < service_deadline:
            try:
                TransferClient(start=False)
                break
            except (OSError, RuntimeError):
                if service_process.poll() is not None:
                    raise AssertionError("transfer service exited before GTK startup")
                time.sleep(0.05)
        else:
            raise AssertionError("transfer service did not become ready")
        start_script = "\n".join([
            "import json, os, sys, time",
            "from gi.repository import GLib",
            "from mediagrab.main import MediaGrabApplication",
            "app = MediaGrabApplication()",
            "app.register(None)",
            "app._on_activate(app)",
            "window = app._get_main_window()",
            "bridge = window._service_bridge",
            "original_connection = bridge._on_connection",
            "def trace_connection(connected, error=None):",
            "    print('SERVICE_CONNECTION', connected, error, flush=True)",
            "    return original_connection(connected, error)",
            "bridge._on_connection = trace_connection",
            "deadline = time.monotonic() + 20",
            "added = False",
            "def tick():",
            "    global added",
            "    if time.monotonic() > deadline:",
            "        print('timed out waiting for a running GTK transfer', {'connected': window._service_connected, 'added': added, 'rows': [(row.task_id, row.status_label.get_text()) for row in window._rows], 'pending': len(window._pending_downloads), 'active': len(window._active_downloads), 'submitting': list(window._service_submitting), 'bridge_alive': bridge._thread.is_alive(), 'client': repr(bridge._client), 'service_tasks': bridge._client.list() if bridge._client else None}, flush=True)",
            "        os._exit(3)",
            "    if not window._service_connected:",
            "        return GLib.SOURCE_CONTINUE",
            "    if not added:",
            f"        if not window.add_download_url({url!r}, filename='gtk-lifecycle.bin', destination={str(destination)!r}):",
            "            print('GTK refused the lifecycle test URL', flush=True)",
            "            os._exit(4)",
            "        added = True",
            "    if window._rows and window._rows[-1].is_active:",
            "        row = window._rows[-1]",
            "        record = next((item for item in bridge._client.list() if item['task_id'] == row.task_id), None)",
            "        if record and record['state'] == 'Running':",
            "            print(json.dumps({'task_id': row.task_id}), flush=True)",
            "            if not window._on_close_request() or window.get_visible(): os._exit(5)",
            "            app._on_shutdown(app)",
            "            os._exit(0)",
            "    return GLib.SOURCE_CONTINUE",
            "GLib.timeout_add(20, tick)",
            "GLib.MainLoop().run()",
        ])
        first = _run_gtk_script(start_script, env=env, timeout=25)
        assert first.returncode == 0, (
            f"first GTK process failed: stdout={first.stdout!r} stderr={first.stderr!r}"
        )
        started = json.loads(first.stdout.strip().splitlines()[-1])
        task_id = started["task_id"]
        # Let the already-running response finish quickly after the GTK
        # process has exited, while retaining a long active window beforehand.
        _GtkLifecycleHandler.slow = False

        # Keep every GTK process closed while the independent service finishes.
        service_client = TransferClient(start=False)
        completion_deadline = time.monotonic() + 25
        service_record = None
        while time.monotonic() < completion_deadline:
            service_record = next(
                (item for item in service_client.list() if item["task_id"] == task_id),
                None,
            )
            if service_record and service_record["state"] in {"Completed", "Failed"}:
                break
            time.sleep(0.05)
        assert service_record is not None
        assert service_record["state"] == "Completed"
        output = destination / "gtk-lifecycle.bin"
        assert output.read_bytes() == _PAYLOAD
        history_path = Path(env["XDG_STATE_HOME"]) / "mediagrab" / "history.json"
        assert not history_path.exists()

        # A new GTK process reconstructs its row from the queue JSON and
        # reconnects to the still-running service. The terminal snapshot must
        # flow through the normal GTK completion/history projection.
        reopen_script = "\n".join([
            "import json, sys, time",
            "from gi.repository import GLib",
            "from mediagrab.main import MediaGrabApplication",
            "app = MediaGrabApplication()",
            "app.register(None)",
            "app._on_activate(app)",
            "window = app._get_main_window()",
            "loop = GLib.MainLoop()",
            "deadline = time.monotonic() + 25",
            "def tick():",
            "    if window._rows and window._rows[0].task_id == " + repr(task_id) + " and window._rows[0].status_label.get_text() == 'Completed':",
            "        print(json.dumps({'task_id': window._rows[0].task_id, 'state': 'Completed'}), flush=True)",
            "        loop.quit()",
            "        return GLib.SOURCE_REMOVE",
            "    if time.monotonic() > deadline:",
            "        states = [(row.task_id, row.status_label.get_text()) for row in window._rows]",
            "        print(json.dumps({'timeout': states}), flush=True)",
            "        loop.quit()",
            "        return GLib.SOURCE_REMOVE",
            "    return GLib.SOURCE_CONTINUE",
            "GLib.timeout_add(30, tick)",
            "loop.run()",
            "window.stop_background_callbacks()",
            "app._on_shutdown(app)",
        ])
        reopened = _run_gtk_script(reopen_script, env=env, timeout=35)
        assert reopened.returncode == 0, (
            f"reopened GTK process failed: stdout={reopened.stdout!r} stderr={reopened.stderr!r}"
        )
        result = json.loads(reopened.stdout.strip().splitlines()[-1])
        assert result == {"task_id": task_id, "state": "Completed"}
        output = destination / "gtk-lifecycle.bin"
        assert output.read_bytes() == _PAYLOAD

        history_path = Path(env["XDG_STATE_HOME"]) / "mediagrab" / "history.json"
        history = json.loads(history_path.read_text(encoding="utf-8"))
        matching = [entry for entry in history if entry.get("source_url") == url]
        assert len(matching) == 1
        assert matching[0]["outcome"] == "Completed"
        assert matching[0]["filename"] == output.name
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
        server_thread.join(timeout=3)



_MIRROR_PAYLOAD = b"MediaGrab GTK mirror failover payload\n" * 4096


class _GtkMirrorHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/primary.bin":
            # Keep the primary attempt active long enough for the first GTK
            # process to exit before the source failure reaches the service.
            time.sleep(8)
            self.send_error(404, "primary source unavailable")
            return
        if self.path != "/mirror.bin":
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(_MIRROR_PAYLOAD)))
        self.send_header("Content-Type", "application/octet-stream")
        self.end_headers()
        self.wfile.write(_MIRROR_PAYLOAD)

    def log_message(self, *_args: object) -> None:
        pass


def test_gtk_reconnect_switches_to_mirror_after_service_source_failure(
    tmp_path: Path, monkeypatch,
) -> None:
    """A closed GTK process leaves a failure signal for the reopened UI to fail over."""
    import pytest
    pytest.importorskip("gi")

    for executable in ("dbus-run-session", "xvfb-run"):
        if subprocess.run(
            ["sh", "-c", f"command -v {executable} >/dev/null 2>&1"]
        ).returncode:
            pytest.skip(f"{executable} is not installed")

    destination = tmp_path / "downloads"
    destination.mkdir()
    http = ThreadingHTTPServer(("127.0.0.1", 0), _GtkMirrorHandler)
    server_thread = threading.Thread(target=http.serve_forever, daemon=True)
    server_thread.start()
    env = _gui_environment(tmp_path)
    for key in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR"):
        monkeypatch.setenv(key, env[key])
    primary_url = f"http://127.0.0.1:{http.server_port}/primary.bin"
    mirror_url = f"http://127.0.0.1:{http.server_port}/mirror.bin"
    service_process = subprocess.Popen(
        [sys.executable, "-m", "mediagrab.transfer_service"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, env=env, close_fds=True,
        start_new_session=True,
    )
    try:
        service_deadline = time.monotonic() + 8
        while time.monotonic() < service_deadline:
            try:
                TransferClient(start=False)
                break
            except (OSError, RuntimeError):
                if service_process.poll() is not None:
                    raise AssertionError("transfer service exited before GTK startup")
                time.sleep(0.05)
        else:
            raise AssertionError("transfer service did not become ready")

        start_script = "\n".join([
            "import json, os, time",
            "from gi.repository import GLib",
            "from mediagrab.main import MediaGrabApplication",
            "app = MediaGrabApplication()",
            "app.register(None)",
            "app._on_activate(app)",
            "window = app._get_main_window()",
            "bridge = window._service_bridge",
            "deadline = time.monotonic() + 20",
            "added = False",
            "def tick():",
            "    global added",
            "    if time.monotonic() > deadline:",
            "        print('timeout waiting for primary attempt', [(r.task_id, r.status_label.get_text()) for r in window._rows], flush=True)",
            "        os._exit(3)",
            "    if not window._service_connected:",
            "        return GLib.SOURCE_CONTINUE",
            "    if not added:",
            f"        window.add_download_url({primary_url!r}, filename='gtk-mirror.bin', destination={str(destination)!r}, mirrors={[mirror_url]!r})",
            "        added = True",
            "    if window._rows and window._rows[-1].is_active:",
            "        row = window._rows[-1]",
            "        record = next((item for item in bridge._client.list() if item['task_id'] == row.task_id), None)",
            "        if record and record['state'] == 'Running':",
            "            print(json.dumps({'task_id': row.task_id}), flush=True)",
            "            if not window._on_close_request() or window.get_visible(): os._exit(5)",
            "            app._on_shutdown(app)",
            "            os._exit(0)",
            "    return GLib.SOURCE_CONTINUE",
            "GLib.timeout_add(20, tick)",
            "GLib.MainLoop().run()",
        ])
        first = _run_gtk_script(start_script, env=env, timeout=25)
        assert first.returncode == 0, (
            f"first GTK process failed: stdout={first.stdout!r} stderr={first.stderr!r}"
        )
        task_id = json.loads(first.stdout.strip().splitlines()[-1])["task_id"]

        # The primary fails after GTK has exited. The service preserves the
        # source_failure signal for the next UI process to consume.
        client = TransferClient(start=False)
        deadline = time.monotonic() + 20
        failed_record = None
        while time.monotonic() < deadline:
            failed_record = next(
                (item for item in client.list() if item["task_id"] == task_id),
                None,
            )
            if failed_record and failed_record["state"] in {"Failed", "Completed"}:
                break
            time.sleep(0.05)
        assert failed_record is not None
        assert failed_record["state"] == "Failed"
        assert failed_record["progress"]["source_failure"] is True
        history_path = Path(env["XDG_STATE_HOME"]) / "mediagrab" / "history.json"
        assert not history_path.exists()

        reopen_script = "\n".join([
            "import json, sys, time",
            "from gi.repository import GLib",
            "from mediagrab.main import MediaGrabApplication",
            "app = MediaGrabApplication()",
            "app.register(None)",
            "app._on_activate(app)",
            "window = app._get_main_window()",
            "loop = GLib.MainLoop()",
            "deadline = time.monotonic() + 25",
            "def tick():",
            f"    row = next((item for item in window._rows if item.task_id == {task_id!r}), None)",
            "    if row is not None and row.status_label.get_text() == 'Completed':",
            "        print(json.dumps({'task_id': row.task_id, 'state': 'Completed', 'url': row.url}), flush=True)",
            "        loop.quit()",
            "        return GLib.SOURCE_REMOVE",
            "    if time.monotonic() > deadline:",
            "        print(json.dumps({'timeout': [(item.task_id, item.status_label.get_text(), item.url) for item in window._rows]}), flush=True)",
            "        loop.quit()",
            "        return GLib.SOURCE_REMOVE",
            "    return GLib.SOURCE_CONTINUE",
            "GLib.timeout_add(30, tick)",
            "loop.run()",
            "window.stop_background_callbacks()",
            "app._on_shutdown(app)",
        ])
        reopened = _run_gtk_script(reopen_script, env=env, timeout=35)
        assert reopened.returncode == 0, (
            f"reopened GTK process failed: stdout={reopened.stdout!r} stderr={reopened.stderr!r}"
        )
        result = json.loads(reopened.stdout.strip().splitlines()[-1])
        assert result == {"task_id": task_id, "state": "Completed", "url": mirror_url}
        output = destination / "gtk-mirror.bin"
        assert output.read_bytes() == _MIRROR_PAYLOAD
        final_record = next(item for item in client.list() if item["task_id"] == task_id)
        assert final_record["state"] == "Completed"
        history = json.loads(history_path.read_text(encoding="utf-8"))
        matching = [entry for entry in history if entry.get("source_url") == mirror_url]
        assert len(matching) == 1
        assert matching[0]["outcome"] == "Completed"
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
        server_thread.join(timeout=3)



_PARTIAL_PAYLOAD = b"MediaGrab partial deletion test data\n" * 262144


class _GtkPartialHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Length", str(len(_PARTIAL_PAYLOAD)))
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Accept-Ranges", "none")
        self.end_headers()
        try:
            for offset in range(0, len(_PARTIAL_PAYLOAD), 4096):
                self.wfile.write(_PARTIAL_PAYLOAD[offset:offset + 4096])
                self.wfile.flush()
                time.sleep(0.02)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *_args: object) -> None:
        pass


def test_gtk_deletes_service_owned_partial_after_cancel_on_reopen(
    tmp_path: Path, monkeypatch,
) -> None:
    """Restore the service partial path, cancel, and delete it through the GTK row."""
    import pytest
    pytest.importorskip("gi")

    for executable in ("dbus-run-session", "xvfb-run"):
        if subprocess.run(
            ["sh", "-c", f"command -v {executable} >/dev/null 2>&1"]
        ).returncode:
            pytest.skip(f"{executable} is not installed")

    destination = tmp_path / "downloads"
    destination.mkdir()
    http = ThreadingHTTPServer(("127.0.0.1", 0), _GtkPartialHandler)
    server_thread = threading.Thread(target=http.serve_forever, daemon=True)
    server_thread.start()
    env = _gui_environment(tmp_path)
    for key in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR"):
        monkeypatch.setenv(key, env[key])
    url = f"http://127.0.0.1:{http.server_port}/partial.bin"
    service_process = subprocess.Popen(
        [sys.executable, "-m", "mediagrab.transfer_service"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, env=env, close_fds=True,
        start_new_session=True,
    )
    try:
        service_deadline = time.monotonic() + 8
        while time.monotonic() < service_deadline:
            try:
                TransferClient(start=False)
                break
            except (OSError, RuntimeError):
                if service_process.poll() is not None:
                    raise AssertionError("transfer service exited before GTK startup")
                time.sleep(0.05)
        else:
            raise AssertionError("transfer service did not become ready")

        start_script = "\n".join([
            "import json, os, time",
            "from gi.repository import GLib",
            "from mediagrab.main import MediaGrabApplication",
            "app = MediaGrabApplication()",
            "app.register(None)",
            "app._on_activate(app)",
            "window = app._get_main_window()",
            "bridge = window._service_bridge",
            "deadline = time.monotonic() + 20",
            "added = False",
            "def tick():",
            "    global added",
            "    if time.monotonic() > deadline:",
            "        print('timeout waiting for partial bytes', flush=True)",
            "        os._exit(3)",
            "    if not window._service_connected:",
            "        return GLib.SOURCE_CONTINUE",
            "    if not added:",
            f"        window.add_download_url({url!r}, filename='gtk-partial.bin', destination={str(destination)!r})",
            "        added = True",
            "    if window._rows and window._rows[-1].is_active:",
            "        row = window._rows[-1]",
            "        record = next((item for item in bridge._client.list() if item['task_id'] == row.task_id), None)",
            "        progress = record.get('progress', {}) if record else {}",
            "        partial = progress.get('temporary_path')",
            "        if record and record['state'] == 'Running' and progress.get('bytes_received', 0) >= 32768 and partial:",
            "            print(json.dumps({'task_id': row.task_id, 'partial_path': partial}), flush=True)",
            "            if not window._on_close_request() or window.get_visible(): os._exit(5)",
            "            app._on_shutdown(app)",
            "            os._exit(0)",
            "    return GLib.SOURCE_CONTINUE",
            "GLib.timeout_add(20, tick)",
            "GLib.MainLoop().run()",
        ])
        first = _run_gtk_script(start_script, env=env, timeout=25)
        assert first.returncode == 0, (
            f"first GTK process failed: stdout={first.stdout!r} stderr={first.stderr!r}"
        )
        started = json.loads(first.stdout.strip().splitlines()[-1])
        task_id = started["task_id"]
        partial_path = Path(started["partial_path"])
        assert partial_path.is_file()
        assert partial_path.stat().st_size > 0

        reopen_script = "\n".join([
            "import json, sys, time",
            "from pathlib import Path",
            "from gi.repository import GLib",
            "from mediagrab.main import MediaGrabApplication",
            "app = MediaGrabApplication()",
            "app.register(None)",
            "app._on_activate(app)",
            "window = app._get_main_window()",
            "loop = GLib.MainLoop()",
            "deadline = time.monotonic() + 25",
            "requested = False",
            "partial = Path(" + repr(str(partial_path)) + ")",
            "def tick():",
            "    global requested",
            f"    row = next((item for item in window._rows if item.task_id == {task_id!r}), None)",
            "    restored = getattr(row.task, 'partial_path', None) if row is not None else None",
            "    if row is not None and row.is_active and not requested and restored == partial:",
            "        window.remove_download(row, delete_files=True)",
            "        requested = True",
            "    if requested and row not in window._rows:",
            "        print(json.dumps({'removed': True, 'partial_exists': partial.exists()}), flush=True)",
            "        loop.quit()",
            "        return GLib.SOURCE_REMOVE",
            "    if time.monotonic() > deadline:",
            "        print(json.dumps({'timeout': [(item.task_id, item.status_label.get_text(), str(getattr(item.task, 'partial_path', None))) for item in window._rows], 'requested': requested, 'partial_exists': partial.exists()}), flush=True)",
            "        loop.quit()",
            "        return GLib.SOURCE_REMOVE",
            "    return GLib.SOURCE_CONTINUE",
            "GLib.timeout_add(30, tick)",
            "loop.run()",
            "window.stop_background_callbacks()",
            "app._on_shutdown(app)",
        ])
        reopened = _run_gtk_script(reopen_script, env=env, timeout=35)
        assert reopened.returncode == 0, (
            f"reopened GTK process failed: stdout={reopened.stdout!r} stderr={reopened.stderr!r}"
        )
        result = json.loads(reopened.stdout.strip().splitlines()[-1])
        assert result == {"removed": True, "partial_exists": False}
        record = next(item for item in TransferClient(start=False).list() if item["task_id"] == task_id)
        assert record["state"] == "Cancelled"
        assert not partial_path.exists()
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
        server_thread.join(timeout=3)
