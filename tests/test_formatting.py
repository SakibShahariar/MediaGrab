"""Tests for progress ETA formatting."""

import pytest

from mediagrab.formatting import format_eta


@pytest.mark.parametrize(("seconds", "expected"), [(0, "0s remaining"), (59.9, "59s remaining"), (60, "1m 00s remaining"), (125, "2m 05s remaining"), (3600, "1h 00m remaining"), (90061, "1d 1h remaining")])
def test_format_eta(seconds: float, expected: str) -> None:
    assert format_eta(seconds) == expected


@pytest.mark.parametrize("seconds", [None, -1, float("nan"), float("inf")])
def test_unavailable_eta_returns_none(seconds: float | None) -> None:
    assert format_eta(seconds) is None


@pytest.mark.parametrize(("active", "speed", "expected"), [
    (0, 0, "Idle"),
    (1, 512, "1 active · 512.0 B/s"),
    (2, 2 * 1024 * 1024, "2 active · 2.0 MB/s"),
])
def test_format_queue_summary(active: int, speed: float, expected: str) -> None:
    from mediagrab.formatting import format_queue_summary
    assert format_queue_summary(active, speed) == expected


@pytest.mark.parametrize(("url", "chip", "label"), [
    ("https://cdn.test/master.m3u8", "M3U8", "HLS playlist"),
    ("https://cdn.test/manifest.mpd", "MPD", "DASH manifest"),
    ("https://cdn.test/en.srt", "SRT", "Subtitle file"),
    ("https://cdn.test/seg.ts", "TS", "Video segment"),
    ("https://site.test/page", "WEB", "Web link"),
])
def test_file_type_helpers(url: str, chip: str, label: str) -> None:
    from mediagrab.formatting import file_type_chip, file_type_label
    assert file_type_chip(url) == chip
    assert file_type_label(url) == label


@pytest.mark.parametrize(("url", "title"), [
    ("https://cdn.test/11186/Ep2.v792_index.ts", "Ep2"),
    ("https://cdn.test/11186/8034abc.en.srt", "English subtitles"),
    ("https://kisskh.do/", "Page from kisskh.do"),
    ("https://cdn.test/master.m3u8", "master"),
    ("https://cdn.test/Ep2.v792_index0.ts", "Ep2"),
    ("https://cdn.test/Ep1.v563_index0.ts", "Ep1"),
])
def test_media_title_from_url(url: str, title: str) -> None:
    from mediagrab.formatting import media_title_from_url
    assert media_title_from_url(url) == title


def test_safe_output_filename_cleans_page_title() -> None:
    from mediagrab.downloader import safe_output_filename
    assert safe_output_filename("The Melody of Love (2026) Episode 1 | kisskh") == (
        "The Melody of Love 2026 Episode 1 kisskh"
    )
