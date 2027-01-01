"""Safe HTTP request context shared by media inspection and download engines."""

from __future__ import annotations

from urllib.parse import urlparse, urlunparse


def safe_source_referer(source_page_url: str | None, target_url: str) -> str | None:
    """Return a sanitized page Referer, excluding credentials and private URL parts.

    Query strings and fragments are intentionally removed. Self-referrers and
    HTTPS-to-HTTP downgrades are suppressed; cookies and other browser headers
    are never part of this request context.
    """
    if not source_page_url:
        return None
    try:
        source = urlparse(source_page_url)
        target = urlparse(target_url)
        if (
            source.scheme not in {"http", "https"} or not source.hostname
            or source.username is not None or source.password is not None
            or target.scheme not in {"http", "https"} or not target.hostname
            or target.username is not None or target.password is not None
            or (source.scheme == "https" and target.scheme == "http")
            or (source.scheme == target.scheme and source.netloc == target.netloc and source.path == target.path)
        ):
            return None
        return urlunparse((source.scheme, source.netloc, source.path or "/", "", "", ""))
    except (TypeError, ValueError):
        return None
