""""Tests for FFmpeg-backed stream downloading without requiring FFmpeg."""
from __future__ import annotations

import io
from pathlib import Path

import pytest

from mediagrab.downloader import DownloadError
from mediagrab.media_stream import MediaStreamTask


class FakeProcess:
    def __init__(self, lines: str, returncode: int, stderr: str = ""):
        self.stdout = io.StringIO(lines)
        self.stderr = io.StringIO(stderr)
        self.returncode = returncode
        self.terminated = False

    def wait(self, timeout=None):
        return self.returncode

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.terminated = True


def test_vtt_subtitle_output_keeps_vtt_extension(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("mediagrab.media_stream.shutil.which", lambda _name: "/usr/bin/ffmpeg")
    task = MediaStreamTask(
        "https://cdn.example/subtitles/index.m3u8",
        tmp_path,
        output_format="vtt",
        filename="Episode - Subtitles (VTT) - English",
    )

    assert task._target_filename() == "Episode - Subtitles (VTT) - English.vtt"


def test_requires_ffmpeg_and_rejects_embedded_credentials(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("mediagrab.media_stream.shutil.which", lambda _name: None)
    with pytest.raises(ValueError, match="FFmpeg is required"):
        MediaStreamTask("https://cdn.example/master.m3u8", tmp_path)
    with pytest.raises(ValueError, match="embedded credentials"):
        MediaStreamTask(
            "https://user:secret@cdn.example/master.m3u8",
            tmp_path,
            ffmpeg_path="/usr/bin/ffmpeg",
        )


def test_successful_stream_is_finalized_as_mkv_and_reports_progress(
    tmp_path: Path, monkeypatch
) -> None:
    url = "https://cdn.example/master.m3u8?token=secret"
    task = MediaStreamTask(url, tmp_path, ffmpeg_path="/fake/ffmpeg")
    captured = {}

    def popen(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        Path(command[-1]).write_bytes(b"fake-matroska")
        return FakeProcess(
            "total_size=5\nprogress=continue\ntotal_size=13\nprogress=end\n", 0
        )

    monkeypatch.setattr("mediagrab.media_stream.subprocess.Popen", popen)
    updates = []
    target = task.run(lambda value: updates.append((value, task.partial_path)))

    assert target.name == "master.mkv"
    assert target.read_bytes() == b"fake-matroska"
    assert task.state == "completed"
    assert updates[0][0].state == "starting"
    assert updates[0][0].received == 0
    assert updates[0][1] == tmp_path / ".master.mediagrab-part.mkv"
    assert task.partial_path is None
    assert updates[1][0].state == "starting"
    assert updates[2][0].received == 5
    assert updates[2][0].total is None
    assert updates[-1][0].state == "completed"
    assert updates[-1][0].received == len(b"fake-matroska")
    command = captured["command"]
    assert command[0] == "/fake/ffmpeg"
    assert command[command.index("-i") + 1] == url
    assert command[command.index("-c") + 1] == "copy"
    assert command[command.index("-f") + 1] == "matroska"
    assert command[-1].endswith(".mediagrab-part.mkv")
    assert "-reconnect_on_network_error" in command
    assert "-reconnect_on_http_error" in command
    assert "-reconnect_max_retries" in command
    assert captured["kwargs"]["stdin"] is not None
    assert captured["kwargs"]["stdout"] is not None
    assert captured["kwargs"]["stderr"] is not None
    assert captured["kwargs"]["start_new_session"] is True


def test_ffmpeg_failure_does_not_expose_url_or_leave_partial_output(
    tmp_path: Path, monkeypatch
) -> None:
    task = MediaStreamTask(
        "https://cdn.example/master.m3u8?token=secret",
        tmp_path,
        ffmpeg_path="/fake/ffmpeg",
    )
    monkeypatch.setattr(
        "mediagrab.media_stream.subprocess.Popen",
        lambda *_a, **_k: FakeProcess(
            "", 183, "https://cdn.example/master.m3u8?token=secret: HTTP error 403 Forbidden"
        ),
    )
    with pytest.raises(DownloadError, match="FFmpeg could not download") as error:
        task.run()
    assert "secret" not in str(error.value)
    assert "exit code 183" in str(error.value)
    assert "HTTP error 403 Forbidden" in str(error.value)
    assert "diagnostic: authentication" in str(error.value)
    assert "denied access" in str(error.value)
    assert "[media URL redacted]" in str(error.value)
    assert task.state == "failed"
    assert not (tmp_path / ".master.mediagrab-part.mkv").exists()


@pytest.mark.parametrize(("stderr", "expected_kind", "guidance"), [
    ("HTTP error 403 Forbidden", "authentication", "denied access"),
    ("Server returned 404 Not Found", "missing_or_expired", "Re-scan the page"),
    ("HTTP error 429 Too Many Requests", "server_or_rate_limit", "rate limiting"),
    ("HTTP error 503 Service Unavailable", "server_or_rate_limit", "temporarily"),
    ("Connection timed out", "network", "connectivity"),
    ("Invalid data found when processing input", "invalid_media_data", "could not parse"),
    ("Could not write header: muxer does not support codec", "container_incompatibility", "container"),
    ("unclassified diagnostic", "unknown", "does not identify the cause"),
])
def test_ffmpeg_failure_classification_uses_diagnostic_not_exit_code(
    stderr: str, expected_kind: str, guidance: str,
) -> None:
    from mediagrab.media_stream import _classify_ffmpeg_failure

    kind, message = _classify_ffmpeg_failure(stderr)
    assert kind == expected_kind
    assert guidance.lower() in message.lower()


@pytest.mark.parametrize(("status", "expected_kind"), [
    (401, "authentication"),
    (403, "authentication"),
    (404, "missing_or_expired"),
    (410, "missing_or_expired"),
])
def test_source_specific_ffmpeg_http_failures_allow_explicit_mirror_failover(
    status: int, expected_kind: str, tmp_path: Path, monkeypatch,
) -> None:
    from mediagrab.downloader import DownloadSourceError

    task = MediaStreamTask(
        "https://cdn.example/master.m3u8", tmp_path, ffmpeg_path="/fake/ffmpeg",
    )
    monkeypatch.setattr(
        "mediagrab.media_stream.subprocess.Popen",
        lambda *_a, **_k: FakeProcess("", 1, f"HTTP error {status} Source failure"),
    )
    with pytest.raises(DownloadSourceError) as error:
        task.run()
    assert f"diagnostic: {expected_kind}" in str(error.value)
    assert not (tmp_path / ".master.mediagrab-part.mkv").exists()


def test_transient_ffmpeg_failures_do_not_become_mirror_source_failures(
    tmp_path: Path, monkeypatch,
) -> None:
    from mediagrab.downloader import DownloadSourceError

    task = MediaStreamTask(
        "https://cdn.example/master.m3u8", tmp_path, ffmpeg_path="/fake/ffmpeg",
    )
    monkeypatch.setattr(
        "mediagrab.media_stream.subprocess.Popen",
        lambda *_a, **_k: FakeProcess("", 1, "HTTP error 503 Service Unavailable"),
    )
    with pytest.raises(DownloadError) as error:
        task.run()
    assert not isinstance(error.value, DownloadSourceError)
    assert "diagnostic: server_or_rate_limit" in str(error.value)
def test_unknown_ffmpeg_exit_code_is_not_misdiagnosed(tmp_path: Path, monkeypatch) -> None:
    task = MediaStreamTask(
        "https://cdn.example/master.m3u8", tmp_path, ffmpeg_path="/fake/ffmpeg",
    )
    monkeypatch.setattr(
        "mediagrab.media_stream.subprocess.Popen",
        lambda *_a, **_k: FakeProcess("", 183, "unclassified failure"),
    )
    with pytest.raises(DownloadError) as error:
        task.run()
    message = str(error.value)
    assert "exit code 183" in message
    assert "diagnostic: unknown" in message
    assert "URL may have expired" not in message
    assert "browser authentication" not in message
    assert "container" not in message.lower()


def test_existing_stream_output_is_preserved_and_new_name_is_used(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "master.mkv").write_bytes(b"keep")
    task = MediaStreamTask(
        "https://cdn.example/master.m3u8", tmp_path, ffmpeg_path="/fake/ffmpeg"
    )
    def popen(command, **kwargs):
        Path(command[-1]).write_bytes(b"new-stream")
        return FakeProcess("progress=end\\n", 0)
    monkeypatch.setattr("mediagrab.media_stream.subprocess.Popen", popen)

    result = task.run()

    assert result.name == "master (1).mkv"
    assert (tmp_path / "master.mkv").read_bytes() == b"keep"
    assert result.read_bytes() == b"new-stream"


def test_cancel_before_start(tmp_path: Path) -> None:
    task = MediaStreamTask(
        "https://cdn.example/master.m3u8", tmp_path, ffmpeg_path="/fake/ffmpeg"
    )
    task.cancel()
    with pytest.raises(DownloadError, match="cancelled before start"):
        task.run()
    assert task.state == "cancelled"


def test_build_command_maps_selected_audio_and_subtitles_to_mkv():
    from mediagrab.media_stream import build_ffmpeg_command

    command = build_ffmpeg_command(
        "/fake/ffmpeg", "https://cdn.example/video.m3u8", "/tmp/out.mkv",
        audio_url="https://cdn.example/audio/en.m3u8",
        subtitle_url="https://cdn.example/subs/en.m3u8",
    )
    inputs = [command[i + 1] for i, value in enumerate(command[:-1]) if value == "-i"]
    assert inputs == [
        "https://cdn.example/video.m3u8",
        "https://cdn.example/audio/en.m3u8",
        "https://cdn.example/subs/en.m3u8",
    ]
    maps = [command[i + 1] for i, value in enumerate(command[:-1]) if value == "-map"]
    assert maps == ["0:v?", "1:a:0?", "2:s:0?"]
    assert command[-1] == "/tmp/out.mkv"


def test_build_command_maps_only_av_streams_from_single_input():
    from mediagrab.media_stream import build_ffmpeg_command

    command = build_ffmpeg_command(
        "/fake/ffmpeg", "https://cdn.example/master.m3u8", "/tmp/out.mkv",
    )
    maps = [command[i + 1] for i, value in enumerate(command[:-1]) if value == "-map"]
    assert maps == ["0:v?", "0:a?", "0:s?"]
    assert "0" not in maps


def test_build_command_uses_sanitized_source_page_referer():
    from mediagrab.media_stream import build_ffmpeg_command

    command = build_ffmpeg_command(
        "/fake/ffmpeg", "https://cdn.example/video.m3u8?sig=private", "/tmp/out.mkv",
        source_page_url="https://atlantic.bz/watch/672?session=private#player",
    )
    referer_index = command.index("-referer")
    assert command[referer_index + 1] == "https://atlantic.bz/watch/672"
    assert referer_index < command.index("-i")
    assert "session=private" not in " ".join(command)


def test_build_command_rejects_credentials_in_selected_tracks():
    from mediagrab.media_stream import build_ffmpeg_command

    with pytest.raises(ValueError, match="credentials"):
        build_ffmpeg_command(
            "/fake/ffmpeg", "https://cdn.example/video.m3u8", "/tmp/out.mkv",
            audio_url="https://user:secret@cdn.example/audio.m3u8",
        )


def test_task_keeps_selected_tracks_in_command(tmp_path: Path, monkeypatch):
    task = MediaStreamTask(
        "https://cdn.example/video.m3u8", tmp_path,
        audio_url="https://cdn.example/audio/en.m3u8",
        subtitle_url="https://cdn.example/subs/en.m3u8",
        ffmpeg_path="/fake/ffmpeg",
    )
    captured = {}
    def popen(command, **kwargs):
        captured["command"] = command
        Path(command[-1]).write_bytes(b"muxed")
        return FakeProcess("progress=end\n", 0)
    monkeypatch.setattr("mediagrab.media_stream.subprocess.Popen", popen)
    task.run()
    assert "1:a:0?" in captured["command"]
    assert "2:s:0?" in captured["command"]


def test_explicit_audio_replaces_default_audio_but_keeps_video_subtitles():
    from mediagrab.media_stream import build_ffmpeg_command

    command = build_ffmpeg_command(
        "/fake/ffmpeg", "https://cdn.example/video.m3u8", "/tmp/out.mkv",
        audio_url="https://cdn.example/audio/en.m3u8",
    )
    maps = [command[i + 1] for i, value in enumerate(command[:-1]) if value == "-map"]
    assert maps == ["0:v?", "1:a:0?", "0:s?"]
    assert "0" not in maps


def test_explicit_subtitles_replace_default_subtitles_but_keep_video_audio():
    from mediagrab.media_stream import build_ffmpeg_command

    command = build_ffmpeg_command(
        "/fake/ffmpeg", "https://cdn.example/video.m3u8", "/tmp/out.mkv",
        subtitle_url="https://cdn.example/subs/en.m3u8",
    )
    maps = [command[i + 1] for i, value in enumerate(command[:-1]) if value == "-map"]
    assert maps == ["0:v?", "0:a?", "1:s:0?"]


def test_stream_checksum_mismatch_never_finalizes_output(tmp_path: Path, monkeypatch) -> None:
    task = MediaStreamTask(
        "https://cdn.example/master.m3u8", tmp_path,
        ffmpeg_path="/fake/ffmpeg", expected_checksum="sha256:" + "0" * 64,
    )

    def popen(command, **kwargs):
        Path(command[-1]).write_bytes(b"stream payload")
        return FakeProcess("progress=end\\n", 0)

    monkeypatch.setattr("mediagrab.media_stream.subprocess.Popen", popen)

    with pytest.raises(DownloadError, match="Checksum verification failed.*SHA256 checksum mismatch"):
        task.run()

    assert task.state == "failed"
    assert not (tmp_path / "master.mkv").exists()
    assert not (tmp_path / ".master.mediagrab-part.mkv").exists()


@pytest.mark.parametrize(("output_format", "muxer"), [("mkv", "matroska"), ("mp4", "mp4")])
def test_build_command_uses_selected_output_container(output_format: str, muxer: str) -> None:
    from mediagrab.media_stream import build_ffmpeg_command

    command = build_ffmpeg_command(
        "/fake/ffmpeg", "https://cdn.example/video.m3u8",
        f"/tmp/out.{output_format}", output_format=output_format,
    )

    assert command[command.index("-f") + 1] == muxer
    assert command[-1] == f"/tmp/out.{output_format}"


def test_mp4_stream_uses_matching_final_and_temporary_names(tmp_path: Path, monkeypatch) -> None:
    task = MediaStreamTask(
        "https://cdn.example/master.m3u8", tmp_path,
        ffmpeg_path="/fake/ffmpeg", output_format="mp4",
    )
    captured = {}

    def popen(command, **kwargs):
        captured["command"] = command
        Path(command[-1]).write_bytes(b"fake-mp4")
        return FakeProcess("progress=end\\n", 0)

    monkeypatch.setattr("mediagrab.media_stream.subprocess.Popen", popen)
    target = task.run()

    assert target.name == "master.mp4"
    assert target.read_bytes() == b"fake-mp4"
    assert captured["command"][captured["command"].index("-f") + 1] == "mp4"
    assert captured["command"][-1].endswith(".mediagrab-part.mp4")


def test_invalid_output_container_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="output_format must be"):
        MediaStreamTask(
            "https://cdn.example/master.m3u8", tmp_path,
            ffmpeg_path="/fake/ffmpeg", output_format="avi",
        )


def test_mp4_failure_without_stderr_remains_unclassified(tmp_path: Path, monkeypatch) -> None:
    task = MediaStreamTask(
        "https://cdn.example/master.m3u8", tmp_path,
        ffmpeg_path="/fake/ffmpeg", output_format="mp4",
    )
    monkeypatch.setattr(
        "mediagrab.media_stream.subprocess.Popen",
        lambda *_args, **_kwargs: FakeProcess("", 1),
    )

    with pytest.raises(DownloadError) as error:
        task.run()

    assert "diagnostic: unknown" in str(error.value)
    assert "does not identify the cause" in str(error.value)
    assert "chosen MP4 container" not in str(error.value)

def test_stream_state_is_not_overwritten_after_termination(tmp_path: Path, monkeypatch) -> None:
    task = MediaStreamTask(
        "https://cdn.example/live.m3u8", tmp_path, ffmpeg_path="/fake/ffmpeg"
    )

    def start_then_signal(*_args, **_kwargs):
        task._cancel.set()
        return FakeProcess("", 0)

    monkeypatch.setattr("mediagrab.media_stream.subprocess.Popen", start_then_signal)
    with pytest.raises(DownloadError, match="cancelled"):
        task.run()

    assert task.state == "cancelled"
    assert not list(tmp_path.glob("*.mediagrab-part.*"))


def test_stream_task_uses_supplied_filename_stem(tmp_path: Path) -> None:
    from mediagrab.media_stream import MediaStreamTask
    task = MediaStreamTask(
        "https://cdn.example/master.m3u8", tmp_path,
        filename="Episode 1", ffmpeg_path="/fake/ffmpeg",
    )
    assert task.filename == "Episode 1"


def test_audio_only_command_maps_audio_and_uses_mp4_muxer() -> None:
    from mediagrab.media_stream import build_ffmpeg_command
    command = build_ffmpeg_command(
        "/fake/ffmpeg", "https://cdn.example/master.m3u8", "/tmp/out.m4a",
        audio_only=True,
    )
    assert "-map" in command
    assert "0:a?" in command
    assert "0:v?" not in command
    assert command[command.index("-f") + 1] == "mp4"


def test_audio_only_command_uses_selected_audio_track() -> None:
    from mediagrab.media_stream import build_ffmpeg_command
    command = build_ffmpeg_command(
        "/fake/ffmpeg", "https://cdn.example/master.m3u8", "/tmp/out.m4a",
        audio_url="https://cdn.example/audio/en.m3u8", audio_only=True,
    )
    maps = [command[i + 1] for i, value in enumerate(command[:-1]) if value == "-map"]
    assert maps == ["1:a:0?"]



def test_stream_factory_passes_proxy_and_ffmpeg_uses_it(
    tmp_path: Path, monkeypatch
) -> None:
    from mediagrab.task_factory import create_download_task

    monkeypatch.setattr("mediagrab.media_stream.shutil.which", lambda _name: "/fake/ffmpeg")
    proxy = "http://proxy.example:8080"
    task = create_download_task(
        "https://cdn.example/master.m3u8",
        tmp_path,
        proxy_url=proxy,
    )
    assert isinstance(task, MediaStreamTask)
    assert task.proxy_url == proxy

    from mediagrab.media_stream import build_ffmpeg_command
    command = build_ffmpeg_command(
        "/fake/ffmpeg",
        "https://cdn.example/master.m3u8",
        "/tmp/out.mkv",
        audio_url="https://cdn.example/audio.m3u8",
        proxy_url=proxy,
    )
    assert command.count("-http_proxy") == 2
    assert command[command.index("-http_proxy") + 1] == proxy
    audio_input = command.index("https://cdn.example/audio.m3u8")
    assert command[audio_input - 1] == "-i"



def test_standalone_vtt_output_is_supported(tmp_path: Path):
    from mediagrab.media_stream import build_ffmpeg_command

    task = MediaStreamTask(
        "https://cdn.example/subtitles/en.m3u8",
        tmp_path,
        ffmpeg_path="/fake/ffmpeg",
        output_format="vtt",
    )
    command = build_ffmpeg_command(
        "/fake/ffmpeg",
        "https://cdn.example/subtitles/en.m3u8",
        "/tmp/subtitles.vtt",
        output_format="vtt",
    )
    maps = [command[i + 1] for i, value in enumerate(command[:-1]) if value == "-map"]
    assert task.output_format == "vtt"
    assert maps == ["0:s:0?"]
    assert command[command.index("-f") + 1] == "webvtt"


def test_cancel_terminates_ffmpeg_when_stdout_is_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    class BlockingStdout:
        def __init__(self) -> None:
            self.reading = threading.Event()
            self.released = threading.Event()

        def __iter__(self):
            return self

        def __next__(self):
            self.reading.set()
            self.released.wait(timeout=3)
            raise StopIteration

    class BlockingProcess:
        def __init__(self) -> None:
            self.stdout = BlockingStdout()
            self.returncode = None
            self.terminated = False

        def poll(self):
            return self.returncode

        def terminate(self):
            self.terminated = True
            self.returncode = -15
            self.stdout.released.set()

        def wait(self, timeout=None):
            return self.returncode

        def kill(self):
            self.returncode = -9
            self.stdout.released.set()

    process = BlockingProcess()
    monkeypatch.setattr(
        "mediagrab.media_stream.subprocess.Popen", lambda *_args, **_kwargs: process
    )
    task = MediaStreamTask(
        "https://cdn.example/live.m3u8", tmp_path, ffmpeg_path="/fake/ffmpeg"
    )
    errors: list[BaseException] = []

    def run() -> None:
        try:
            task.run()
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=run)
    worker.start()
    assert process.stdout.reading.wait(timeout=1)
    task.cancel()
    worker.join(timeout=2)

    assert not worker.is_alive()
    assert process.terminated
    assert task.state == "cancelled"
    assert errors and isinstance(errors[0], DownloadError)
    assert not list(tmp_path.glob("*.mediagrab-part.*"))


def test_cancel_escalates_when_ffmpeg_ignores_terminate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    import time
    import subprocess

    class StubbornProcess:
        def __init__(self) -> None:
            self.stdout = io.StringIO("")
            self.terminated = threading.Event()
            self.killed = threading.Event()
            self.returncode = None

        def poll(self):
            return self.returncode

        def terminate(self):
            self.terminated.set()

        def wait(self, timeout=None):
            if not self.killed.wait(timeout):
                raise subprocess.TimeoutExpired("ffmpeg", timeout)
            return self.returncode

        def kill(self):
            self.returncode = -9
            self.killed.set()

    process = StubbornProcess()
    monkeypatch.setattr(
        "mediagrab.media_stream.subprocess.Popen", lambda *_args, **_kwargs: process
    )
    task = MediaStreamTask(
        "https://cdn.example/live.m3u8", tmp_path, ffmpeg_path="/fake/ffmpeg"
    )
    task._process = process
    task.cancel()
    assert process.terminated.wait(timeout=1)
    assert process.killed.wait(timeout=4)



def test_concurrent_run_starts_only_one_ffmpeg_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    task = MediaStreamTask(
        "https://cdn.example/live.m3u8", tmp_path, ffmpeg_path="/fake/ffmpeg"
    )
    process_starting = threading.Event()
    allow_process_start = threading.Event()
    calls = []
    errors = []

    def popen(command, **_kwargs):
        calls.append(command)
        process_starting.set()
        assert allow_process_start.wait(timeout=2)
        Path(command[-1]).write_bytes(b"stream")
        return FakeProcess("progress=end\n", 0)

    monkeypatch.setattr("mediagrab.media_stream.subprocess.Popen", popen)

    def first_run():
        try:
            task.run()
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=first_run)
    worker.start()
    assert process_starting.wait(timeout=1)

    with pytest.raises(DownloadError, match="cannot start"):
        task.run()

    allow_process_start.set()
    worker.join(timeout=2)

    assert not worker.is_alive()
    assert not errors
    assert len(calls) == 1
    assert task.state == "completed"


def test_concurrent_stream_tasks_reserve_distinct_temporary_and_final_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    both_started = threading.Event()
    lock = threading.Lock()
    started = 0
    temporary_paths: list[str] = []
    tasks = [
        MediaStreamTask(
            "https://one.example/video.m3u8", tmp_path,
            filename="same", ffmpeg_path="/fake/ffmpeg",
        ),
        MediaStreamTask(
            "https://two.example/video.m3u8", tmp_path,
            filename="same", ffmpeg_path="/fake/ffmpeg",
        ),
    ]
    results: list[Path] = []
    errors: list[BaseException] = []

    def popen(command, **_kwargs):
        nonlocal started
        with lock:
            started += 1
            temporary_paths.append(command[-1])
            if started == 2:
                both_started.set()
        assert both_started.wait(timeout=2)
        Path(command[-1]).write_bytes(f"stream-{started}".encode())
        return FakeProcess("progress=end\n", 0)

    monkeypatch.setattr("mediagrab.media_stream.subprocess.Popen", popen)

    def run(task: MediaStreamTask) -> None:
        try:
            results.append(task.run())
        except BaseException as exc:
            errors.append(exc)

    workers = [threading.Thread(target=run, args=(task,)) for task in tasks]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=4)

    assert all(not worker.is_alive() for worker in workers)
    assert not errors
    assert len(results) == 2
    assert len({path.name for path in results}) == 2
    assert len(set(temporary_paths)) == 2
    assert all(path.is_file() and path.stat().st_size > 0 for path in results)
    assert not list(tmp_path.glob("*.mediagrab-part.*"))


def test_ffmpeg_process_lifecycle_is_recorded_in_diagnostics(tmp_path: Path, monkeypatch) -> None:
    import json

    from mediagrab.diagnostics import configure_logging, shutdown_logging

    log_path = tmp_path / "diagnostics.jsonl"
    configure_logging("DEBUG", log_path)
    task = MediaStreamTask(
        "https://cdn.example/master.m3u8?token=private",
        tmp_path / "downloads",
        ffmpeg_path="/fake/ffmpeg",
    )

    def popen(command, **kwargs):
        Path(command[-1]).parent.mkdir(parents=True, exist_ok=True)
        Path(command[-1]).write_bytes(b"stream")
        process = FakeProcess("progress=end\\n", 0)
        process.pid = 43210
        return process

    monkeypatch.setattr("mediagrab.media_stream.subprocess.Popen", popen)
    try:
        task.run()
        records = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    finally:
        shutdown_logging()

    events = {record["event"]: record for record in records}
    assert events["ffmpeg_process_started"]["fields"]["ffmpeg_pid"] == 43210
    assert events["ffmpeg_process_exited"]["fields"]["return_code"] == 0
    assert "private" not in log_path.read_text(encoding="utf-8")



def test_output_reservation_is_released_when_ffmpeg_cannot_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mediagrab.downloader import release_output_path, reserve_output_path

    task = MediaStreamTask(
        "https://example.test/same.m3u8", tmp_path,
        filename="same", ffmpeg_path="/fake/ffmpeg",
    )

    def fail_to_start(*_args, **_kwargs):
        raise FileNotFoundError("ffmpeg executable disappeared")

    monkeypatch.setattr("mediagrab.media_stream.subprocess.Popen", fail_to_start)
    with pytest.raises(DownloadError, match="FFmpeg executable was not found"):
        task.run()

    claimed = reserve_output_path(tmp_path, "same.mkv")
    try:
        assert claimed == tmp_path / "same.mkv"
    finally:
        release_output_path(claimed)
