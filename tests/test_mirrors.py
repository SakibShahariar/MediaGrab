"""Tests for mirror URL parsing."""
from mediagrab.url_utils import parse_mirrors


def test_parse_mirrors_splits_and_validates() -> None:
    result = parse_mirrors(
        " https://a.test/file.zip\nhttps://b.test/file.zip, file:///etc/passwd\nhttps://a.test/file.zip"
    )
    assert result == ["https://a.test/file.zip", "https://b.test/file.zip"]


def test_parse_mirrors_ignores_invalid_input() -> None:
    assert parse_mirrors(None) == []
    assert parse_mirrors("not a url") == []
