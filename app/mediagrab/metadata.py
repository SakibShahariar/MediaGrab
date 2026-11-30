"""Best-effort local media metadata via ffprobe.

Metadata is optional: a missing or incompatible ffprobe never fails a download,
and only declared values from the file are returned.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any


def probe_media(path: str | Path, *, ffprobe_path: str | None = None) -> dict[str, Any]:
    """Return declared duration/resolution/codec/title data for a media file."""
    source = Path(path)
    executable = ffprobe_path or shutil.which("ffprobe")
    if executable is None or not source.is_file():
        return {}
    try:
        result = subprocess.run(
            [executable, "-v", "error", "-print_format", "json",
             "-show_format", "-show_streams", str(source)],
            check=False, capture_output=True, text=True, timeout=10,
        )
        if result.returncode:
            return {}
        payload = json.loads(result.stdout)
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, ValueError):
        return {}

    streams = payload.get("streams") if isinstance(payload.get("streams"), list) else []
    video = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"), None)
    metadata: dict[str, Any] = {}
    fmt = payload.get("format") if isinstance(payload.get("format"), dict) else {}
    tags = fmt.get("tags") if isinstance(fmt.get("tags"), dict) else {}
    if isinstance(tags.get("title"), str) and tags["title"].strip():
        metadata["title"] = tags["title"].strip()[:200]
    try:
        duration = float(fmt.get("duration", 0))
        if duration > 0:
            metadata["duration_seconds"] = round(duration, 1)
    except (TypeError, ValueError):
        pass
    if isinstance(video, dict):
        for key, target in (("width", "width"), ("height", "height")):
            value = video.get(key)
            if isinstance(value, int) and value > 0:
                metadata[target] = value
        if isinstance(video.get("codec_name"), str):
            metadata["video_codec"] = video["codec_name"]
    if isinstance(audio, dict) and isinstance(audio.get("codec_name"), str):
        metadata["audio_codec"] = audio["codec_name"]
    return metadata
