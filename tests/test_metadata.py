"""Tests for optional media metadata probing."""
import shutil
import subprocess
from pathlib import Path

import pytest

from mediagrab.metadata import probe_media


def test_probe_media_returns_declared_values(tmp_path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("ffmpeg not installed")
    source = tmp_path / "clip.mp4"
    generated = subprocess.run(
        [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", "testsrc=size=160x90:rate=10",
         "-t", "1", "-c:v", "mpeg4", "-y", str(source)],
        capture_output=True, check=False,
    )
    if generated.returncode:
        pytest.skip("installed ffmpeg cannot generate the fixture")
    result = probe_media(source)
    assert result["width"] == 160
    assert result["height"] == 90
    assert result["duration_seconds"] > 0


def test_probe_media_fails_softly(tmp_path: Path) -> None:
    assert probe_media(tmp_path / "missing.mp4") == {}
    bogus = tmp_path / "bad.mp4"
    bogus.write_bytes(b"not media")
    assert probe_media(bogus) == {}


def test_extract_thumbnail_creates_local_frame(tmp_path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("ffmpeg not installed")
    source = tmp_path / "clip.mp4"
    generated = subprocess.run(
        [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", "testsrc=size=160x90:rate=10",
         "-t", "2", "-c:v", "mpeg4", "-y", str(source)],
        capture_output=True, check=False,
    )
    if generated.returncode:
        pytest.skip("installed ffmpeg cannot generate the fixture")
    from mediagrab.metadata import extract_thumbnail
    thumb = tmp_path / "thumb.png"
    assert extract_thumbnail(source, thumb) is True
    assert thumb.is_file() and thumb.stat().st_size > 0
    assert extract_thumbnail(tmp_path / "missing.mp4", thumb) is False
