"""Fetch and inspect HLS/DASH manifests for available media choices.

This module reads bounded manifest responses only. It does not fetch media segments,
collect browser cookies, or bypass access controls.
"""
from __future__ import annotations

import argparse
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace as dataclass_replace
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from urllib.parse import urljoin, urlparse

from mediagrab.capture import (
    DASHRepresentation,
    HLSRendition,
    HLSVariant,
    MediaKind,
    classify_media,
    parse_dash_representations,
    parse_hls_master_playlist,
    parse_hls_renditions,
    format_language_name,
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
    has_video_stream: bool | None = None
    has_audio_stream: bool = False
    has_subtitle_stream: bool = False
    segment_count: int | None = None
    duration_seconds: float | None = None
    estimated_size_bytes: int | None = None
    size_is_exact: bool = False


def _safe_source_referer(source_page_url: str | None, target_url: str) -> str | None:
    """Sanitize a source-page Referer and suppress unsafe/self referrers."""
    if not source_page_url:
        return None
    try:
        from urllib.parse import urlunsplit
        source = urlparse(source_page_url)
        target = urlparse(target_url)
        if (
            source.scheme not in {"http", "https"} or not source.hostname
            or source.username is not None or source.password is not None
            or target.scheme not in {"http", "https"} or not target.hostname
            or target.username is not None or target.password is not None
        ):
            return None
        if source.scheme == "https" and target.scheme == "http":
            return None
        if source.scheme == target.scheme and source.netloc == target.netloc and source.path == target.path:
            return None
        return urlunsplit((source.scheme, source.netloc, source.path or "/", "", ""))
    except (TypeError, ValueError):
        return None


def inspect_manifest(url: str, *, timeout: float = DEFAULT_TIMEOUT, source_page_url: str | None = None) -> ManifestInspection:
    """Fetch a bounded HTTP(S) manifest and parse available choices."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Only valid HTTP(S) manifest URLs are supported")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URLs with embedded credentials are not accepted")
    if timeout <= 0:
        raise ValueError("timeout must be positive")

    headers = {"User-Agent": "MediaGrab/0.1", "Accept": "*/*"}
    referer = _safe_source_referer(source_page_url, url)
    if referer:
        headers["Referer"] = referer
    request = Request(url, headers=headers)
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
        declared_variants = parse_hls_master_playlist(final_url, text)
        variants = _expand_hls_variants(
            final_url, declared_variants,
            timeout=min(timeout, 2.0), source_page_url=source_page_url,
        )
        renditions = tuple(_expand_hls_renditions(
            final_url, text, timeout=min(timeout, 2.0), source_page_url=source_page_url,
        ))
        has_video = bool(variants) or _hls_media_playlist_has_video(text)
        has_audio = not variants and _hls_media_playlist_has_audio(text)
        has_subtitles = any(item.kind == "subtitles" for item in renditions) or _hls_media_playlist_has_subtitles(text)
        segment_count = None
        duration = None
        estimated_size = None
        size_is_exact = False
        if not declared_variants and not has_subtitles and "#EXTINF:" in text:
            summary = _summarize_hls_media_playlist(
                final_url, text, timeout=min(timeout, 2.0), source_page_url=source_page_url,
            )
            segment_count, duration, estimated_size, size_is_exact = summary
        return ManifestInspection(
            final_url, kind, content_type, tuple(variants), renditions,
            has_video_stream=has_video,
            has_audio_stream=has_audio,
            has_subtitle_stream=has_subtitles,
            segment_count=segment_count,
            duration_seconds=duration,
            estimated_size_bytes=estimated_size,
            size_is_exact=size_is_exact,
        )
    if kind is MediaKind.DASH:
        reps = tuple(parse_dash_representations(final_url, text))
        has_video = any(
            item.mime_type and item.mime_type.lower().startswith("video/")
            for item in reps
        )
        return ManifestInspection(
            final_url, kind, content_type, representations=reps,
            has_video_stream=has_video,
            has_subtitle_stream=any(_dash_representation_kind(item) == "subtitles" for item in reps),
        )
    raise ValueError("URL did not return a recognizable HLS or DASH manifest")




def _fetch_hls_playlist(url: str, *, timeout: float, source_page_url: str | None = None) -> tuple[str, str] | None:
    """Fetch one bounded HLS playlist, validating both its URL and redirect."""
    parsed = urlparse(url)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username is not None or parsed.password is not None):
        return None
    headers = {"User-Agent": "MediaGrab/0.1", "Accept": "*/*"}
    referer = _safe_source_referer(source_page_url, url)
    if referer:
        headers["Referer"] = referer
    request = Request(url, headers=headers)
    try:
        with urlopen(request, timeout=timeout) as response:
            final = urlparse(response.geturl())
            if (final.scheme not in {"http", "https"} or not final.hostname
                    or final.username is not None or final.password is not None):
                return None
            body = response.read(MAX_MANIFEST_BYTES + 1)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        return None
    if len(body) > MAX_MANIFEST_BYTES:
        return None
    try:
        playlist = body.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    lines = [line.strip() for line in playlist.splitlines()]
    if not lines or lines[0] != "#EXTM3U":
        return None
    return response.geturl(), playlist


def _hls_duration(playlist: str) -> tuple[float | None, bool]:
    lines = [line.strip() for line in playlist.splitlines()]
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
    if not durations or not complete:
        return None, complete
    return sum(durations), True


def _hls_media_playlist_has_video(playlist: str) -> bool:
    """Recognize explicit video segment types without treating subtitle playlists as video."""
    lines = [line.strip() for line in playlist.splitlines()]
    if not lines or lines[0] != "#EXTM3U":
        return False
    media_extensions = (".ts", ".m4v", ".cmfv", ".mpg", ".mpeg")
    for line in lines:
        if not line or line.startswith("#"):
            if line.startswith("#EXT-X-MAP:") and any(
                extension in line.lower() for extension in media_extensions
            ):
                return True
            continue
        path = urlparse(line).path.lower()
        if path.endswith(media_extensions):
            return True
    return False



def _hls_media_playlist_has_audio(playlist: str) -> bool:
    """Recognize standalone audio playlists from unambiguous audio segment suffixes."""
    lines = [line.strip() for line in playlist.splitlines()]
    if not lines or lines[0] != "#EXTM3U":
        return False
    audio_extensions = (".aac", ".m4a", ".mp3", ".ac3", ".ec3", ".cmfa", ".opus", ".ogg", ".flac", ".weba")
    for line in lines:
        if line.startswith("#EXT-X-MAP:"):
            match = re.search(r'URI="([^"]+)"', line)
            if match and urlparse(match.group(1)).path.lower().endswith(audio_extensions):
                return True
        elif line and not line.startswith("#"):
            if urlparse(line).path.lower().endswith(audio_extensions):
                return True
    return False


def _hls_media_playlist_has_subtitles(playlist: str) -> bool:
    """Identify a standalone HLS subtitle playlist from its segment suffixes."""
    lines = [line.strip() for line in playlist.splitlines()]
    subtitle_extensions = (".vtt", ".webvtt", ".ttml", ".dfxp", ".srt")
    return any(
        not line.startswith("#")
        and urlparse(line).path.lower().endswith(subtitle_extensions)
        for line in lines if line
    )


def _hls_segment_size(
    url: str, *, timeout: float, source_page_url: str | None = None,
) -> int | None:
    """Return a segment object's total only when the server validates a byte range.

    Some CDNs return stale or rendition-independent HEAD Content-Length values,
    and others ignore Range while returning the full object with status 200.
    Neither response is a reliable segment-size measurement. If the origin does
    not return 206 plus a matching Content-Range denominator, leave the sample
    unknown so the caller can use per-variant bandwidth metadata or no estimate.
    """
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        return None
    headers = {
        "User-Agent": "MediaGrab/0.1",
        "Accept-Encoding": "identity",
        "Range": "bytes=0-0",
    }
    referer = _safe_source_referer(source_page_url, url)
    if referer:
        headers["Referer"] = referer
    request = Request(url, headers=headers, method="GET")
    try:
        with urlopen(request, timeout=timeout) as response:
            final = urlparse(response.geturl())
            if (
                final.scheme not in {"http", "https"} or not final.hostname
                or final.username or final.password
                or getattr(response, "status", 200) != 206
            ):
                return None
            value = response.headers.get("Content-Range", "")
            match = re.fullmatch(r"bytes\s+0-0/(\d+)", value, re.IGNORECASE)
            if not match:
                return None
            total = int(match.group(1))
            return total if total > 0 else None
    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        return None


def _hls_exact_size(playlist_url: str, playlist: str, *, timeout: float, source_page_url: str | None = None) -> int | None:
    """Sum segment and initialization-object lengths only when every object is known.

    This intentionally declines huge playlists and byte-range playlists rather
    than reporting a partial or misleading total.
    """
    lines = [line.strip() for line in playlist.splitlines()]
    if "#EXT-X-BYTERANGE" in playlist or "BYTERANGE=" in playlist:
        # A map-level BYTERANGE selects only part of its backing object too.
        return None
    urls: list[str] = []
    for line in lines:
        if line.startswith("#EXT-X-MAP:"):
            match = re.search(r'URI="([^"]+)"', line)
            if match:
                urls.append(urljoin(playlist_url, match.group(1)))
        elif line and not line.startswith("#"):
            urls.append(urljoin(playlist_url, line))
    if not urls or len(urls) > 128:
        return None
    with ThreadPoolExecutor(max_workers=min(8, len(urls))) as pool:
        sizes = list(pool.map(
            lambda item: _hls_segment_size(
                item, timeout=min(timeout, 1.5),
                source_page_url=source_page_url,
            ),
            urls,
        ))
    if any(size is None for size in sizes):
        return None
    return sum(size for size in sizes if size is not None)


def _expand_hls_variants(
    base_url: str,
    variants: list[HLSVariant],
    *,
    timeout: float,
    max_depth: int = 4,
    max_variants: int = 64,
    source_page_url: str | None = None,
) -> list[HLSVariant]:
    """Expand nested HLS masters and enrich leaf variants with VOD metadata.

    Work is bounded by depth, total playlist count, response size, and a small
    worker pool so a large or slow manifest cannot stall the GTK thread.
    """
    pending: list[tuple[HLSVariant, int]] = [
        (item, 0) for item in variants[:max_variants]
    ]
    output: list[HLSVariant] = []
    # A single video playlist can legitimately be referenced more than once
    # with different AUDIO/SUBTITLES groups. URL-only de-duplication silently
    # drops those playable combinations.
    def identity(item: HLSVariant) -> tuple[object, ...]:
        return (
            item.url, item.audio_group, item.subtitle_group,
            item.bandwidth, item.average_bandwidth, item.width, item.height, item.codecs,
        )

    seen: set[tuple[object, ...]] = set()
    inspected = 0
    while pending and inspected < max_variants:
        batch = []
        while pending and len(batch) < 6 and inspected + len(batch) < max_variants:
            variant, depth = pending.pop(0)
            key = identity(variant)
            if variant.url == base_url or key in seen:
                continue
            seen.add(key)
            batch.append((variant, depth))
        if not batch:
            break

        # Multiple language variants may share one video playlist URL. Fetch
        # each URL once, then enrich every distinct master-playlist entry.
        unique_urls = list(dict.fromkeys(variant.url for variant, _depth in batch))
        with ThreadPoolExecutor(max_workers=min(6, len(unique_urls))) as pool:
            fetched_by_url = dict(pool.map(
                lambda item_url: (
                    item_url,
                    _fetch_hls_playlist(
                        item_url, timeout=timeout, source_page_url=source_page_url,
                    ),
                ),
                unique_urls,
            ))
        fetched_items = [
            (variant, depth, fetched_by_url[variant.url])
            for variant, depth in batch
        ]
        inspected += len(batch)
        for variant, depth, fetched in fetched_items:
            if fetched is None:
                output.append(variant)
                continue
            final_url, playlist = fetched
            nested = parse_hls_master_playlist(final_url, playlist)
            if nested:
                children = [
                    dataclass_replace(
                        child,
                        audio_group=child.audio_group or variant.audio_group,
                        subtitle_group=child.subtitle_group or variant.subtitle_group,
                    )
                    for child in nested
                ]
                if depth < max_depth:
                    pending.extend((child, depth + 1) for child in children)
                else:
                    # Keep the deepest declared qualities visible rather than
                    # collapsing the entire nested master back to its parent.
                    output.extend(children)
                continue
            duration, complete = _hls_duration(playlist)
            exact_size = (
                _hls_exact_size(final_url, playlist, timeout=timeout, source_page_url=source_page_url)
                if complete else None
            )
            sampled_size = None
            sampled_exact = False
            segment_count = sum(
                1 for line in playlist.splitlines()
                if line.strip().startswith("#EXTINF:")
            )
            if complete and exact_size is None:
                # A variant must be estimated from its own media segments,
                # not only from the master playlist's peak BANDWIDTH value.
                # This mirrors Clint's bounded segment sampling and keeps 4K
                # and 1080p estimates distinct when their actual rates differ.
                (
                    sampled_count, sampled_duration, sampled_size, sampled_exact,
                ) = _summarize_hls_media_playlist(
                    final_url, playlist, timeout=timeout,
                    source_page_url=source_page_url,
                )
                segment_count = sampled_count or segment_count
                duration = sampled_duration or duration
            estimate = exact_size if exact_size is not None else sampled_size
            bandwidth_fallback = False
            estimate_bandwidth = variant.average_bandwidth or variant.bandwidth
            if estimate is None and estimate_bandwidth and duration is not None and complete:
                estimate = round(estimate_bandwidth * duration / 8)
                bandwidth_fallback = True
            output.append(dataclass_replace(
                variant,
                duration_seconds=duration,
                estimated_size_bytes=estimate,
                duration_is_complete=complete,
                size_is_exact=exact_size is not None or sampled_exact,
                segment_count=segment_count,
                # RFC 8216 defines variant bandwidth as the aggregate of playable
                # renditions, so an AUDIO group is already represented here.
                size_includes_audio=bandwidth_fallback and bool(variant.audio_group),
            ))
    return output



def hls_audio_choices(
    variant: HLSVariant,
    renditions: tuple[HLSRendition, ...] | list[HLSRendition],
) -> tuple[HLSRendition | None, ...]:
    """Return every external audio rendition compatible with this variant."""
    matches = tuple(
        item for item in renditions
        if item.kind == "audio" and item.url
        and variant.audio_group and item.group_id == variant.audio_group
    )
    return matches or (None,)


def combine_hls_size_estimate(
    variant: HLSVariant,
    audio: HLSRendition | None,
) -> tuple[int | None, bool]:
    """Combine video and external-audio sizes without double-counting aggregate bandwidth."""
    combined_size = variant.estimated_size_bytes
    combined_exact = variant.size_is_exact
    if audio is not None and not variant.size_includes_audio:
        if audio.estimated_size_bytes is None:
            return None, False
        if combined_size is not None:
            combined_size += audio.estimated_size_bytes
            combined_exact = combined_exact and audio.size_is_exact
        else:
            combined_size = None
    return combined_size, combined_exact


def _dash_representation_kind(item: DASHRepresentation) -> str | None:
    mime = (item.mime_type or "").lower()
    codecs = (item.codecs or "").lower()
    if mime.startswith("audio/"):
        return "audio"
    if mime.startswith("text/") or "ttml" in mime or "vtt" in mime or "stpp" in codecs or "wvtt" in codecs:
        return "subtitles"
    return "video" if mime.startswith("video/") else None


def _expand_hls_renditions(
    base_url: str, playlist: str, *, timeout: float, max_depth: int = 4,
    max_playlists: int = 64,
    source_page_url: str | None = None,
) -> list[HLSRendition]:
    """Collect language-tagged tracks declared by the root and nested HLS masters."""
    output: list[HLSRendition] = []
    seen_playlists = {base_url}
    seen_tracks: set[tuple[str, str | None, str | None, str | None]] = set()
    pending: list[tuple[str, str, int]] = [(base_url, playlist, 0)]
    inspected = 0
    while pending and inspected < max_playlists:
        current_url, current_text, depth = pending.pop(0)
        for item in parse_hls_renditions(current_url, current_text):
            key = (item.kind, item.group_id, item.language, item.url or item.name)
            if key not in seen_tracks:
                seen_tracks.add(key)
                if item.kind == "audio" and item.url:
                    fetched_audio = _fetch_hls_playlist(
                        item.url, timeout=timeout, source_page_url=source_page_url,
                    )
                    if fetched_audio is not None:
                        audio_url, audio_playlist = fetched_audio
                        count, duration, estimate, exact = _summarize_hls_media_playlist(
                            audio_url, audio_playlist, timeout=timeout,
                            source_page_url=source_page_url,
                        )
                        item = dataclass_replace(
                            item, duration_seconds=duration,
                            estimated_size_bytes=estimate, size_is_exact=exact,
                            segment_count=count,
                        )
                output.append(item)
        if depth >= max_depth:
            continue
        children = [
            child for child in parse_hls_master_playlist(current_url, current_text)
            if child.url not in seen_playlists
        ][:max_playlists - inspected]
        for child in children:
            seen_playlists.add(child.url)
        if not children:
            continue

        def fetch_track_playlist(child: HLSVariant):
            fetched = _fetch_hls_playlist(child.url, timeout=timeout, source_page_url=source_page_url)
            return (fetched[0], fetched[1], depth + 1) if fetched else None

        with ThreadPoolExecutor(max_workers=min(6, len(children))) as pool:
            fetched_items = list(pool.map(fetch_track_playlist, children))
        inspected += len(children)
        pending.extend(item for item in fetched_items if item is not None)
    return output


def _summarize_hls_media_playlist(
    playlist_url: str, playlist: str, *, timeout: float, source_page_url: str | None = None,
) -> tuple[int | None, float | None, int | None, bool]:
    """Summarize a standalone HLS media playlist like Clint's segment estimator.

    Live playlists expose a moving window, not a complete duration or total size.
    VOD playlists use byte-range lengths when complete, otherwise sample up to
    twelve evenly distributed segment objects and scale their duration-weighted rate.
    """
    lines = [line.strip() for line in playlist.splitlines()]
    segment_urls: list[str] = []
    byte_range_lengths: list[int | None] = []
    init_url: str | None = None
    init_range_length: int | None = None
    init_range_declared = False
    pending_range_length: int | None = None
    previous_range_end = 0

    def parse_range(value: str, previous_end: int) -> tuple[int | None, int]:
        length_text, separator, offset_text = value.partition("@")
        try:
            length = int(length_text)
            offset = int(offset_text) if separator else previous_end
        except ValueError:
            return None, previous_end
        if length <= 0 or offset < 0:
            return None, previous_end
        return length, offset + length

    for line in lines:
        if line.startswith("#EXT-X-MAP:"):
            attrs = {
                match.group(1): match.group(2).strip('"')
                for match in re.finditer(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)', line.partition(":")[2])
            }
            raw_uri = attrs.get("URI")
            if raw_uri:
                init_url = urljoin(playlist_url, raw_uri)
            if attrs.get("BYTERANGE"):
                init_range_declared = True
                init_range_length, previous_range_end = parse_range(attrs["BYTERANGE"], 0)
        elif line.startswith("#EXT-X-BYTERANGE:"):
            pending_range_length, previous_range_end = parse_range(
                line.partition(":")[2].strip(), previous_range_end,
            )
        elif line and not line.startswith("#"):
            segment_urls.append(urljoin(playlist_url, line))
            byte_range_lengths.append(pending_range_length)
            pending_range_length = None

    segment_count = len(segment_urls) + (1 if init_url else 0)
    duration, complete = _hls_duration(playlist)
    if not complete or not segment_urls:
        return segment_count or None, None, None, False

    segment_ranges_present = (
        any(length is not None for length in byte_range_lengths)
        or "#EXT-X-BYTERANGE:" in playlist
    )
    all_ranges_known = (
        bool(byte_range_lengths)
        and all(length is not None for length in byte_range_lengths)
        and (not init_url or init_range_length is not None)
    )
    range_total = (
        sum(length for length in byte_range_lengths if length is not None)
        + (init_range_length or 0)
        if all_ranges_known else None
    )
    unique_urls = list(dict.fromkeys(segment_urls))
    if init_url and init_url not in unique_urls:
        unique_urls.append(init_url)

    if range_total is not None:
        # EXT-X-BYTERANGE describes the bytes selected by this playlist, not
        # necessarily the entire backing object. Content-Length on the shared
        # resource may include unrelated media, other renditions, or metadata;
        # never replace the declared selected-range total with that value.
        return segment_count, duration, range_total, True
    if segment_ranges_present or (init_range_declared and init_range_length is None):
        # A partially understood segment range cannot safely fall back to
        # probing the backing object: that would count unrelated media bytes.
        return segment_count, duration, None, False

    # Sample up to twelve segment objects spread evenly over the complete
    # playlist. Three samples are too sensitive to opening credits, scene cuts,
    # intros, and other local bitrate spikes in variable-bitrate video.
    sample_count = min(12, len(segment_urls))
    if sample_count == 0:
        return segment_count, duration, None, False
    if sample_count == 1:
        sample_indices = [0]
    else:
        sample_indices = sorted({
            round(index * (len(segment_urls) - 1) / (sample_count - 1))
            for index in range(sample_count)
        })

    segment_durations: list[float] = []
    for line in lines:
        if line.startswith("#EXTINF:"):
            raw = line.partition(":")[2].partition(",")[0]
            try:
                value = float(raw)
            except ValueError:
                value = 0.0
            segment_durations.append(value if value > 0 else 0.0)
    if len(segment_durations) != len(segment_urls):
        return segment_count, duration, None, False

    sample_urls = [segment_urls[index] for index in sample_indices]
    with ThreadPoolExecutor(max_workers=min(8, len(sample_urls))) as pool:
        samples = list(pool.map(
            lambda item: _hls_segment_size(
                item, timeout=min(timeout, 1.5),
                source_page_url=source_page_url,
            ),
            sample_urls,
        ))
    known = [
        (size, segment_durations[index])
        for index, size in zip(sample_indices, samples)
        if size is not None and size > 0 and segment_durations[index] > 0
    ]
    minimum_samples = max(1, (len(sample_indices) + 1) // 2)
    if len(known) < minimum_samples:
        return segment_count, duration, None, False

    sampled_duration = sum(item_duration for _size, item_duration in known)
    if sampled_duration <= 0:
        return segment_count, duration, None, False
    # Weight by segment duration so playlists with nonuniform EXTINF values
    # estimate bytes/second rather than treating a 2s segment like a 10s one.
    sampled_bytes_per_second = sum(size for size, _item_duration in known) / sampled_duration
    all_segments_measured = (
        len(known) == len(segment_urls)
        and abs(sampled_duration - duration) < 1e-6
    )
    estimate = (
        sum(size for size, _item_duration in known)
        if all_segments_measured
        else round(sampled_bytes_per_second * duration)
    )

    # fMP4 initialization data is outside EXTINF and must be counted separately.
    if init_url:
        if init_range_declared:
            # The map's declared range is already the exact selected init-data size.
            estimate += init_range_length or 0
        else:
            init_size = _hls_segment_size(
                init_url, timeout=min(timeout, 1.5),
                source_page_url=source_page_url,
            )
            if init_size is None:
                return segment_count, duration, None, False
            estimate += init_size
    if estimate > 0:
        return segment_count, duration, estimate, all_segments_measured

    return segment_count, duration, None, False


def _inspect_hls_media_playlist(url: str, *, timeout: float) -> tuple[float | None, bool]:
    """Return declared VOD duration; live playlists expose only a moving window."""
    fetched = _fetch_hls_playlist(url, timeout=timeout)
    if fetched is None:
        return None, False
    _final_url, playlist = fetched
    return _hls_duration(playlist)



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
            if result.segment_count is not None:
                lines.append(f"Media segments: {result.segment_count}")
            if result.duration_seconds is not None:
                lines.append(f"Duration: {format_duration(result.duration_seconds)}")
            if result.estimated_size_bytes is not None:
                confidence = "exact" if result.size_is_exact else "estimated"
                lines.append(f"Media size ({confidence}): {format_size(result.estimated_size_bytes)}")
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
                estimate = f", ~{format_size(item.estimated_size_bytes)}" if item.estimated_size_bytes is not None else ""
                lines.append(f"  {index}. {resolution}, {_format_bandwidth(item.bandwidth)}, {media_type}{estimate}")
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
    language = f" · {format_language_name(item.language)}" if item.language else ""
    estimate = f" · ~{format_size(item.estimated_size_bytes)}" if item.estimated_size_bytes is not None else ""
    return resolution + bitrate + codecs + media_type + language + estimate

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
