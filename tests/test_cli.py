from __future__ import annotations

import json
from pathlib import Path

import pytest

from mediagrab.cli import parse_command


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ([], ("activate", None, None, None)),
        (["--help"], ("help", None, None, None)),
        (["-h"], ("help", None, None, None)),
        (["--list"], ("list", None, None, None)),
        (["--status"], ("status", None, None, None)),
        (["--progress"], ("progress", None, None, None)),
        (["--add-url", "https://example.test/video.mp4"], ("add-url", "https://example.test/video.mp4", None, None)),
        (["--add-candidate", "http://example.test/master.m3u8"], ("add-candidate", "http://example.test/master.m3u8", None, None)),
        (["--review-url", "https://example.test/file.mp4", "Episode.mp4"], ("review-url", "https://example.test/file.mp4", "Episode.mp4", None)),
        (["--pause", "2"], ("pause", "2", None, None)),
        (["--resume", "3"], ("resume", "3", None, None)),
        (["--retry", "4"], ("retry", "4", None, None)),
        (["--cancel", "5"], ("cancel", "5", None, None)),
    ],
)
def test_parse_supported_commands(args, expected) -> None:
    assert parse_command(args) == expected


@pytest.mark.parametrize(
    "args",
    [
        ["--add-url", "file:///etc/passwd"],
        ["--add-url", "https://user:secret@example.test/file"],
        ["--add-url", "https://[invalid/file"],
        ["--add-url", "https://example.test:invalid/file"],
        ["--add-url", "https://example.test/\nforged"],
        ["--pause", "0"],
        ["--resume", "-1"],
        ["--retry", "one"],
        ["--cancel", "1.5"],
        ["--delete", "1"],
        ["--list", "extra"],
    ],
)
def test_parse_rejects_invalid_commands_and_arguments(args) -> None:
    with pytest.raises(ValueError):
        parse_command(args)



def test_help_text_documents_every_supported_operation() -> None:
    from mediagrab.cli import HELP_TEXT

    for option in (
        "--help", "--add-url", "--add-candidate", "--review-url", "--list", "--status", "--progress",
        "--review-stream", "--pause", "--resume", "--retry", "--cancel",
    ):
        assert option in HELP_TEXT


def test_command_line_output_uses_print_literal_with_real_newline() -> None:
    source = (Path(__file__).resolve().parents[1] / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    assert "command_line.print(" not in source
    assert 'command_line.print_literal(f"{exc}\\n")' in source
    assert 'command_line.print_literal(result + "\\n")' in source

    # The behavioral part needs PyGObject, which CI's plain Python jobs lack.
    pytest.importorskip("gi")
    from mediagrab.main import MediaGrabApplication

    class FakeApp:
        def _execute_external_command(self, action: str, argument: str | None = None, title: str | None = None, output_format: str | None = None) -> str:
            return "help text"

    class FakeCommandLine:
        def __init__(self, args: list[str]) -> None:
            self._args = args
            self.output: list[str] = []

        def get_arguments(self) -> list[str]:
            return self._args

        def print_literal(self, text: str) -> None:
            self.output.append(text)

    help_line = FakeCommandLine(["mediagrab", "--help"])
    assert MediaGrabApplication._on_command_line(FakeApp(), object(), help_line) == 0
    assert len(help_line.output) == 1
    assert help_line.output[0].endswith("\n")

    error_line = FakeCommandLine(["mediagrab", "--delete", "1"])
    assert MediaGrabApplication._on_command_line(FakeApp(), object(), error_line) == 2
    assert len(error_line.output) == 1
    assert error_line.output[0].endswith("\n")


@pytest.mark.parametrize("output_format", ["mkv", "mp4", "m4a", "vtt"])
def test_parse_add_url_with_title(output_format: str) -> None:
    assert parse_command(["--add-url", "https://example.test/a.m3u8", "My Media", output_format]) == (
        "add-url", "https://example.test/a.m3u8", "My Media", output_format
    )


def test_parse_rejects_unsafe_titles() -> None:
    for title in ("../etc/passwd", "a/b", "x\ny", "x" * 201):
        with pytest.raises(ValueError):
            parse_command(["--add-url", "https://example.test/a.mp4", title])


def test_parse_rejects_invalid_format() -> None:
    with pytest.raises(ValueError, match="FORMAT"):
        parse_command(["--add-url", "https://example.test/a", "Title", "avi"])


def test_progress_action_is_printed() -> None:
    from pathlib import Path
    source = (Path(__file__).resolve().parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert 'action in {"help", "list", "status", "progress"}' in source


def test_parse_add_stream_with_audio_rendition() -> None:
    payload = json.dumps({
        "url": "https://cdn.example.test/video.m3u8",
        "audio_url": "https://cdn.example.test/audio.m3u8",
        "format": "mp4",
        "title": "Episode",
    })
    action, argument, title, output_format = parse_command(["--add-stream", payload])
    assert action == "add-stream"
    assert json.loads(argument)["audio_url"].endswith("audio.m3u8")
    assert title is None and output_format is None


def test_batch_command_resolves_window_before_using_it() -> None:
    source = (Path(__file__).resolve().parents[1] / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    handler = source.split("    def _execute_external_command(", 1)[1]
    batch = handler.index('if action == "add-batch":')
    window = handler.index("window = self.get_active_window()")
    assert window < batch
    assert 'if not isinstance(window, MediaGrabWindow):' in handler[:batch]
    assert "window.add_download_url(" in handler[batch:]


def test_parse_review_stream_payload() -> None:
    payload = json.dumps({"url": "https://example.test/video.m3u8", "audio_url": "https://example.test/audio.m3u8", "title": "Episode", "format": "mp4"})
    action, argument, title, output_format = parse_command(["--review-stream", payload])
    assert action == "review-stream"
    assert json.loads(argument)["audio_url"].endswith("audio.m3u8")
    assert title is None and output_format is None


def test_parse_add_batch() -> None:
    payload = json.dumps({"batch": "b1", "items": [{"url": "https://example.test/a"}]})
    action, argument, title, output_format = parse_command(["--add-batch", payload])
    assert action == "add-batch"
    assert json.loads(argument)["batch"] == "b1"
    assert title is None and output_format is None


def test_parse_rejects_invalid_batch() -> None:
    with pytest.raises(ValueError, match="JSON"):
        parse_command(["--add-batch", "not json"])
    with pytest.raises(ValueError, match="invalid URL"):
        parse_command(["--add-batch", json.dumps({"batch": "b1", "items": [{"url": "file:///etc/passwd"}]})])



def test_parse_browser_metadata_handoff_with_exact_size() -> None:
    payload = json.dumps({
        "url": "https://cdn.example.test/video.mp4",
        "title": "Video.mp4",
        "format": "mp4",
        "expected_size": 123456789,
    })
    action, argument, title, output_format = parse_command(["--add-url-metadata", payload])
    assert action == "add-url-metadata"
    assert json.loads(argument)["expected_size"] == 123456789
    assert title is None and output_format is None


@pytest.mark.parametrize("size", [True, -1, 1.25, "100", 2**53])
def test_parse_browser_metadata_rejects_invalid_expected_size(size) -> None:
    payload = json.dumps({"url": "https://example.test/file.mp4", "expected_size": size})
    with pytest.raises(ValueError, match="expected_size"):
        parse_command(["--add-url-metadata", payload])


def test_parse_browser_metadata_validates_media_kind() -> None:
    payload = json.dumps({
        "url": "https://example.test/stream",
        "media_kind": "hls",
    })
    action, argument, title, output_format = parse_command(["--add-candidate-metadata", payload])
    assert action == "add-candidate-metadata"
    assert json.loads(argument)["media_kind"] == "hls"
    assert title is None and output_format is None
    invalid = json.dumps({"url": "https://example.test/stream", "media_kind": "video"})
    with pytest.raises(ValueError, match="media_kind"):
        parse_command(["--add-candidate-metadata", invalid])


def test_parse_browser_review_metadata_preserves_estimated_size():
    payload = json.dumps({
        "url": "https://cdn.example.test/video.mp4",
        "title": "Video.mp4",
        "format": "mp4",
        "estimated_size": 987654321,
    })
    action, argument, title, output_format = parse_command(["--review-url-metadata", payload])
    assert action == "review-url-metadata"
    assert json.loads(argument) == json.loads(payload)
    assert title is None and output_format is None


@pytest.mark.parametrize("size", [True, 0, -1, 1.25, "100", 2**53])
def test_parse_browser_metadata_rejects_invalid_estimated_size(size):
    payload = json.dumps({"url": "https://example.test/file.mp4", "estimated_size": size})
    with pytest.raises(ValueError, match="estimated_size"):
        parse_command(["--review-url-metadata", payload])
