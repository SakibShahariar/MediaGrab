"""Site-independent classification helpers for browser-observed media URLs.

These helpers inspect metadata and manifest text only; they do not bypass DRM or
other access controls and do not fetch resources themselves.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from enum import Enum
from urllib.parse import urljoin, urlparse


class MediaKind(str, Enum):
    DIRECT = "direct"
    HLS = "hls"
    DASH = "dash"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class HLSRendition:
    """An alternate HLS audio or subtitle track."""

    kind: str
    group_id: str | None
    name: str | None
    language: str | None
    url: str | None
    is_default: bool
    autoselect: bool
    forced: bool
    duration_seconds: float | None = None
    estimated_size_bytes: int | None = None
    size_is_exact: bool = False
    segment_count: int | None = None


@dataclass(frozen=True)
class DASHRepresentation:
    """DASH representation metadata; url is set only for an explicit BaseURL."""

    id: str | None
    url: str | None
    bandwidth: int | None
    width: int | None
    height: int | None
    mime_type: str | None
    codecs: str | None
    mpd_type: str = "static"
    availability_start_time: str | None = None
    time_shift_buffer_depth: str | None = None
    minimum_update_period: str | None = None
    suggested_presentation_delay: str | None = None
    stream_index: int | None = None
    language: str | None = None
    duration_seconds: float | None = None
    estimated_size_bytes: int | None = None


@dataclass(frozen=True)
class HLSVariant:
    """One variant declared by an HLS master playlist."""

    url: str
    bandwidth: int | None
    width: int | None
    height: int | None
    codecs: str | None
    audio_group: str | None = None
    subtitle_group: str | None = None
    duration_seconds: float | None = None
    estimated_size_bytes: int | None = None
    duration_is_complete: bool = False
    size_is_exact: bool = False
    segment_count: int | None = None
    size_includes_audio: bool = False
    average_bandwidth: int | None = None


def classify_media(url: str, content_type: str | None = None) -> MediaKind:
    """Classify a candidate using its URL path and optional response MIME type."""
    try:
        parsed = urlparse(url)
        hostname = parsed.hostname
    except ValueError:
        return MediaKind.UNKNOWN
    if parsed.scheme not in {"http", "https"} or not hostname:
        return MediaKind.UNKNOWN

    mime = (content_type or "").split(";", 1)[0].strip().lower()
    path = parsed.path.lower()

    if path.endswith(".m3u8") or mime in {
        "application/vnd.apple.mpegurl",
        "application/x-mpegurl",
        "audio/mpegurl",
        "audio/x-mpegurl",
    }:
        return MediaKind.HLS
    if path.endswith(".mpd") or mime == "application/dash+xml":
        return MediaKind.DASH
    if mime.startswith(("video/", "audio/")) or path.endswith(
        (".mp4", ".m4v", ".mkv", ".webm", ".mov", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".vtt", ".srt", ".ass", ".ssa")
    ):
        return MediaKind.DIRECT
    return MediaKind.UNKNOWN



def _xml_local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _nonnegative_int(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None

def _parse_dash_duration(value: str | None) -> float | None:
    """Parse the ISO-8601 day/time duration form used by MPD attributes."""
    if not value:
        return None
    match = re.fullmatch(
        r"P(?:(?P<days>\d+(?:\.\d+)?)D)?"
        r"(?:T(?:(?P<hours>\d+(?:\.\d+)?)H)?"
        r"(?:(?P<minutes>\d+(?:\.\d+)?)M)?"
        r"(?:(?P<seconds>\d+(?:\.\d+)?)S)?)?",
        value.strip(),
    )
    if not match or not any(match.groupdict().values()):
        return None
    parts = {key: float(number or 0) for key, number in match.groupdict().items()}
    seconds = parts["days"] * 86400 + parts["hours"] * 3600 + parts["minutes"] * 60 + parts["seconds"]
    return seconds if seconds > 0 else None


def parse_dash_representations(
    manifest_url: str, manifest: str
) -> list[DASHRepresentation]:
    """Parse DASH representation metadata without downloading media segments.

    Namespace-qualified MPDs and AdaptationSet-inherited MIME/codecs are
    supported. A representation URL is returned only when that representation
    declares an explicit BaseURL; template-based streams need a segment engine.
    """
    try:
        parsed = urlparse(manifest_url)
        hostname = parsed.hostname
    except ValueError as exc:
        raise ValueError("manifest_url must be a valid HTTP(S) URL") from exc
    if parsed.scheme not in {"http", "https"} or not hostname or parsed.username is not None or parsed.password is not None:
        raise ValueError("manifest_url must be a valid HTTP(S) URL without embedded credentials")
    try:
        root = ET.fromstring(manifest)
    except ET.ParseError as exc:
        raise ValueError("Invalid DASH XML manifest") from exc
    if _xml_local_name(root.tag) != "MPD":
        raise ValueError("Not a DASH MPD manifest")

    def find_base(element: ET.Element, parent: str) -> str:
        for child in element:
            if _xml_local_name(child.tag) == "BaseURL" and child.text and child.text.strip():
                return urljoin(parent, child.text.strip())
        return parent

    # Preserve MPD-level live-window declarations as metadata. This parser
    # does not calculate segment availability or implement a live DASH engine.
    mpd_attrs = root.attrib
    mpd_type = mpd_attrs.get("type", "static").strip().lower()
    if mpd_type not in {"static", "dynamic"}:
        raise ValueError("DASH MPD type must be 'static' or 'dynamic'")
    availability_start_time = mpd_attrs.get("availabilityStartTime")
    time_shift_buffer_depth = mpd_attrs.get("timeShiftBufferDepth")
    minimum_update_period = mpd_attrs.get("minimumUpdatePeriod")
    suggested_presentation_delay = mpd_attrs.get("suggestedPresentationDelay")
    presentation_duration = _parse_dash_duration(mpd_attrs.get("mediaPresentationDuration"))

    mpd_base = find_base(root, manifest_url)
    result: list[DASHRepresentation] = []
    periods = [child for child in root if _xml_local_name(child.tag) == "Period"]
    single_period = len(periods) == 1
    for period in periods:
        if _xml_local_name(period.tag) != "Period":
            continue
        period_base = find_base(period, mpd_base)
        for adaptation in period:
            if _xml_local_name(adaptation.tag) != "AdaptationSet":
                continue
            adaptation_base = find_base(adaptation, period_base)
            for representation in adaptation:
                if _xml_local_name(representation.tag) != "Representation":
                    continue
                own_base = next(
                    (
                        child.text.strip()
                        for child in representation
                        if _xml_local_name(child.tag) == "BaseURL"
                        and child.text
                        and child.text.strip()
                    ),
                    None,
                )
                # A BaseURL inside a segment-addressed representation identifies
                # the resource used by the DASH segment engine, not a standalone
                # media file. Do not expose it as a directly downloadable choice.
                segment_addressing = {"SegmentBase", "SegmentList", "SegmentTemplate"}
                has_segment_addressing = any(
                    _xml_local_name(child.tag) in segment_addressing
                    for parent in (root, period, adaptation, representation)
                    for child in parent
                )
                attrs = representation.attrib
                result.append(
                    DASHRepresentation(
                        id=attrs.get("id"),
                        url=urljoin(adaptation_base, own_base)
                        if own_base and not has_segment_addressing
                        else None,
                        bandwidth=_nonnegative_int(attrs.get("bandwidth")),
                        width=_nonnegative_int(attrs.get("width")),
                        height=_nonnegative_int(attrs.get("height")),
                        mime_type=attrs.get("mimeType") or adaptation.attrib.get("mimeType"),
                        codecs=attrs.get("codecs") or adaptation.attrib.get("codecs"),
                        mpd_type=mpd_type,
                        availability_start_time=availability_start_time,
                        time_shift_buffer_depth=time_shift_buffer_depth,
                        minimum_update_period=minimum_update_period,
                        suggested_presentation_delay=suggested_presentation_delay,
                        stream_index=len(result) if single_period else None,
                        language=(
                            adaptation.attrib.get("lang")
                            or adaptation.attrib.get("{http://www.w3.org/XML/1998/namespace}lang")
                        ),
                        duration_seconds=(presentation_duration if mpd_type == "static" and single_period else None),
                        estimated_size_bytes=(
                            round(bandwidth * presentation_duration / 8)
                            if mpd_type == "static" and single_period and presentation_duration is not None
                            and (bandwidth := _nonnegative_int(attrs.get("bandwidth"))) is not None
                            and bandwidth > 0
                            else None
                        ),
                    )
                )
    return result



def format_language_name(language: str | None) -> str | None:
    """Return a readable language label while preserving the source tag."""
    if not language:
        return None
    tag = language.strip().replace("_", "-")
    if not tag:
        return None
    code = tag.split("-", 1)[0].lower()
    names = {
        "ar": "Arabic", "bn": "Bengali", "de": "German", "en": "English",
        "es": "Spanish", "fa": "Persian", "fr": "French", "hi": "Hindi",
        "id": "Indonesian", "it": "Italian", "ja": "Japanese", "ko": "Korean",
        "ms": "Malay", "pt": "Portuguese", "ru": "Russian", "th": "Thai",
        "tr": "Turkish", "ur": "Urdu", "vi": "Vietnamese", "zh": "Chinese",
    }
    name = names.get(code)
    return f"{name} ({tag})" if name else tag


def _parse_attribute_list(value: str) -> dict[str, str]:
    """Parse HLS comma-separated attributes while preserving quoted commas."""
    attributes: dict[str, str] = {}
    for match in re.finditer(r'([A-Z0-9-]+)=("(?:[^"\\]|\\.)*"|[^,]*)', value):
        raw = match.group(2).strip()
        if raw.startswith('"') and raw.endswith('"'):
            raw = raw[1:-1]
        attributes[match.group(1)] = raw
    return attributes



def parse_hls_renditions(base_url: str, playlist: str) -> list[HLSRendition]:
    """Parse alternate AUDIO and SUBTITLES tracks from an HLS master playlist."""
    try:
        parsed = urlparse(base_url)
        hostname = parsed.hostname
    except ValueError as exc:
        raise ValueError("base_url must be a valid HTTP(S) URL") from exc
    if parsed.scheme not in {"http", "https"} or not hostname or parsed.username is not None or parsed.password is not None:
        raise ValueError("base_url must be a valid HTTP(S) URL without embedded credentials")
    lines = [line.strip() for line in playlist.lstrip("\ufeff").splitlines()]
    if not lines or lines[0] != "#EXTM3U":
        raise ValueError("Not a valid HLS playlist")

    renditions: list[HLSRendition] = []
    for line in lines:
        if not line.startswith("#EXT-X-MEDIA:"):
            continue
        attrs = _parse_attribute_list(line.partition(":")[2])
        kind = attrs.get("TYPE", "").upper()
        if kind not in {"AUDIO", "SUBTITLES"}:
            continue
        raw_url = attrs.get("URI")
        renditions.append(
            HLSRendition(
                kind=kind.lower(),
                group_id=attrs.get("GROUP-ID"),
                name=attrs.get("NAME"),
                language=attrs.get("LANGUAGE") or attrs.get("ASSOC-LANGUAGE"),
                url=urljoin(base_url, raw_url) if raw_url else None,
                is_default=attrs.get("DEFAULT", "NO").upper() == "YES",
                autoselect=attrs.get("AUTOSELECT", "NO").upper() == "YES",
                forced=attrs.get("FORCED", "NO").upper() == "YES",
            )
        )
    return renditions


def parse_hls_master_playlist(base_url: str, playlist: str) -> list[HLSVariant]:
    """Return variants declared by EXT-X-STREAM-INF tags in a master playlist.

    Relative variant URLs are resolved against the playlist URL. Media playlists
    without stream declarations return an empty list.
    """
    try:
        parsed = urlparse(base_url)
        hostname = parsed.hostname
    except ValueError as exc:
        raise ValueError("base_url must be a valid HTTP(S) URL") from exc
    if parsed.scheme not in {"http", "https"} or not hostname or parsed.username is not None or parsed.password is not None:
        raise ValueError("base_url must be a valid HTTP(S) URL without embedded credentials")

    lines = [line.strip() for line in playlist.lstrip("\ufeff").splitlines()]
    if not lines or lines[0] != "#EXTM3U":
        raise ValueError("Not a valid HLS playlist")

    variants: list[HLSVariant] = []
    pending: dict[str, str] | None = None
    for line in lines[1:]:
        if line.startswith("#EXT-X-STREAM-INF:"):
            pending = _parse_attribute_list(line.partition(":")[2])
            continue
        if not line or line.startswith("#") or pending is None:
            continue

        resolution = re.fullmatch(r"(\d+)x(\d+)", pending.get("RESOLUTION", ""))
        def parse_bandwidth(name: str) -> int | None:
            raw = pending.get(name)
            try:
                value = int(raw) if raw is not None else None
            except ValueError:
                return None
            return value if value is not None and value > 0 else None

        peak_bandwidth = parse_bandwidth("BANDWIDTH")
        average_bandwidth = parse_bandwidth("AVERAGE-BANDWIDTH")
        variants.append(
            HLSVariant(
                url=urljoin(base_url, line),
                bandwidth=peak_bandwidth or average_bandwidth,
                average_bandwidth=average_bandwidth,
                width=int(resolution.group(1)) if resolution else None,
                height=int(resolution.group(2)) if resolution else None,
                codecs=pending.get("CODECS"),
                audio_group=pending.get("AUDIO"),
                subtitle_group=pending.get("SUBTITLES"),
            )
        )
        pending = None

    return variants
