"""Pause/cancel regression coverage for slow-range recovery boundaries."""

from __future__ import annotations

import threading

import pytest

from mediagrab.downloader import DownloadError, DownloadPaused, DownloadTask
from scripts.benchmark_downloads import _make_server


@pytest.mark.parametrize("action", ["pause", "cancel"])
def test_pause_or_cancel_during_slow_range_recovery_keeps_resume_state(
    tmp_path, monkeypatch, action: str
) -> None:
    payload_size = 16 * 1024 * 1024
    payload = bytes(range(256)) * (payload_size // 256)
    server, _state = _make_server(
        payload,
        latency_seconds=0,
        per_connection_bytes_per_second=0,
        final_range_delay_seconds=3.0,
        slow_range_offset=0,
    )
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/payload.bin"
        task = DownloadTask(url, tmp_path, connections=2, timeout=5)
        original_download_range = task._download_range
        interrupted = threading.Event()

        def interrupt_after_recovery_cancels_range(*args, **kwargs) -> None:
            original_download_range(*args, **kwargs)
            control = args[13] if len(args) > 13 else kwargs.get("control")
            if control is not None and control.cancelled and not interrupted.is_set():
                interrupted.set()
                if action == "pause":
                    task.pause()
                else:
                    task.cancel()

        monkeypatch.setattr(task, "_download_range", interrupt_after_recovery_cancels_range)
        expected_error = DownloadPaused if action == "pause" else DownloadError
        expected_message = "Download paused" if action == "pause" else "Download cancelled"
        with pytest.raises(expected_error, match=expected_message):
            task.run()

        assert interrupted.is_set(), "the test must interrupt an actual recovery cancellation"
        assert task.state == ("paused" if action == "pause" else "cancelled")
        manifest = tmp_path / "payload.bin.part.segments.json"
        # Segmented transfers persist their resumable layout and individual
        # range files; the assembled .part file is created only after success.
        assert manifest.exists()
        assert list(tmp_path.glob("payload.bin.part.seg*"))
        assert not (tmp_path / "payload.bin").exists()

        resumed = DownloadTask(url, tmp_path, connections=2, timeout=5).run()
        assert resumed.read_bytes() == payload
        assert not manifest.exists()
        assert not (tmp_path / "payload.bin.part").exists()
    finally:
        server.shutdown()
        server_thread.join(timeout=2)
        server.server_close()
