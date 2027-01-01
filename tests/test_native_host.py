"""Tests for the browser native-messaging boundary."""
from __future__ import annotations

import io
import json
import os
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from mediagrab.native_host import (
    MAX_MESSAGE_BYTES,
    ProtocolError,
    _store_browser_thumbnail,
    handle_message,
    read_message,
    validate_message,
    write_message,
)


@pytest.mark.parametrize("message_type", ["add-url", "add-candidate", "review-url"])
def test_validates_supported_url_messages(message_type: str) -> None:
    assert validate_message({"version": 1, "type": message_type, "url": "https://example.test/video.mp4?sig=x"}) == "https://example.test/video.mp4?sig=x"



def test_rejects_unhashable_message_type() -> None:
    with pytest.raises(ProtocolError, match="unsupported message type"):
        validate_message({"version": 1, "type": [], "url": "https://example.test/video.mp4"})


@pytest.mark.parametrize("url", [
    "file:///etc/passwd",
    "javascript:alert(1)",
    "https:///missing-host",
    "https://user:secret@example.test/file",
    "",
    12,
])
def test_rejects_unsafe_or_invalid_urls(url: object) -> None:
    with pytest.raises(ProtocolError):
        validate_message({"version": 1, "type": "add-url", "url": url})


@pytest.mark.parametrize("message", [
    None,
    [],
    {"version": 2, "type": "add-url", "url": "https://example.test/a"},
    {"version": 1, "type": "delete-files", "url": "https://example.test/a"},
])
def test_rejects_unknown_message_shapes(message: object) -> None:
    with pytest.raises(ProtocolError):
        validate_message(message)


def test_reads_and_writes_native_message_frame() -> None:
    source = io.BytesIO()
    payload = {"version": 1, "type": "add-url", "url": "https://example.test/a"}
    write_message(source, payload)
    source.seek(0)
    assert read_message(source) == payload
    assert read_message(source) is None


def test_rejects_truncated_and_oversized_frames() -> None:
    with pytest.raises(ProtocolError, match="truncated message length"):
        read_message(io.BytesIO(b"\x01"))
    with pytest.raises(ProtocolError, match="message size"):
        read_message(io.BytesIO(struct.pack("<I", MAX_MESSAGE_BYTES + 1)))


def test_rejects_truncated_body_and_invalid_json() -> None:
    with pytest.raises(ProtocolError, match="truncated message body"):
        read_message(io.BytesIO(struct.pack("<I", 10) + b"{}"))
    payload = b"{bad"
    with pytest.raises(ProtocolError, match="valid UTF-8 JSON"):
        read_message(io.BytesIO(struct.pack("<I", len(payload)) + payload))


@pytest.mark.parametrize(
    ("message_type", "argument"),
    [("add-url", "--add-url"), ("add-candidate", "--add-candidate"), ("review-url", "--review-url")],
)
def test_handoff_uses_argument_vector_and_does_not_leak_url(
    monkeypatch, message_type: str, argument: str
) -> None:
    seen = {}

    class Result:
        returncode = 0

    def fake_run(args, **kwargs):
        seen["args"] = args
        seen["kwargs"] = kwargs
        return Result()

    monkeypatch.setattr("mediagrab.native_host.subprocess.run", fake_run)
    url = "https://example.test/file.mp4?signature=secret"
    assert handle_message({"version": 1, "type": message_type, "url": url}) == {"version": 1, "ok": True}
    action = "review-url-metadata" if message_type == "review-url" else "add-candidate-metadata" if message_type == "add-candidate" else "add-url-metadata"
    assert seen["args"][0:2] == ["mediagrab", "--" + action]
    assert json.loads(seen["args"][2]) == {"url": url}
    assert "shell" not in seen["kwargs"]
    assert seen["kwargs"]["stdout"] is not None


@pytest.mark.parametrize(
    ("message_type", "media_kind"),
    [("add-url", None), ("add-candidate", "hls"), ("review-url", None)],
)
def test_handoff_forwards_only_sanitized_source_page_for_all_media_actions(
    monkeypatch, message_type: str, media_kind: str | None,
) -> None:
    seen = {}

    class Result:
        returncode = 0

    def fake_run(args, **kwargs):
        seen["args"] = args
        return Result()

    monkeypatch.setattr("mediagrab.native_host.subprocess.run", fake_run)
    message = {
        "version": 1,
        "type": message_type,
        "url": "https://cdn.example.test/master.m3u8?sig=secret",
        "source_page_url": "https://atlantic.bz/watch/672?session=private#player",
    }
    if media_kind:
        message["media_kind"] = media_kind
    assert handle_message(message) == {"version": 1, "ok": True}
    forwarded = json.loads(seen["args"][2])
    assert forwarded["source_page_url"] == "https://atlantic.bz/watch/672"
    assert "session=private" not in seen["args"][2]


@pytest.mark.parametrize("source_page_url", [
    "javascript:alert(1)",
    "https://user:pass@example.test/watch",
    "file:///etc/passwd",
    "https://example.test/watch\nX-Evil: yes",
])
@pytest.mark.parametrize("message_type", ["add-url", "add-candidate", "review-url"])
def test_handoff_rejects_unsafe_source_page_url(
    monkeypatch, source_page_url: str, message_type: str,
) -> None:
    monkeypatch.setattr(
        "mediagrab.native_host.subprocess.run",
        lambda *args, **kwargs: pytest.fail("unsafe source page reached subprocess"),
    )
    message = {
        "version": 1, "type": message_type,
        "url": "https://cdn.example.test/master.m3u8",
        "source_page_url": source_page_url,
    }
    if message_type == "add-candidate":
        message["media_kind"] = "hls"
    with pytest.raises(ProtocolError):
        handle_message(message)


@pytest.mark.parametrize(
    ("message_type", "expected_argument"),
    [("add-url", "--add-url"), ("add-candidate", "--add-candidate"), ("review-url", "--review-url")],
)
def test_native_host_process_frames_and_hands_off_to_desktop(
    tmp_path: Path, message_type: str, expected_argument: str
) -> None:
    binary_directory = tmp_path / "bin"
    binary_directory.mkdir()
    capture_path = tmp_path / "arguments.json"
    executable = binary_directory / "mediagrab"
    executable.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys

with open(os.environ["MEDIAGRAB_CAPTURE"], "w", encoding="utf-8") as output:
    json.dump(sys.argv[1:], output)
""",
        encoding="utf-8",
    )
    executable.chmod(0o755)

    url = "https://media.example.test/master.m3u8?signature=private"
    payload = json.dumps({
        "version": 1,
        "type": message_type,
        "url": url,
    }).encode("utf-8")
    environment = os.environ.copy()
    environment["PATH"] = str(binary_directory) + os.pathsep + environment.get("PATH", "")
    environment["MEDIAGRAB_CAPTURE"] = str(capture_path)

    result = subprocess.run(
        [sys.executable, "-m", "mediagrab.native_host"],
        input=struct.pack("<I", len(payload)) + payload,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=environment,
        timeout=30,
        check=False,
    )

    assert result.returncode == 0
    assert result.stderr == b""
    response_length = struct.unpack("<I", result.stdout[:4])[0]
    response = json.loads(result.stdout[4:4 + response_length])
    assert response == {"version": 1, "ok": True}
    captured = json.loads(capture_path.read_text(encoding="utf-8"))
    action = "review-url-metadata" if message_type == "review-url" else "add-candidate-metadata" if message_type == "add-candidate" else "add-url-metadata"
    assert captured[0] == "--" + action
    assert json.loads(captured[1]) == {"url": url}


def test_status_message_returns_only_queue_counts(tmp_path: Path) -> None:
    fake = tmp_path / "fake-mediagrab"
    fake.write_text('#!/bin/sh\nprintf \'{"total":2,"active":1,"completed":1,"failed":0,"queued":0}\'\n')
    fake.chmod(0o700)
    response = handle_message(
        {"version": 1, "type": "get-status"}, executable=str(fake)
    )
    assert response["ok"] is True
    assert response["status"]["active"] == 1
    assert "url" not in response


def test_status_message_fails_safely_when_app_unavailable(tmp_path: Path) -> None:
    fake = tmp_path / "missing-mediagrab"
    response = handle_message({"version": 1, "type": "get-status"}, executable=str(fake))
    assert response["ok"] is False
    assert "status" not in response


def test_title_is_forwarded_to_cli_and_unsafe_titles_rejected(tmp_path: Path) -> None:
    log = tmp_path / "args.txt"
    fake = tmp_path / "fake-mediagrab"
    fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {log}\n')
    fake.chmod(0o700)
    response = handle_message(
        {"version": 1, "type": "add-url", "url": "https://example.test/a.m3u8",
         "title": "The Melody of Love - Episode 1"}, executable=str(fake)
    )
    assert response["ok"] is True
    args = log.read_text().splitlines()
    assert args[0] == "--add-url-metadata"
    assert json.loads(args[1]) == {
        "url": "https://example.test/a.m3u8",
        "title": "The Melody of Love - Episode 1",
    }
    with pytest.raises(ProtocolError, match="title"):
        handle_message(
            {"version": 1, "type": "add-url", "url": "https://example.test/a", "title": "../etc/passwd"},
            executable=str(fake),
        )


@pytest.mark.parametrize("output_format", ["mkv", "mp4", "m4a", "vtt"])
def test_format_is_forwarded_and_validated(tmp_path: Path, output_format: str) -> None:
    log = tmp_path / "args.txt"
    fake = tmp_path / "fake-mediagrab"
    fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {log}\n')
    fake.chmod(0o700)
    response = handle_message(
        {"version": 1, "type": "add-url", "url": "https://example.test/a.m3u8",
         "title": "Episode 1", "format": output_format}, executable=str(fake)
    )
    assert response["ok"] is True
    args = log.read_text().splitlines()
    assert args[0] == "--add-url-metadata"
    assert json.loads(args[1]) == {
        "url": "https://example.test/a.m3u8", "title": "Episode 1", "format": output_format,
    }
    with pytest.raises(ProtocolError, match="format"):
        handle_message(
            {"version": 1, "type": "add-url", "url": "https://example.test/a", "format": "avi"},
            executable=str(fake),
        )


@pytest.mark.parametrize(("message_type", "expected_argument"), [("add-url", "--add-stream"), ("review-url", "--review-stream")])
def test_selected_video_and_audio_are_forwarded_as_one_stream_payload(tmp_path: Path, message_type: str, expected_argument: str) -> None:
    log = tmp_path / "args.json"
    fake = tmp_path / "fake-mediagrab"
    fake.write_text(f'#!/usr/bin/env python3\nimport json,sys\nopen({str(log)!r},"w").write(json.dumps(sys.argv[1:]))\n')
    fake.chmod(0o700)
    response = handle_message({
        "version": 1, "type": message_type,
        "url": "https://cdn.example.test/video.m3u8",
        "audio_url": "https://cdn.example.test/audio.m3u8",
        "title": "Episode", "format": "mp4",
        "source_page_url": "https://atlantic.bz/watch/672?session=private#player",
    }, executable=str(fake))
    assert response["ok"] is True
    args = json.loads(log.read_text())
    assert args[0] == expected_argument
    payload = json.loads(args[1])
    assert payload["url"].endswith("video.m3u8")
    assert payload["audio_url"].endswith("audio.m3u8")
    assert payload["title"] == "Episode"
    assert payload["source_page_url"] == "https://atlantic.bz/watch/672"


@pytest.mark.parametrize("message_type", ["add-url", "review-url"])
@pytest.mark.parametrize("with_audio_url", [False, True])
def test_audio_only_flag_is_forwarded_for_standalone_and_combined_streams(
    tmp_path: Path, message_type: str, with_audio_url: bool,
) -> None:
    log = tmp_path / "audio-only.json"
    fake = tmp_path / "fake-mediagrab"
    fake.write_text(f'#!/usr/bin/env python3\nimport json,sys\nopen({str(log)!r},"w").write(json.dumps(sys.argv[1:]))\n')
    fake.chmod(0o700)
    message = {
        "version": 1, "type": message_type,
        "url": "https://cdn.example.test/audio.m3u8",
        "format": "m4a", "audio_only": True,
    }
    if with_audio_url:
        message["audio_url"] = "https://cdn.example.test/audio-track.m3u8"
    assert handle_message(message, executable=str(fake))["ok"] is True
    args = json.loads(log.read_text())
    expected_action = (
        "--review-stream" if message_type == "review-url" else "--add-stream"
    ) if with_audio_url else (
        "--review-url-metadata" if message_type == "review-url" else "--add-url-metadata"
    )
    assert args[0] == expected_action
    payload = json.loads(args[1])
    assert payload["audio_only"] is True
    assert payload["format"] == "m4a"
    assert payload["audio_url"] if with_audio_url else "audio_url" not in payload


@pytest.mark.parametrize("audio_only", [1, "true", None])
def test_audio_only_flag_must_be_boolean(audio_only: object) -> None:
    with pytest.raises(ProtocolError, match="audio_only"):
        handle_message({
            "version": 1, "type": "add-url",
            "url": "https://cdn.example.test/audio.m3u8",
            "audio_only": audio_only,
        })


def test_batch_message_is_forwarded_as_json(tmp_path: Path) -> None:
    log = tmp_path / "args.txt"
    fake = tmp_path / "fake-mediagrab"
    fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {log}\n')
    fake.chmod(0o700)
    response = handle_message({
        "version": 1, "type": "add-batch", "batch": "batch-1",
        "items": [{"url": "https://example.test/a", "title": "A", "format": "mp4"}],
    }, executable=str(fake))
    assert response["ok"] is True
    args = log.read_text().splitlines()
    assert args[0] == "--add-batch"
    assert json.loads(args[1])["items"][0]["title"] == "A"


def test_candidate_manifest_kind_selects_typed_cli_action(tmp_path: Path) -> None:
    log = tmp_path / "args.txt"
    fake = tmp_path / "fake-mediagrab"
    fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {log}\n')
    fake.chmod(0o700)
    response = handle_message(
        {"version": 1, "type": "review-url", "url": "https://cdn.example.test/stream?id=1", "media_kind": "hls"},
        executable=str(fake),
    )
    assert response["ok"] is True
    args = log.read_text().splitlines()
    assert args[0] == "--review-url-metadata"
    assert json.loads(args[1]) == {
        "url": "https://cdn.example.test/stream?id=1", "media_kind": "hls",
    }
    with pytest.raises(ProtocolError, match="media_kind"):
        handle_message({"version": 1, "type": "add-candidate", "url": "https://cdn.example.test/x", "media_kind": "video"}, executable=str(fake))


def test_browser_poster_is_bounded_and_cached_by_source_url(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    url = "https://media.example.test/watch?id=42"
    image = b"\xff\xd8\xff" + b"poster-bytes"
    import base64
    from hashlib import sha256

    message = {
        "version": 1,
        "type": "add-candidate",
        "url": url,
        "thumbnail_data": "data:image/jpeg;base64," + base64.b64encode(image).decode("ascii"),
        "duration_seconds": 125.5,
        "width": 1920,
        "height": 1080,
    }
    _store_browser_thumbnail(url, message)
    digest = sha256(url.encode("utf-8")).hexdigest()
    directory = tmp_path / "mediagrab" / "thumbnails"
    assert (directory / f"browser-{digest}.jpg").read_bytes() == image
    metadata = json.loads((directory / f"browser-{digest}.json").read_text())
    assert metadata == {"duration_seconds": 125.5, "width": 1920, "height": 1080}


def test_browser_poster_rejects_oversized_or_non_jpeg_data(tmp_path: Path, monkeypatch) -> None:
    import base64
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    url = "https://media.example.test/watch"
    for image in (b"not-a-jpeg", b"\xff\xd8\xff" + b"x" * (96 * 1024 + 1)):
        message = {
            "version": 1,
            "type": "add-url",
            "url": url,
            "thumbnail_data": "data:image/jpeg;base64," + base64.b64encode(image).decode("ascii"),
        }
        with pytest.raises(ProtocolError, match="thumbnail_data"):
            _store_browser_thumbnail(url, message)


def test_browser_duration_metadata_is_kept_when_no_poster_exists(tmp_path: Path, monkeypatch) -> None:
    from hashlib import sha256
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    url = "https://media.example.test/watch?episode=2"
    _store_browser_thumbnail(url, {
        "version": 1, "type": "add-url", "url": url,
        "duration_seconds": 95, "width": 1280, "height": 720,
    })
    digest = sha256(url.encode("utf-8")).hexdigest()
    directory = tmp_path / "mediagrab" / "thumbnails"
    assert not (directory / f"browser-{digest}.jpg").exists()
    metadata = json.loads((directory / f"browser-{digest}.json").read_text())
    assert metadata == {"duration_seconds": 95.0, "width": 1280, "height": 720}



def test_expected_size_is_validated_and_forwarded_to_desktop(monkeypatch) -> None:
    seen = {}

    class Result:
        returncode = 0

    def fake_run(args, **kwargs):
        seen["args"] = args
        return Result()

    monkeypatch.setattr("mediagrab.native_host.subprocess.run", fake_run)
    message = {
        "version": 1, "type": "add-url",
        "url": "https://cdn.example.test/video.mp4",
        "title": "Video.mp4", "expected_size": 123456789,
    }
    assert handle_message(message) == {"version": 1, "ok": True}
    assert seen["args"][:2] == ["mediagrab", "--add-url-metadata"]
    assert json.loads(seen["args"][2]) == {
        "url": message["url"], "title": "Video.mp4", "expected_size": 123456789,
    }


def test_estimated_size_is_validated_and_forwarded_to_desktop(monkeypatch) -> None:
    seen = {}

    class Result:
        returncode = 0

    def fake_run(args, **kwargs):
        seen["args"] = args
        return Result()

    monkeypatch.setattr("mediagrab.native_host.subprocess.run", fake_run)
    message = {
        "version": 1, "type": "add-candidate",
        "url": "https://cdn.example.test/video.mp4",
        "title": "Video.mp4", "estimated_size": 987654321,
    }
    assert handle_message(message) == {"version": 1, "ok": True}
    assert seen["args"][:2] == ["mediagrab", "--add-candidate-metadata"]
    assert json.loads(seen["args"][2]) == {
        "url": message["url"], "title": "Video.mp4", "estimated_size": 987654321,
    }


@pytest.mark.parametrize("value", [True, 0, -1, 1.5, "123", 2**53])
def test_estimated_size_rejects_invalid_values(monkeypatch, value) -> None:
    with pytest.raises(ProtocolError, match="estimated_size"):
        handle_message({
            "version": 1, "type": "add-url",
            "url": "https://cdn.example.test/video.mp4",
            "estimated_size": value,
        })


@pytest.mark.parametrize("value", [True, -1, 1.5, "123", 2**53])
def test_expected_size_rejects_invalid_values(monkeypatch, value) -> None:
    with pytest.raises(ProtocolError, match="expected_size"):
        handle_message({
            "version": 1, "type": "add-url",
            "url": "https://cdn.example.test/video.mp4",
            "expected_size": value,
        })


def test_estimated_size_is_forwarded_for_muxed_stream_review(monkeypatch) -> None:
    seen = {}

    class Result:
        returncode = 0

    def fake_run(args, **kwargs):
        seen["args"] = args
        return Result()

    monkeypatch.setattr("mediagrab.native_host.subprocess.run", fake_run)
    message = {
        "version": 1, "type": "review-url",
        "url": "https://cdn.example.test/video.m3u8",
        "audio_url": "https://cdn.example.test/audio.m3u8",
        "estimated_size": 987654321,
    }
    assert handle_message(message) == {"version": 1, "ok": True}
    assert seen["args"][:2] == ["mediagrab", "--review-stream"]
    payload = json.loads(seen["args"][2])
    assert payload["estimated_size"] == 987654321
    assert payload["audio_url"] == message["audio_url"]


def test_review_url_estimated_size_is_forwarded_to_desktop(monkeypatch):
    seen = {}

    class Result:
        returncode = 0

    def fake_run(args, **kwargs):
        seen["args"] = args
        return Result()

    monkeypatch.setattr("mediagrab.native_host.subprocess.run", fake_run)
    message = {
        "version": 1,
        "type": "review-url",
        "url": "https://cdn.example.test/video.mp4?token=private",
        "title": "Video.mp4",
        "format": "mp4",
        "estimated_size": 987654321,
    }
    assert handle_message(message) == {"version": 1, "ok": True}
    assert seen["args"][:2] == ["mediagrab", "--review-url-metadata"]
    assert json.loads(seen["args"][2]) == {
        "url": message["url"],
        "title": "Video.mp4",
        "format": "mp4",
        "estimated_size": 987654321,
    }
