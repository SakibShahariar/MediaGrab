"""User-configurable file visibility rules for the download queue."""

from __future__ import annotations

from pathlib import Path

HIDDEN_FILE_TYPE_KEYS = (
    "documents",
    "images",
    "archives",
    "fonts",
    "other",
)
DEFAULT_HIDDEN_FILE_TYPES = ("documents",)

_DOCUMENT_EXTENSIONS = {
    "pdf", "epub", "mobi", "azw", "azw3", "doc", "docx", "xls", "xlsx",
    "ppt", "pptx", "odt", "ods", "odp", "rtf", "txt", "csv",
}
_OTHER_IMAGE_EXTENSIONS = {
    "jpg", "jpeg", "gif", "webp", "avif", "bmp", "svg", "ico", "tif", "tiff",
}
_ARCHIVE_EXTENSIONS = {"zip", "7z", "rar", "tar", "gz", "bz2", "xz", "zst", "tgz"}
_FONT_EXTENSIONS = {"woff", "woff2", "ttf", "otf", "eot"}
_OTHER_EXTENSIONS = {
    "bin", "json", "xml", "html", "htm", "css", "js", "torrent", "iso",
    "exe", "msi", "dmg", "apk", "deb", "rpm", "log", "db", "sqlite",
}


def validate_hidden_file_types(value: object) -> list[str]:
    """Return a stable list of supported hidden-file groups."""
    if not isinstance(value, (list, tuple, set)) or any(not isinstance(item, str) for item in value):
        raise ValueError("hidden_file_types must be a list of supported names")
    selected = set(value)
    # Migrate legacy split image preferences to one unified image category.
    if "other_images" in selected:
        selected.discard("other_images")
        selected.add("images")
    # Legacy PNG was part of the old default; do not migrate it to hide all images.
    selected.discard("png")
    unknown = selected.difference(HIDDEN_FILE_TYPE_KEYS)
    if unknown:
        raise ValueError("unknown hidden file types: " + ", ".join(sorted(unknown)))
    return [key for key in HIDDEN_FILE_TYPE_KEYS if key in selected]


def load_hidden_file_types(value: object) -> list[str]:
    """Load a saved preference safely, falling back to document-only hiding."""
    try:
        return validate_hidden_file_types(value)
    except ValueError:
        return list(DEFAULT_HIDDEN_FILE_TYPES)


def is_hidden_download(
    filename: str,
    file_type: str,
    hidden_types: set[str] | frozenset[str] | list[str] | tuple[str, ...],
    *,
    source_url: str | None = None,
) -> bool:
    """Check output filename, falling back to the source URL extension.

    Queue titles may be generated from a URL stem, losing the extension
    before a transfer supplies its final filename.
    """
    if not hidden_types:
        return False
    suffix = Path(filename).suffix.lower().lstrip(".")
    if not suffix and source_url:
        from urllib.parse import unquote, urlparse

        source_path = unquote(urlparse(source_url).path)
        suffix = Path(source_path).suffix.lower().lstrip(".")
    if "documents" in hidden_types and suffix in _DOCUMENT_EXTENSIONS:
        return True
    if "images" in hidden_types and suffix in (_OTHER_IMAGE_EXTENSIONS | {"png"}):
        return True
    if "archives" in hidden_types and suffix in _ARCHIVE_EXTENSIONS:
        return True
    if "fonts" in hidden_types and suffix in _FONT_EXTENSIONS:
        return True
    if "other" in hidden_types and suffix in _OTHER_EXTENSIONS:
        return True
    return False
