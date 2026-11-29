"""Formatting helpers for download progress and status display."""

from __future__ import annotations


def format_queue_summary(active: int, bytes_per_second: float) -> str:
    """Compact live summary shown beside the queue footer."""
    if active <= 0:
        return "Idle"
    amount = max(float(bytes_per_second), 0.0)
    for unit in ("B/s", "KB/s", "MB/s", "GB/s"):
        if amount < 1024 or unit == "GB/s":
            return f"{active} active · {amount:.1f} {unit}"
        amount /= 1024
    return f"{active} active"


def format_eta(seconds: float | None) -> str | None:
    if seconds is None or seconds < 0 or seconds != seconds or seconds == float("inf"):
        return None
    remaining = int(seconds)
    if remaining < 60:
        return f"{remaining}s remaining"
    minutes, seconds = divmod(remaining, 60)
    if minutes < 60:
        return f"{minutes}m {seconds:02d}s remaining"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h {minutes:02d}m remaining"
    days, hours = divmod(hours, 24)
    return f"{days}d {hours}h remaining"

_FILE_TYPE_NAMES = {
    "m3u8": ("M3U8", "HLS playlist"),
    "mpd": ("MPD", "DASH manifest"),
    "srt": ("SRT", "Subtitle file"),
    "vtt": ("VTT", "Subtitle file"),
    "ass": ("ASS", "Subtitle file"),
    "ssa": ("SSA", "Subtitle file"),
    "ts": ("TS", "Video segment"),
    "m4s": ("M4S", "Video segment"),
    "mp4": ("MP4", "MP4 video"),
    "mkv": ("MKV", "MKV video"),
    "webm": ("WEBM", "WebM video"),
    "mov": ("MOV", "QuickTime video"),
    "avi": ("AVI", "AVI video"),
    "mp3": ("MP3", "Audio file"),
    "m4a": ("M4A", "Audio file"),
    "aac": ("AAC", "Audio file"),
    "flac": ("FLAC", "Audio file"),
    "ogg": ("OGG", "Audio file"),
    "opus": ("OPUS", "Audio file"),
    "wav": ("WAV", "Audio file"),
}


def file_type_chip(url: str) -> str:
    """Short file-type badge for a URL, e.g. M3U8, SRT or WEB."""
    from urllib.parse import urlparse
    path = urlparse(url).path.lower().rsplit("/", 1)[-1]
    suffix = path.rsplit(".", 1)[-1] if "." in path else ""
    return _FILE_TYPE_NAMES.get(suffix, ("WEB", "Web link"))[0]


def file_type_label(url: str) -> str:
    """Human-readable file type for a queue row subtitle."""
    from urllib.parse import urlparse
    path = urlparse(url).path.lower().rsplit("/", 1)[-1]
    suffix = path.rsplit(".", 1)[-1] if "." in path else ""
    return _FILE_TYPE_NAMES.get(suffix, ("WEB", "Web link"))[1]

