"""Tests for automatic download categories."""
import pytest

from mediagrab.categories import CATEGORIES, categorize_url


@pytest.mark.parametrize(("url", "expected"), [
    ("https://cdn.test/video.mp4", "Videos"),
    ("https://cdn.test/audio.mp3", "Audio"),
    ("https://cdn.test/en.srt", "Subtitles"),
    ("https://cdn.test/master.m3u8", "Streams"),
    ("https://cdn.test/manifest.mpd", "Streams"),
    ("https://site.test/page", "Files"),
])
def test_categorize_url(url: str, expected: str) -> None:
    assert categorize_url(url) == expected


def test_stream_task_forces_streams_category() -> None:
    assert categorize_url("https://cdn.test/file.bin", is_stream_task=True) == "Streams"


def test_category_names_include_all_filter() -> None:
    assert CATEGORIES[0] == "All"
    assert "Videos" in CATEGORIES
