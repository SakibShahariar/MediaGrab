"""Tests for file visibility preference matching."""

from mediagrab.file_visibility import (
    DEFAULT_HIDDEN_FILE_TYPES,
    is_hidden_download,
    load_hidden_file_types,
    validate_hidden_file_types,
)


def test_default_visibility_hides_documents_and_png_only() -> None:
    hidden = set(DEFAULT_HIDDEN_FILE_TYPES)
    assert is_hidden_download("report.pdf", "Web link", hidden)
    assert is_hidden_download("image.PNG", "Web link", hidden)
    assert not is_hidden_download("photo.jpg", "Web link", hidden)
    assert not is_hidden_download("movie.mp4", "MP4 video", hidden)
    assert not is_hidden_download("captions.vtt", "Subtitle file", hidden)


def test_optional_file_groups_hide_only_their_extensions() -> None:
    hidden = {"other_images", "archives", "fonts", "other"}
    for filename in ("photo.jpg", "cover.webp", "backup.7z", "font.woff2", "installer.apk", "data.json"):
        assert is_hidden_download(filename, "Web link", hidden), filename
    assert not is_hidden_download("clip.mkv", "MKV video", hidden)
    assert not is_hidden_download("track.flac", "Audio file", hidden)


def test_hidden_file_type_validation_is_stable_and_rejects_unknown_names() -> None:
    assert validate_hidden_file_types(["fonts", "png", "documents"]) == [
        "documents", "png", "fonts"
    ]
    assert load_hidden_file_types(["documents", "invalid"]) == ["documents", "png"]


def test_extensionless_queue_title_uses_source_url_extension() -> None:
    hidden = {"documents", "png", "archives"}
    assert is_hidden_download(
        "quarterly report", "Web link", hidden,
        source_url="https://files.example/download/report.pdf?token=secret",
    )
    assert is_hidden_download(
        "cover image", "Web link", hidden,
        source_url="https://files.example/assets/cover.png?download=1",
    )
    assert is_hidden_download(
        "backup", "Web link", hidden,
        source_url="https://files.example/archive/backup.7z",
    )
    assert not is_hidden_download(
        "movie", "Web link", hidden,
        source_url="https://files.example/media/movie.mp4?filename=report.pdf",
    )


def test_explicit_output_extension_takes_precedence_over_source_url() -> None:
    assert not is_hidden_download(
        "converted.mp4", "Web link", {"documents"},
        source_url="https://files.example/report.pdf",
    )
