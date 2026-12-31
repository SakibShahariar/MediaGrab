"""Input parsing for MediaGrab's command-line interface.

This module has no GTK dependency so command syntax and URL safety can be
tested in headless environments.
"""
from __future__ import annotations

import json

from mediagrab.url_utils import is_valid_http_url

_USAGE = (
    "Usage: mediagrab [--help] | [--add-url|--add-candidate|--review-url HTTP(S)_URL [TITLE [FORMAT]]] | "
    "[--list|--status|--progress] | [--add-batch JSON] | [--add-stream|--review-stream JSON] | [--pause|--resume|--retry|--cancel QUEUE_ID]"
)

HELP_TEXT = """MediaGrab command-line options:
  --help, -h                 Show this help
  --add-url URL [TITLE [FORMAT]] Add a direct HTTP(S) download
  --add-candidate URL [TITLE [FORMAT]] Add a media candidate for review
  --review-url URL [TITLE [FORMAT]] Open download confirmation without queueing
  --add-url-metadata JSON       Add a download with browser size metadata
  --add-candidate-metadata JSON Add a detected candidate with browser size metadata
  --review-url-metadata JSON    Review a download with browser size metadata
  --format FORMAT            Output format for streams: mkv, mp4, m4a or vtt
  --list                     Print queue entries as JSON
  --status                   Print queue counts as JSON
  --progress                 Print queue counts and per-download progress as JSON
  --add-batch JSON           Add a batch of downloads from a JSON payload
  --add-stream JSON          Add a selected video stream with its audio rendition
  --review-stream JSON       Review a selected video stream without queueing
  --pause ID                 Pause a direct download
  --resume ID                Resume a download
  --retry ID                 Retry a download
  --cancel ID                Cancel a download
"""


def _clean_title(value: str) -> str | None:
    """Accept an optional display filename; reject control chars and paths."""
    if not isinstance(value, str):
        raise ValueError("TITLE must be a string")
    if len(value) > 200 or any(ord(char) < 32 for char in value):
        raise ValueError("TITLE must be at most 200 characters without control characters")
    if "/" in value or "\\" in value:
        raise ValueError("TITLE must not contain path separators")
    cleaned = value.strip()
    return cleaned or None


def parse_command(args: list[str]) -> tuple[str, str | None, str | None, str | None]:
    """Parse one CLI operation: (action, argument, optional title, optional format)."""
    if not args:
        return "activate", None, None, None
    if len(args) == 1 and args[0] in {"--help", "-h"}:
        return "help", None, None, None
    if len(args) == 1 and args[0] in {"--list", "--status", "--progress"}:
        return args[0][2:], None, None, None

    if len(args) == 2 and args[0] in {"--add-stream", "--review-stream"}:
        try:
            payload = json.loads(args[1])
        except json.JSONDecodeError as exc:
            raise ValueError("stream action requires a JSON object") from exc
        if not isinstance(payload, dict) or not is_valid_http_url(payload.get("url")):
            raise ValueError("stream action requires a valid video URL")
        if not is_valid_http_url(payload.get("audio_url")):
            raise ValueError("stream action requires a valid audio URL")
        if payload.get("format", "mp4") not in {"mkv", "mp4"}:
            raise ValueError("stream format must be mkv or mp4")
        title = payload.get("title")
        if title is not None:
            _clean_title(title)
        return ("review-stream" if args[0] == "--review-stream" else "add-stream"), args[1], None, None

    metadata_actions = {
        "--add-url-metadata": "add-url-metadata",
        "--add-candidate-metadata": "add-candidate-metadata",
        "--review-url-metadata": "review-url-metadata",
    }
    if len(args) == 2 and args[0] in metadata_actions:
        try:
            payload = json.loads(args[1])
        except json.JSONDecodeError as exc:
            raise ValueError("metadata handoff requires a JSON object") from exc
        if not isinstance(payload, dict) or not is_valid_http_url(payload.get("url")):
            raise ValueError("metadata handoff requires a valid URL")
        title = payload.get("title")
        if title is not None:
            _clean_title(title)
        size = payload.get("expected_size")
        if size is not None and (
            isinstance(size, bool) or not isinstance(size, int) or not 0 <= size <= 2**53 - 1
        ):
            raise ValueError("expected_size must be a non-negative safe integer")
        estimate = payload.get("estimated_size")
        if estimate is not None and (
            isinstance(estimate, bool) or not isinstance(estimate, int) or not 1 <= estimate <= 2**53 - 1
        ):
            raise ValueError("estimated_size must be a positive safe integer")
        output_format = payload.get("format")
        if output_format is not None and output_format not in {"mkv", "mp4", "m4a", "vtt"}:
            raise ValueError("FORMAT must be mkv, mp4, m4a or vtt")
        media_kind = payload.get("media_kind")
        if media_kind is not None and media_kind not in {"hls", "dash"}:
            raise ValueError("media_kind must be hls or dash")
        return metadata_actions[args[0]], args[1], None, None

    if len(args) == 2 and args[0] == "--add-batch":
        try:
            payload = json.loads(args[1])
        except json.JSONDecodeError as exc:
            raise ValueError("add-batch requires a JSON object") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("batch"), str) or not isinstance(payload.get("items"), list):
            raise ValueError("add-batch requires batch and items fields")
        for item in payload["items"]:
            if not isinstance(item, dict) or not is_valid_http_url(item.get("url")):
                raise ValueError("batch contains an invalid URL")
        return "add-batch", args[1], None, None

    candidate_kinds = {"--add-candidate-hls": "add-candidate-hls", "--add-candidate-dash": "add-candidate-dash", "--review-url-hls": "review-url-hls", "--review-url-dash": "review-url-dash"}
    if len(args) in {2, 3, 4} and (args[0] in {"--add-url", "--add-candidate", "--review-url"} or args[0] in candidate_kinds):
        if not is_valid_http_url(args[1]):
            raise ValueError(
                "MediaGrab accepts only valid credential-free HTTP(S) URLs."
            )
        title = _clean_title(args[2]) if len(args) >= 3 else None
        output_format = None
        if len(args) == 4:
            if args[3] not in {"mkv", "mp4", "m4a", "vtt"}:
                raise ValueError("FORMAT must be mkv, mp4, m4a or vtt")
            output_format = args[3]
        return candidate_kinds.get(args[0], args[0][2:]), args[1], title, output_format

    if len(args) == 2 and args[0] in {"--pause", "--resume", "--retry", "--cancel"}:
        try:
            queue_id = int(args[1])
        except ValueError as exc:
            raise ValueError("Queue ID must be a positive integer.") from exc
        if queue_id < 1:
            raise ValueError("Queue ID must be a positive integer.")
        return args[0][2:], str(queue_id), None, None

    raise ValueError(_USAGE)
