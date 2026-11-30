"""Lightweight automatic categories for queued downloads."""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse

CATEGORIES = ("All", "Videos", "Audio", "Subtitles", "Streams", "Files")

_VIDEO_EXTENSIONS = {".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi", ".mpeg", ".mpg", ".ts"}
_AUDIO_EXTENSIONS = {".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".flac", ".weba"}
_SUBTITLE_EXTENSIONS = {".srt", ".vtt", ".ass", ".ssa", ".ttml", ".dfxp"}
_STREAM_EXTENSIONS = {".m3u8", ".mpd"}


@dataclass(frozen=True)
class CategoryRule:
    name: str
    extensions: frozenset[str]
    enabled: bool = True


DEFAULT_RULES = (
    CategoryRule("Videos", frozenset(_VIDEO_EXTENSIONS)),
    CategoryRule("Audio", frozenset(_AUDIO_EXTENSIONS)),
    CategoryRule("Subtitles", frozenset(_SUBTITLE_EXTENSIONS)),
    CategoryRule("Streams", frozenset(_STREAM_EXTENSIONS)),
)


def categorize_url(url: str, *, is_stream_task: bool = False) -> str:
    """Return the automatic category key for a URL."""
    path = urlparse(url).path.lower().rsplit("/", 1)[-1]
    suffix = "." + path.rsplit(".", 1)[-1] if "." in path else ""
    if is_stream_task or suffix in _STREAM_EXTENSIONS:
        return "Streams"
    for rule in DEFAULT_RULES:
        if rule.enabled and suffix in rule.extensions:
            return rule.name
    return "Files"
