"""Fetch and inspect HLS/DASH manifests for available media choices.

This module reads bounded manifest responses only. It does not fetch media segments,
collect browser cookies, or bypass access controls.
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, replace as dataclass_replace
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from urllib.parse import urlparse

from mediagrab.capture import (
    DASHRepresentation,
    HLSRendition,
    HLSVariant,
    MediaKind,
    classify_media,
    parse_dash_representations,
    parse_hls_master_playlist,
    parse_hls_renditions,
)

MAX_MANIFEST_BYTES = 4 * 1024 * 1024
DEFAULT_TIMEOUT = 12.0


@dataclass(frozen=True)
class ManifestInspection:
    url: str
    kind: MediaKind
    content_type: str
    variants: tuple[HLSVariant, ...] = ()
    renditions: tuple[HLSRendition, ...] = ()
    representations: tuple[DASHRepresentation, ...] = ()


def inspect_manifest(url: str, *, timeout: float = DEFAULT_TIMEOUT) -> ManifestInspection:
    """Fetch a bounded HTTP(S) manifest and parse available choices."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Only valid HTTP(S) manifest URLs are supported")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URLs with embedded credentials are not accepted")
    if timeout <= 0:
        raise ValueError("timeout must be positive")

    request = Request(url, headers={"User-Agent": "MediaGrab/0.1", "Accept": "*/*"})
    try:
        with urlopen(request, timeout=timeout) as response:
            final_url = response.geturl()
            final = urlparse(final_url)
            if (
                final.scheme not in {"http", "https"}
                or not final.hostname
                or final.username is not None
                or final.password is not None
            ):
                raise ValueError("Manifest redirected to an unsupported URL")
            content_type = response.headers.get("Content-Type", "")
            body = response.read(MAX_MANIFEST_BYTES + 1)
    except HTTPError as exc:
        raise ValueError(f"Manifest request failed with HTTP {exc.code}") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise ValueError(f"Could not fetch manifest ({type(exc).__name__})") from exc

    if len(body) > MAX_MANIFEST_BYTES:
        raise ValueError(f"Manifest exceeds the {MAX_MANIFEST_BYTES}-byte size limit")
    try:
        text = body.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("Manifest is not valid UTF-8 text") from exc

    kind = classify_media(final_url, content_type)
    if kind is MediaKind.HLS:
        variants = parse_hls_master_playlist(final_url, text)
        # Inspect a bounded number of variant playlists with a short per-request
        # timeout. This runs in the UI's existing background inspection worker.
        enriched = []
        for variant in variants[:8]:
            duration, complete = _inspect_hls_media_playlist(
                variant.url, timeout=min(timeout, 3.0)
            )
            estimate = (
                round(variant.bandwidth * duration / 8)
                if variant.bandwidth and duration is not None and complete
                else None
            )
            enriched.append(dataclass_replace(
                variant,
                duration_seconds=duration,
                estimated_size_bytes=estimate,
                duration_is_complete=complete,
            ))
        variants[:8] = enriched
        renditions = tuple(parse_hls_renditions(final_url, text))
        return ManifestInspection(final_url, kind, content_type, tuple(variants), renditions)
    if kind is MediaKind.DASH:
        reps = tuple(parse_dash_representations(final_url, text))
        return ManifestInspection(final_url, kind, content_type, representations=reps)
    raise ValueError("URL did not return a recognizable HLS or DASH manifest")




def _inspect_hls_media_playlist(url: str, *, timeout: float) -> tuple[float | None, bool]:
    """Return declared VOD duration; live playlists expose only a moving window."""
    parsed = urlparse(url)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username is not None or parsed.password is not None):
        return None, False
    request = Request(url, headers={"User-Agent": "MediaGrab/0.1", "Accept": "*/*"})
    try:
        with urlopen(request, timeout=timeout) as response:
            final = urlparse(response.geturl())
            if (final.scheme not in {"http", "https"} or not final.hostname
                    or final.username is not None or final.password is not None):
                return None, False
            body = response.read(MAX_MANIFEST_BYTES + 1)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        return None, False
    if len(body) > MAX_MANIFEST_BYTES:
        return None, False
    try:
        playlist = body.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None, False
    lines = [line.strip() for line in playlist.splitlines()]
    if not lines or lines[0] != "#EXTM3U":
        return None, False
    durations: list[float] = []
    for line in lines:
        if line.startswith("#EXTINF:"):
            raw = line.partition(":")[2].partition(",")[0]
            try:
                value = float(raw)
            except ValueError:
                continue
            if value >= 0:
                durations.append(value)
    complete = "#EXT-X-ENDLIST" in lines
    # A live playlist only lists its moving window, so the sum is not the
    # total duration; report a duration only once the stream is complete.
    if not durations or not complete:
        return None, complete
    return sum(durations), True


def format_duration(seconds: float | None) -> str | None:
    """Format a known duration as H:MM:SS or M:SS."""
    if seconds is None or seconds < 0:
        return None
    total = round(seconds)
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def format_size(size_bytes: int | None) -> str | None:
    """Format a byte count using binary units."""
    if size_bytes is None or size_bytes < 0:
        return None
    value = float(size_bytes)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return None


def _safe_url_label(url: str) -> str:
    parsed = urlparse(url)
    return parsed.netloc + parsed.path


def _format_bandwidth(value: int | None) -> str:
    return f"{value / 1000:.0f} kb/s" if value else "unknown bitrate"


def format_inspection(result: ManifestInspection) -> str:
    """Format choices without exposing URL query strings or fragments."""
    lines = [f"Manifest: {_safe_url_label(result.url)}", f"Type: {result.kind.value.upper()}"]
    if result.kind is MediaKind.HLS:
        if result.variants:
            lines.append("Video variants:")
            for index, item in enumerate(sorted(result.variants, key=lambda v: (v.height or 0, v.bandwidth or 0)), 1):
                resolution = f"{item.width}x{item.height}" if item.width and item.height else "resolution unknown"
                lines.append(f"  {index}. {resolution}, {_format_bandwidth(item.bandwidth)}")
        else:
            lines.append("Video variants: none (this may be a media playlist rather than a master playlist)")
        if result.renditions:
            lines.append("Alternate tracks:")
            for item in result.renditions:
                label = item.name or item.language or "unnamed track"
                language = f", language {item.language}" if item.language else ""
                flags = ", default" if item.is_default else ""
                flags += ", forced" if item.forced else ""
                lines.append(f"  - {item.kind}: {label}{language}{flags}")
        else:
            lines.append("Alternate tracks: none declared")
    else:
        if not result.representations:
            lines.append("DASH representations: none found")
        else:
            lines.append("DASH representations:")
            for index, item in enumerate(sorted(result.representations, key=lambda r: (r.height or 0, r.bandwidth or 0)), 1):
                resolution = f"{item.width}x{item.height}" if item.width and item.height else "resolution unknown"
                media_type = item.mime_type or "type unknown"
                lines.append(f"  {index}. {resolution}, {_format_bandwidth(item.bandwidth)}, {media_type}")
    lines.append("Note: this reports declared manifest metadata; it does not guarantee every choice is playable.")
    return "\n".join(lines)



def format_dash_representation_label(item: DASHRepresentation) -> str:
    """Describe declared DASH quality without inventing missing metadata."""
    resolution = (
        f"{item.width}×{item.height}"
        if item.width is not None and item.height is not None
        else "Unknown resolution"
    )
    bitrate = f" · {item.bandwidth / 1000:.0f} kb/s" if item.bandwidth else ""
    codecs = f" · {item.codecs}" if item.codecs else ""
    media_type = f" · {item.mime_type}" if item.mime_type else ""
    return resolution + bitrate + codecs + media_type

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect HLS/DASH quality and alternate-track metadata.")
    parser.add_argument("url", help="HTTP(S) HLS .m3u8 or DASH .mpd manifest URL")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="network timeout in seconds (default: 12)")
    args = parser.parse_args(argv)
    try:
        result = inspect_manifest(args.url, timeout=args.timeout)
    except ValueError as exc:
        print(f"MediaGrab inspector: {exc}", file=sys.stderr)
        return 2
    print(format_inspection(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
