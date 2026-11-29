"""Input parsing for MediaGrab's command-line interface.

This module has no GTK dependency so command syntax and URL safety can be
tested in headless environments.
"""
from __future__ import annotations

from mediagrab.url_utils import is_valid_http_url

_USAGE = (
    "Usage: mediagrab [--help] | [--add-url|--add-candidate HTTP(S)_URL [TITLE]] | "
    "[--list|--status] | [--pause|--resume|--retry|--cancel QUEUE_ID]"
)

HELP_TEXT = """MediaGrab command-line options:
  --help, -h                 Show this help
  --add-url URL [TITLE]      Add a direct HTTP(S) download
  --add-candidate URL [TITLE] Add a media candidate for review
  --list                     Print queue entries as JSON
  --status                   Print queue counts as JSON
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


def parse_command(args: list[str]) -> tuple[str, str | None, str | None]:
    """Parse one supported CLI operation: (action, argument, optional title)."""
    if not args:
        return "activate", None, None
    if len(args) == 1 and args[0] in {"--help", "-h"}:
        return "help", None, None
    if len(args) == 1 and args[0] in {"--list", "--status"}:
        return args[0][2:], None, None

    if len(args) in {2, 3} and args[0] in {"--add-url", "--add-candidate"}:
        if not is_valid_http_url(args[1]):
            raise ValueError(
                "MediaGrab accepts only valid credential-free HTTP(S) URLs."
            )
        title = _clean_title(args[2]) if len(args) == 3 else None
        return args[0][2:], args[1], title

    if len(args) == 2 and args[0] in {"--pause", "--resume", "--retry", "--cancel"}:
        try:
            queue_id = int(args[1])
        except ValueError as exc:
            raise ValueError("Queue ID must be a positive integer.") from exc
        if queue_id < 1:
            raise ValueError("Queue ID must be a positive integer.")
        return args[0][2:], str(queue_id), None

    raise ValueError(_USAGE)
