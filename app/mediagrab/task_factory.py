"""Select the appropriate transfer engine for a candidate URL."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse

from mediagrab.capture import MediaKind, classify_media
from mediagrab.downloader import DownloadTask
from mediagrab.media_stream import MediaStreamTask


def create_download_task(
    url: str,
    destination: str | Path,
    *,
    audio_url: str | None = None,
    subtitle_url: str | None = None,
    expected_checksum: str | None = None,
    output_format: str | None = None,
    dash_video_stream_index: int | None = None,
    max_bytes_per_second: int = 0,
    filename: str | None = None,
    connections: int = 1,
    proxy_url: str | None = None,
    audio_only: bool = False,
    resume_urls: tuple[str, ...] = (),
    source_page_url: str | None = None,
):
    """Create a transfer task, preserving explicitly selected alternate tracks."""
    parsed = urlparse(url)
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URLs with embedded credentials are not accepted")
    kind = classify_media(url)
    # Transport-stream segments are usually H.264/AAC and can be stream-copied
    # into MP4. Route them through FFmpeg instead of saving raw .ts bytes.
    is_transport_segment = parsed.path.lower().endswith(".ts")
    resolved_format = output_format or ("mp4" if kind in {MediaKind.HLS, MediaKind.DASH} or is_transport_segment else "mkv")
    if kind in {MediaKind.HLS, MediaKind.DASH} or audio_url or subtitle_url or is_transport_segment:
        return MediaStreamTask(
            url, destination,
            audio_url=audio_url,
            subtitle_url=subtitle_url,
            expected_checksum=expected_checksum,
            output_format=resolved_format,
            dash_video_stream_index=dash_video_stream_index,
            filename=filename,
            audio_only=audio_only,
            proxy_url=proxy_url,
            source_page_url=source_page_url,
        )

    # An HLS TYPE=SUBTITLES rendition is WebVTT by definition, but some
    # providers expose it as a direct text file whose URL misleadingly ends
    # in .srt. Keep the native HTTP transfer engine, while honoring the
    # explicitly selected output format instead of inheriting that URL suffix.
    if resolved_format == "vtt":
        source_name = filename or Path(parsed.path).name or "subtitles"
        filename = f"{Path(source_name).stem or 'subtitles'}.vtt"

    return DownloadTask(
        url, destination,
        expected_checksum=expected_checksum,
        max_bytes_per_second=max_bytes_per_second,
        filename=filename,
        connections=connections,
        proxy_url=proxy_url,
        resume_urls=resume_urls,
        source_page_url=source_page_url,
    )
