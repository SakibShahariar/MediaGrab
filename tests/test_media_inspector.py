"""Tests for bounded manifest fetching and inspection output."""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from mediagrab.media_inspector import inspect_manifest, format_inspection, _safe_source_referer


HLS = b"""#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="English",LANGUAGE="en",DEFAULT=YES,URI="audio/en.m3u8"
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="English CC",LANGUAGE="en",URI="subs/en.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360
low/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=2500000,RESOLUTION=1920x1080
high/index.m3u8
"""


DASH = b"""<MPD><Period><AdaptationSet mimeType="video/mp4" codecs="avc1">
<Representation id="low" bandwidth="700000" width="640" height="360"><BaseURL>low.mp4</BaseURL></Representation>
<Representation id="high" bandwidth="3000000" width="1920" height="1080"><BaseURL>high.mp4</BaseURL></Representation>
</AdaptationSet></Period></MPD>"""


def test_source_page_referer_is_sanitized_and_downgrade_safe() -> None:
    assert _safe_source_referer(
        "https://atlantic.bz/watch/672?session=secret#player",
        "https://totallyacdn.app/aws/hls/master.m3u8?sig=private",
    ) == "https://atlantic.bz/watch/672"
    assert _safe_source_referer(
        "https://cdn.example.test/master.m3u8?sig=secret",
        "https://cdn.example.test/master.m3u8?sig=other",
    ) is None
    assert _safe_source_referer(
        "https://atlantic.bz/watch/672",
        "http://cdn.example.test/master.m3u8",
    ) is None
    assert _safe_source_referer(
        "https://user:pass@atlantic.bz/watch/672",
        "https://cdn.example.test/master.m3u8",
    ) is None


def test_manifest_inspection_sends_sanitized_source_page_referer(monkeypatch) -> None:
    import io

    seen = []

    class Response:
        headers = {"Content-Type": "application/vnd.apple.mpegurl"}
        status = 200

        def __init__(self, url: str):
            self.url = url
            self.body = io.BytesIO(b"#EXTM3U\n#EXTINF:6.0,\nsegment.ts\n")

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def geturl(self):
            return self.url

        def read(self, size=-1):
            return self.body.read(size)

    def fake_urlopen(request, timeout):
        seen.append(request)
        return Response(request.full_url)

    monkeypatch.setattr("mediagrab.media_inspector.urlopen", fake_urlopen)
    inspect_manifest(
        "https://cdn.example.test/master.m3u8?sig=private",
        source_page_url="https://atlantic.bz/watch/672?session=secret#player",
    )
    assert seen
    assert seen[0].get_header("Referer") == "https://atlantic.bz/watch/672"


@pytest.fixture()
def manifest_server():
    class Handler(BaseHTTPRequestHandler):
        def do_HEAD(self):
            sizes = {
                "/low/seg1.ts": 100,
                "/low/seg2.ts": 200,
                "/high/seg.ts": 250,
                "/direct/seg1.ts": 100,
                "/direct/seg2.ts": 200,
                "/direct/seg3.ts": 300,
                "/sampled/seg1.ts": 100,
                "/sampled/seg2.ts": 200,
                "/sampled/seg3.ts": 300,
                "/sampled/seg4.ts": 400,
                "/sampled/seg5.ts": 500,
                "/sampled/seg6.ts": 600,
                "/ranges/file.mp4": 600,
            }
            size = sizes.get(self.path)
            if size is None:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(size))
            self.end_headers()

        def do_GET(self):
            segment_sizes = {
                "/low/seg1.ts": 100,
                "/low/seg2.ts": 200,
                "/high/seg.ts": 250,
                "/direct/seg1.ts": 100,
                "/direct/seg2.ts": 200,
                "/direct/seg3.ts": 300,
                **{f"/sampled/seg{index}.ts": index * 100 for index in range(1, 7)},
            }
            if self.path in segment_sizes and self.headers.get("Range") == "bytes=0-0":
                self.send_response(206)
                self.send_header("Content-Range", f"bytes 0-0/{segment_sizes[self.path]}")
                self.send_header("Content-Length", "1")
                self.end_headers()
                self.wfile.write(b"x")
                return
            if self.path == "/low/index.m3u8":
                body, content_type = b"#EXTM3U\n#EXTINF:60.0,\nseg1.ts\n#EXTINF:30.0,\nseg2.ts\n#EXT-X-ENDLIST\n", "application/vnd.apple.mpegurl"
            elif self.path == "/high/index.m3u8":
                body, content_type = b"#EXTM3U\n#EXTINF:90.0,\nseg.ts\n#EXT-X-ENDLIST\n", "application/vnd.apple.mpegurl"
            elif self.path == "/live/index.m3u8":
                body, content_type = b"#EXTM3U\n#EXTINF:6.0,\nseg.ts\n", "application/vnd.apple.mpegurl"
            elif self.path == "/direct/index.m3u8":
                body, content_type = (
                    b"#EXTM3U\n#EXTINF:6.0,\nseg1.ts\n#EXTINF:6.0,\nseg2.ts\n"
                    b"#EXTINF:6.0,\nseg3.ts\n#EXT-X-ENDLIST\n",
                    "application/vnd.apple.mpegurl",
                )
            elif self.path == "/ranges/index.m3u8":
                body, content_type = (
                    b'#EXTM3U\n#EXT-X-MAP:URI="file.mp4",BYTERANGE="100@0"\n'
                    b"#EXTINF:6.0,\n#EXT-X-BYTERANGE:200@100\nfile.mp4\n"
                    b"#EXTINF:6.0,\n#EXT-X-BYTERANGE:300@300\nfile.mp4\n#EXT-X-ENDLIST\n",
                    "application/vnd.apple.mpegurl",
                )
            elif self.path == "/sampled/index.m3u8":
                body, content_type = (
                    b"#EXTM3U\n" + b"".join(
                        f"#EXTINF:6.0,\nseg{index}.ts\n".encode()
                        for index in range(1, 7)
                    ) + b"#EXT-X-ENDLIST\n",
                    "application/vnd.apple.mpegurl",
                )
            elif self.path == "/nested":
                body, content_type = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=900000,RESOLUTION=640x360\nchild/master.m3u8\n", "application/vnd.apple.mpegurl"
            elif self.path == "/child/master.m3u8":
                body, content_type = b'#EXTM3U\n#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="Bengali",LANGUAGE="bn",URI="bn/index.m3u8"\n#EXT-X-STREAM-INF:BANDWIDTH=900000,RESOLUTION=640x360\n../low/index.m3u8\n', "application/vnd.apple.mpegurl"
            elif self.path.startswith("/hls"):
                body, content_type = HLS, "application/vnd.apple.mpegurl"
            elif self.path == "/dash":
                body, content_type = DASH, "application/dash+xml"
            elif self.path == "/large":
                body, content_type = b"x" * (4 * 1024 * 1024 + 1), "application/vnd.apple.mpegurl"
            elif self.path == "/html":
                body, content_type = b"<html/>", "text/html"
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except BrokenPipeError:
                pass

        def log_message(self, _format, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()



def test_inspects_standalone_audio_hls_playlist(monkeypatch) -> None:
    import io

    from mediagrab.media_inspector import _hls_media_playlist_has_audio, _hls_media_playlist_has_video

    playlist = b"#EXTM3U\n#EXTINF:6.0,\naudio/part-1.aac\n#EXTINF:6.0,\naudio/part-2.aac\n#EXT-X-ENDLIST\n"
    assert _hls_media_playlist_has_audio(playlist.decode())
    # MPEG-TS is normally multiplexed; do not guess it is audio-only.
    assert not _hls_media_playlist_has_audio(
        "#EXTM3U\n#EXTINF:6.0,\nsegment.ts\n#EXT-X-ENDLIST\n"
    )
    # CMAF .m4s segments can carry audio or video; the suffix alone is ambiguous.
    fragmented = '#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n#EXTINF:6.0,\nsegment.m4s\n#EXT-X-ENDLIST\n'
    assert not _hls_media_playlist_has_video(fragmented)
    assert not _hls_media_playlist_has_audio(fragmented)
    assert _hls_media_playlist_has_audio(
        '#EXTM3U\n#EXT-X-MAP:URI="init.cmfa"\n#EXTINF:6.0,\nsegment.cmfa\n#EXT-X-ENDLIST\n'
    )

    class Response:
        headers = {"Content-Type": "application/vnd.apple.mpegurl"}
        status = 200

        def __init__(self):
            self.body = io.BytesIO(playlist)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def geturl(self):
            return "https://cdn.example.test/audio/index.m3u8"

        def read(self, size=-1):
            return self.body.read(size)

    monkeypatch.setattr("mediagrab.media_inspector.urlopen", lambda *_args, **_kwargs: Response())
    monkeypatch.setattr(
        "mediagrab.media_inspector._summarize_hls_media_playlist",
        lambda *_args, **_kwargs: (2, 12.0, 1024, False),
    )

    result = inspect_manifest("https://cdn.example.test/audio/index.m3u8")
    assert result.has_audio_stream is True
    assert result.has_video_stream is False
    assert result.segment_count == 2
    assert result.duration_seconds == 12.0
    assert result.estimated_size_bytes == 1024
    assert result.size_is_exact is False



def test_inspects_hls_variants_and_alternate_tracks(manifest_server):
    result = inspect_manifest(manifest_server + "/hls?token=secret")
    assert len(result.variants) == 2
    assert result.variants[0].height == 360
    assert result.variants[1].height == 1080
    assert result.variants[0].duration_seconds == 90.0
    assert result.variants[0].duration_is_complete is True
    assert result.variants[0].estimated_size_bytes == 300
    # Every segment object in these short variant playlists returned a validated total.
    assert result.variants[0].size_is_exact is True
    assert result.variants[1].estimated_size_bytes == 250
    assert result.variants[1].size_is_exact is True
    assert [track.kind for track in result.renditions] == ["audio", "subtitles"]
    rendered = format_inspection(result)
    assert "1920x1080" in rendered
    assert "English CC" in rendered
    assert "language en" in rendered
    assert "token=secret" not in rendered



def test_hls_same_video_playlist_keeps_distinct_audio_group_variants(monkeypatch):
    from mediagrab.capture import HLSRendition, parse_hls_master_playlist
    from mediagrab.media_inspector import (
        _expand_hls_variants, hls_audio_choices,
    )

    master = """#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="en",NAME="English",LANGUAGE="en",DEFAULT=YES,URI="audio/en.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="pt",NAME="Português",LANGUAGE="pt",URI="audio/pt.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=5000000,RESOLUTION=3840x2160,AUDIO="en"
video/2160p.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=5000000,RESOLUTION=3840x2160,AUDIO="pt"
video/2160p.m3u8
"""
    base = "https://cdn.example/master.m3u8"
    variants = parse_hls_master_playlist(base, master)
    fetches = []
    media = "#EXTM3U\n#EXTINF:10,\nseg.ts\n#EXT-X-ENDLIST\n"
    monkeypatch.setattr(
        "mediagrab.media_inspector._fetch_hls_playlist",
        lambda url, **_kwargs: fetches.append(url) or (url, media),
    )
    monkeypatch.setattr(
        "mediagrab.media_inspector._hls_exact_size",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "mediagrab.media_inspector._summarize_hls_media_playlist",
        lambda *_args, **_kwargs: (1, 10.0, 2_000_000, False),
    )

    expanded = _expand_hls_variants(base, variants, timeout=2)
    tracks = [
        HLSRendition(
            kind="audio", group_id=group, name=name, language=language,
            url=f"https://cdn.example/audio/{language}.m3u8",
            is_default=(language == "en"), autoselect=True, forced=False,
        )
        for group, name, language in (
            ("en", "English", "en"), ("pt", "Português", "pt"),
        )
    ]

    assert len(expanded) == 2
    assert [item.audio_group for item in expanded] == ["en", "pt"]
    assert [item.height for item in expanded] == [2160, 2160]
    assert fetches == ["https://cdn.example/video/2160p.m3u8"]
    assert [item.language for item in hls_audio_choices(expanded[0], tracks)] == ["en"]
    assert [item.language for item in hls_audio_choices(expanded[1], tracks)] == ["pt"]


def test_hls_nested_master_expansion_keeps_deepest_qualities_and_audio_group(monkeypatch):
    from mediagrab.capture import HLSVariant
    from mediagrab.media_inspector import _expand_hls_variants

    base = "https://cdn.example/master.m3u8"
    playlists = {
        "https://cdn.example/level1.m3u8": (
            '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=3000000,RESOLUTION=1920x1080\nlevel2.m3u8\n'
        ),
        "https://cdn.example/level2.m3u8": (
            '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1280x720\nlevel3.m3u8\n'
        ),
        "https://cdn.example/level3.m3u8": (
            '#EXTM3U\n'
            '#EXT-X-STREAM-INF:BANDWIDTH=1200000,RESOLUTION=1280x720\n720p.m3u8\n'
            '#EXT-X-STREAM-INF:BANDWIDTH=600000,RESOLUTION=640x360\n360p.m3u8\n'
        ),
        "https://cdn.example/720p.m3u8": "#EXTM3U\n#EXTINF:10,\n720.ts\n#EXT-X-ENDLIST\n",
        "https://cdn.example/360p.m3u8": "#EXTM3U\n#EXTINF:10,\n360.ts\n#EXT-X-ENDLIST\n",
    }
    monkeypatch.setattr(
        "mediagrab.media_inspector._fetch_hls_playlist",
        lambda url, **_kwargs: (url, playlists[url]),
    )
    monkeypatch.setattr(
        "mediagrab.media_inspector._hls_exact_size",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "mediagrab.media_inspector._summarize_hls_media_playlist",
        lambda url, *_args, **_kwargs: (
            1, 10.0, 1_200_000 if "720p" in url else 600_000, False,
        ),
    )

    expanded = _expand_hls_variants(
        base,
        [HLSVariant(
            "https://cdn.example/level1.m3u8", 4_000_000, 3840, 2160,
            "avc1", audio_group="languages",
        )],
        timeout=2,
    )

    assert [item.height for item in expanded] == [720, 360]
    assert [item.audio_group for item in expanded] == ["languages", "languages"]
    assert [item.estimated_size_bytes for item in expanded] == [1_200_000, 600_000]


def test_hls_variant_sizes_use_each_renditions_sampled_segments(monkeypatch):
    from mediagrab.capture import HLSVariant, HLSRendition
    from mediagrab.media_inspector import _expand_hls_variants, combine_hls_size_estimate

    playlists = {
        "https://cdn.example/2160p.m3u8": (
            "#EXTM3U\n#EXTINF:6,\na.ts\n#EXTINF:6,\nb.ts\n#EXTINF:6,\nc.ts\n#EXT-X-ENDLIST\n"
        ),
        "https://cdn.example/1080p.m3u8": (
            "#EXTM3U\n#EXTINF:6,\na.ts\n#EXTINF:6,\nb.ts\n#EXTINF:6,\nc.ts\n#EXT-X-ENDLIST\n"
        ),
    }
    monkeypatch.setattr(
        "mediagrab.media_inspector._fetch_hls_playlist",
        lambda url, **_kwargs: (url, playlists[url]),
    )
    monkeypatch.setattr(
        "mediagrab.media_inspector._hls_exact_size",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "mediagrab.media_inspector._summarize_hls_media_playlist",
        lambda url, *_args, **_kwargs: (
            3, 18.0, 4_200_000 if "2160p" in url else 1_100_000, False,
        ),
    )
    variants = [
        HLSVariant("https://cdn.example/2160p.m3u8", 5_000_000, 3840, 2160, "avc1", audio_group="aud"),
        HLSVariant("https://cdn.example/1080p.m3u8", 2_000_000, 1920, 1080, "avc1", audio_group="aud"),
    ]

    result = _expand_hls_variants("https://cdn.example/master.m3u8", variants, timeout=2)

    assert [item.estimated_size_bytes for item in result] == [4_200_000, 1_100_000]
    assert all(item.size_is_exact is False for item in result)
    assert all(item.size_includes_audio is False for item in result)
    audio = HLSRendition(
        kind="audio", group_id="aud", name="English", language="en",
        url="https://cdn.example/audio.m3u8", is_default=True,
        autoselect=True, forced=False, estimated_size_bytes=900_000,
    )
    assert combine_hls_size_estimate(result[0], audio) == (5_100_000, False)


def test_hls_size_fallback_prefers_average_bandwidth_over_peak(monkeypatch):
    from mediagrab.capture import HLSVariant
    from mediagrab.media_inspector import _expand_hls_variants

    playlist = "#EXTM3U\\n#EXTINF:10,\\nseg.ts\\n#EXT-X-ENDLIST\\n"
    monkeypatch.setattr(
        "mediagrab.media_inspector._fetch_hls_playlist",
        lambda url, **_kwargs: (url, playlist),
    )
    monkeypatch.setattr(
        "mediagrab.media_inspector._hls_exact_size",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "mediagrab.media_inspector._summarize_hls_media_playlist",
        lambda *_args, **_kwargs: (1, 10.0, None, False),
    )
    variants = [
        HLSVariant(
            "https://cdn.example/2160p.m3u8", 8_000_000, 3840, 2160,
            "avc1", average_bandwidth=4_000_000,
        ),
        HLSVariant(
            "https://cdn.example/1080p.m3u8", 3_000_000, 1920, 1080,
            "avc1", average_bandwidth=1_500_000,
        ),
    ]

    result = _expand_hls_variants(
        "https://cdn.example/master.m3u8", variants, timeout=2,
    )

    assert [item.estimated_size_bytes for item in result] == [5_000_000, 1_875_000]
    assert [item.bandwidth for item in result] == [8_000_000, 3_000_000]
    assert [item.average_bandwidth for item in result] == [4_000_000, 1_500_000]
    assert all(item.size_is_exact is False for item in result)


def test_hls_variant_falls_back_to_its_own_bandwidth_when_segment_ranges_are_unavailable(monkeypatch):
    from mediagrab.capture import HLSVariant, HLSRendition
    from mediagrab.media_inspector import _expand_hls_variants, combine_hls_size_estimate

    playlist = "#EXTM3U\n#EXTINF:10,\nseg.ts\n#EXT-X-ENDLIST\n"
    monkeypatch.setattr(
        "mediagrab.media_inspector._fetch_hls_playlist",
        lambda url, **_kwargs: (url, playlist),
    )
    monkeypatch.setattr(
        "mediagrab.media_inspector._hls_exact_size",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "mediagrab.media_inspector._summarize_hls_media_playlist",
        lambda *_args, **_kwargs: (1, 10.0, None, False),
    )
    variants = [
        HLSVariant("https://cdn.example/2160p.m3u8", 8_000_000, 3840, 2160, "avc1", audio_group="aud"),
        HLSVariant("https://cdn.example/1080p.m3u8", 2_000_000, 1920, 1080, "avc1", audio_group="aud"),
    ]

    result = _expand_hls_variants(
        "https://cdn.example/master.m3u8", variants, timeout=2,
    )

    assert [item.estimated_size_bytes for item in result] == [10_000_000, 2_500_000]
    assert all(item.size_is_exact is False for item in result)
    assert all(item.size_includes_audio is True for item in result)
    audio = HLSRendition(
        kind="audio", group_id="aud", name="English", language="en",
        url="https://cdn.example/audio.m3u8", is_default=True,
        autoselect=True, forced=False, estimated_size_bytes=900_000,
    )
    assert combine_hls_size_estimate(result[0], audio) == (10_000_000, False)


def test_expands_audio_rendition_with_its_own_vod_size_estimate(monkeypatch):
    from mediagrab.media_inspector import _expand_hls_renditions

    master = (
        '#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="English",'
        'LANGUAGE="en",DEFAULT=YES,URI="audio/en.m3u8"\n'
        '#EXT-X-STREAM-INF:BANDWIDTH=2500000,RESOLUTION=1920x1080,AUDIO="aud"\nvideo.m3u8\n'
    )
    audio_url = "https://cdn.example/audio/en.m3u8"
    audio_playlist = "#EXTM3U\n#EXTINF:6,\na.ts\n#EXTINF:6,\nb.ts\n#EXT-X-ENDLIST\n"
    monkeypatch.setattr(
        "mediagrab.media_inspector._fetch_hls_playlist",
        lambda url, **_kwargs: (url, audio_playlist) if url == audio_url else None,
    )
    monkeypatch.setattr(
        "mediagrab.media_inspector._summarize_hls_media_playlist",
        lambda *_args, **_kwargs: (2, 12.0, 180_000, False),
    )

    renditions = _expand_hls_renditions(
        "https://cdn.example/master.m3u8", master, timeout=2,
    )

    assert len(renditions) == 1
    assert renditions[0].kind == "audio"
    assert renditions[0].duration_seconds == 12.0
    assert renditions[0].estimated_size_bytes == 180_000
    assert renditions[0].size_is_exact is False
    assert renditions[0].segment_count == 2


def test_collects_subtitle_languages_from_nested_hls_master(manifest_server):
    result = inspect_manifest(manifest_server + "/nested")
    subtitles = [item for item in result.renditions if item.kind == "subtitles"]
    assert len(subtitles) == 1
    assert subtitles[0].language == "bn"
    assert subtitles[0].name == "Bengali"

def test_inspects_dash_representations(manifest_server):
    result = inspect_manifest(manifest_server + "/dash")
    assert len(result.representations) == 2
    assert result.representations[1].height == 1080
    assert result.representations[1].url == manifest_server + "/high.mp4"


@pytest.mark.parametrize("url", [
    "file:///tmp/manifest.m3u8",
    "https://user:pass@example.test/manifest.m3u8",
])
def test_rejects_unsupported_or_credential_urls(url):
    with pytest.raises(ValueError):
        inspect_manifest(url)


def test_rejects_non_manifest_response(manifest_server):
    with pytest.raises(ValueError, match="recognizable HLS or DASH"):
        inspect_manifest(manifest_server + "/html")


def test_rejects_oversized_manifest(manifest_server):
    with pytest.raises(ValueError, match="size limit"):
        inspect_manifest(manifest_server + "/large")


def test_reports_http_errors_without_echoing_url(manifest_server):
    with pytest.raises(ValueError, match="HTTP 404") as exc:
        inspect_manifest(manifest_server + "/missing?token=secret")
    assert "secret" not in str(exc.value)


def test_rejects_nonpositive_timeout():
    with pytest.raises(ValueError, match="timeout must be positive"):
        inspect_manifest("https://example.test/manifest.m3u8", timeout=0)


def test_inspector_rejects_redirect_with_embedded_credentials(monkeypatch) -> None:
    from email.message import Message
    from mediagrab.media_inspector import inspect_manifest

    class Response:
        headers = Message()
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def geturl(self):
            return "https://user:secret@cdn.example/master.m3u8"
        def read(self, _limit):
            return b"#EXTM3U"

    monkeypatch.setattr("mediagrab.media_inspector.urlopen", lambda *_args, **_kwargs: Response())
    with pytest.raises(ValueError, match="redirected to an unsupported URL"):
        inspect_manifest("https://cdn.example/master.m3u8")


def test_formats_dash_representation_quality_without_fabricating_metadata():
    from mediagrab.capture import DASHRepresentation
    from mediagrab.media_inspector import format_dash_representation_label

    known = DASHRepresentation("hd", "https://cdn.example/hd.mp4", 2_500_000, 1920, 1080, "video/mp4", "avc1.640028")
    unknown = DASHRepresentation("mystery", None, None, None, None, None, None)
    assert format_dash_representation_label(known) == "1920×1080 · 2500 kb/s · avc1.640028 · video/mp4"
    assert format_dash_representation_label(unknown) == "Unknown resolution"


def test_formats_duration_and_estimated_size_without_fabricating_metadata():
    from mediagrab.media_inspector import format_duration, format_size

    assert format_duration(3661.4) == "1:01:01"
    assert format_duration(59.6) == "1:00"
    assert format_duration(None) is None
    assert format_size(1_572_864) == "1.5 MiB"
    assert format_size(None) is None


def test_live_hls_playlist_duration_is_not_reported_as_total(manifest_server):
    from mediagrab.media_inspector import _inspect_hls_media_playlist

    duration, complete = _inspect_hls_media_playlist(
        manifest_server + "/live/index.m3u8", timeout=2
    )
    assert duration is None
    assert complete is False


def test_inspects_standalone_hls_media_playlist_segments_and_exact_size(manifest_server):
    result = inspect_manifest(manifest_server + "/direct/index.m3u8")

    assert result.variants == ()
    assert result.has_video_stream is True
    assert result.segment_count == 3
    assert result.duration_seconds == 18.0
    assert result.estimated_size_bytes == 600
    assert result.size_is_exact is True


def test_standalone_hls_exact_segment_totals_when_all_ranges_validate(manifest_server):
    result = inspect_manifest(manifest_server + "/sampled/index.m3u8")

    assert result.segment_count == 6
    assert result.duration_seconds == 36.0
    # Every segment object is individually measured because the playlist is short.
    assert result.estimated_size_bytes == 2100
    assert result.size_is_exact is True


def test_standalone_hls_large_playlist_samples_twelve_spread_segments(monkeypatch):
    from mediagrab.media_inspector import _summarize_hls_media_playlist

    playlist = "#EXTM3U\n" + "".join(
        f"#EXTINF:6.0,\nseg{index}.ts\n" for index in range(1, 19)
    ) + "#EXT-X-ENDLIST\n"
    probed = []
    only_three_samples = False

    def probe(url, *, timeout, source_page_url=None):
        probed.append(url)
        index = int(url.rsplit("seg", 1)[1].split(".", 1)[0])
        if only_three_samples and index not in {1, 6, 18}:
            return None
        return 1000 + index * 100

    monkeypatch.setattr("mediagrab.media_inspector._hls_segment_size", probe)
    count, duration, estimate, exact = _summarize_hls_media_playlist(
        "https://cdn.example/video/index.m3u8", playlist, timeout=2,
    )

    assert count == 18
    assert duration == 108.0
    assert len(probed) == 12
    # The evenly distributed samples preserve the linear trend across all 18 segments.
    assert estimate == 35_100
    assert exact is False
    only_three_samples = True
    assert _summarize_hls_media_playlist(
        "https://cdn.example/video/index.m3u8", playlist, timeout=2,
    )[2] is None, "three of twelve samples must not drive a full-playlist estimate"


def test_standalone_hls_byte_ranges_and_init_segment_produce_exact_size(manifest_server):
    result = inspect_manifest(manifest_server + "/ranges/index.m3u8")

    # The playlist uses a generic MP4 byte-range object, so its stream type is
    # unknown; its bounded VOD segment summary is still useful and safe.\n    assert result.has_video_stream is None\n    assert result.has_audio_stream is False\n    assert result.segment_count == 3\n    assert result.duration_seconds == 12.0\n    assert result.estimated_size_bytes == 600\n    assert result.size_is_exact is True\n\n\ndef test_live_hls_media_playlist_exposes_window_count_but_not_total_duration_or_size(manifest_server):
    result = inspect_manifest(manifest_server + "/live/index.m3u8")

    assert result.segment_count == 1
    assert result.duration_seconds is None
    assert result.estimated_size_bytes is None
    assert result.size_is_exact is False


def test_inspects_dash_audio_and_subtitle_language_metadata(manifest_server, monkeypatch):
    from mediagrab.media_inspector import inspect_manifest, format_dash_representation_label

    mpd = b"""<MPD><Period>
      <AdaptationSet mimeType="audio/mp4" lang="en"><Representation id="audio"><BaseURL>audio.m4a</BaseURL></Representation></AdaptationSet>
      <AdaptationSet mimeType="text/vtt" lang="bn"><Representation id="subs"><BaseURL>captions/bn.vtt</BaseURL></Representation></AdaptationSet>
    </Period></MPD>"""
    from mediagrab import media_inspector
    original = media_inspector.urlopen
    class Response:
        headers = {"Content-Type": "application/dash+xml"}
        status = 200
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def geturl(self): return manifest_server + "/dash"
        def read(self, _limit): return mpd
    monkeypatch.setattr(media_inspector, "urlopen", lambda *_args, **_kwargs: Response())
    result = inspect_manifest(manifest_server + "/dash")
    assert [item.language for item in result.representations] == ["en", "bn"]
    assert "English (en)" in format_dash_representation_label(result.representations[0])
    assert result.has_subtitle_stream is True



def test_hls_segment_size_prefers_validated_range_total_over_head_metadata(monkeypatch):
    from email.message import Message
    from mediagrab.media_inspector import _hls_segment_size

    calls = []

    class Response:
        status = 206
        headers = Message()
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def geturl(self):
            return "https://cdn.example.test/segment.ts"
        def read(self, _limit):
            return b"x"

    def fake_urlopen(request, timeout):
        calls.append(request.get_method())
        response = Response()
        if request.get_method() == "GET":
            response.headers["Content-Range"] = "bytes 0-0/12345"
        return response

    monkeypatch.setattr("mediagrab.media_inspector.urlopen", fake_urlopen)
    assert _hls_segment_size("https://cdn.example.test/segment.ts", timeout=2) == 12345
    assert calls == ["GET"]


def test_hls_segment_size_rejects_range_ignored_and_does_not_use_head(monkeypatch):
    from email.message import Message
    from mediagrab.media_inspector import _hls_segment_size

    calls = []

    class Response:
        status = 200
        def __init__(self):
            self.headers = Message()
            self.headers["Content-Length"] = "9000000"
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def geturl(self): return "https://cdn.example.test/segment.ts"

    def fake_urlopen(request, timeout):
        calls.append(request.get_method())
        return Response()

    monkeypatch.setattr("mediagrab.media_inspector.urlopen", fake_urlopen)
    assert _hls_segment_size("https://cdn.example.test/segment.ts", timeout=2) is None
    assert calls == ["GET"], "an ignored Range request must not fall back to misleading HEAD metadata"


def test_hls_exact_size_uses_only_validated_range_totals(monkeypatch):
    from email.message import Message
    from mediagrab.media_inspector import _hls_exact_size

    calls = []

    class Response:
        def __init__(self, status, headers):
            self.status = status
            self.headers = Message()
            for key, value in headers.items():
                self.headers[key] = value
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def geturl(self): return "https://cdn.example.test/seg.ts"

    def fake_urlopen(request, timeout):
        calls.append(request.get_method())
        if request.get_method() == "GET":
            return Response(206, {"Content-Range": "bytes 0-0/321", "Content-Length": "1"})
        return Response(200, {"Content-Length": "999"})

    monkeypatch.setattr("mediagrab.media_inspector.urlopen", fake_urlopen)
    playlist = "#EXTM3U\n#EXTINF:4.0,\nseg.ts\n#EXT-X-ENDLIST\n"
    assert _hls_exact_size("https://cdn.example.test/index.m3u8", playlist, timeout=2) == 321
    assert calls == ["GET"]


def test_hls_exact_size_refuses_unverified_head_length(monkeypatch):
    from email.message import Message
    from mediagrab.media_inspector import _hls_exact_size

    calls = []

    class Response:
        def __init__(self, status, headers):
            self.status = status
            self.headers = Message()
            for key, value in headers.items():
                self.headers[key] = value
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def geturl(self): return "https://cdn.example.test/seg.ts"

    def fake_urlopen(request, timeout):
        calls.append(request.get_method())
        return Response(200, {"Content-Length": "999"})

    monkeypatch.setattr("mediagrab.media_inspector.urlopen", fake_urlopen)
    playlist = "#EXTM3U\n#EXTINF:4.0,\nseg.ts\n#EXT-X-ENDLIST\n"
    assert _hls_exact_size("https://cdn.example.test/index.m3u8", playlist, timeout=2) is None
    assert calls == ["GET"]


def test_hls_byte_ranges_do_not_use_unselected_backing_object_length(monkeypatch):
    from mediagrab.media_inspector import _summarize_hls_media_playlist

    # The backing MP4 is much larger than the ranges selected by this playlist.
    # A HEAD Content-Length would describe the whole object, not this rendition.
    monkeypatch.setattr(
        "mediagrab.media_inspector._hls_segment_size",
        lambda *_args, **_kwargs: 9_000_000,
    )
    playlist = """#EXTM3U
#EXT-X-MAP:URI="shared.mp4",BYTERANGE="100@0"
#EXTINF:4.0,
#EXT-X-BYTERANGE:200@100
shared.mp4
#EXTINF:4.0,
#EXT-X-BYTERANGE:300@300
shared.mp4
#EXT-X-ENDLIST
"""
    count, duration, estimate, exact = _summarize_hls_media_playlist(
        "https://cdn.example.test/video/index.m3u8", playlist, timeout=2,
    )

    assert count == 3
    assert duration == 8.0
    assert estimate == 600
    assert exact is True


def test_hls_map_byte_range_is_added_to_all_measured_segment_sizes(monkeypatch):
    from mediagrab.media_inspector import _summarize_hls_media_playlist

    probed = []

    def probe(url, *, timeout, source_page_url=None):
        probed.append(url)
        return 200 if url.endswith("seg1.ts") else 300

    monkeypatch.setattr("mediagrab.media_inspector._hls_segment_size", probe)
    playlist = """#EXTM3U
#EXT-X-MAP:URI="shared.mp4",BYTERANGE="100@0"
#EXTINF:4.0,
seg1.ts
#EXTINF:4.0,
seg2.ts
#EXT-X-ENDLIST
"""
    count, duration, estimate, exact = _summarize_hls_media_playlist(
        "https://cdn.example.test/video/index.m3u8", playlist, timeout=2,
    )

    assert count == 3
    assert duration == 8.0
    assert estimate == 600
    assert exact is True
    assert probed == [
        "https://cdn.example.test/video/seg1.ts",
        "https://cdn.example.test/video/seg2.ts",
    ]


def test_hls_invalid_map_byte_range_does_not_probe_backing_object(monkeypatch):
    from mediagrab.media_inspector import _summarize_hls_media_playlist

    probed = []
    monkeypatch.setattr(
        "mediagrab.media_inspector._hls_segment_size",
        lambda url, **_kwargs: probed.append(url) or 900_000,
    )
    playlist = """#EXTM3U
#EXT-X-MAP:URI="shared.mp4",BYTERANGE="invalid"
#EXTINF:4.0,
seg.ts
#EXT-X-ENDLIST
"""

    count, duration, estimate, exact = _summarize_hls_media_playlist(
        "https://cdn.example.test/video/index.m3u8", playlist, timeout=2,
    )

    assert count == 2
    assert duration == 4.0
    assert estimate is None
    assert exact is False
    assert probed == []


def test_hls_exact_size_skips_map_byte_range_backing_object(monkeypatch):
    from mediagrab.media_inspector import _hls_exact_size

    probed = []
    monkeypatch.setattr(
        "mediagrab.media_inspector._hls_segment_size",
        lambda url, **_kwargs: probed.append(url) or 900_000,
    )
    playlist = """#EXTM3U
#EXT-X-MAP:URI="shared.mp4",BYTERANGE="100@0"
#EXTINF:4.0,
seg.ts
#EXT-X-ENDLIST
"""

    assert _hls_exact_size(
        "https://cdn.example.test/video/index.m3u8", playlist, timeout=2,
    ) is None
    assert probed == []


def test_hls_incomplete_byte_range_metadata_does_not_probe_whole_resource(monkeypatch):
    from mediagrab.media_inspector import _summarize_hls_media_playlist

    probes = []
    monkeypatch.setattr(
        "mediagrab.media_inspector._hls_segment_size",
        lambda url, **_kwargs: probes.append(url) or 50_000,
    )
    playlist = """#EXTM3U
#EXTINF:4.0,
#EXT-X-BYTERANGE:200@0
shared.mp4
#EXTINF:4.0,
#EXT-X-BYTERANGE:invalid
shared.mp4
#EXT-X-ENDLIST
"""
    count, duration, estimate, exact = _summarize_hls_media_playlist(
        "https://cdn.example.test/video/index.m3u8", playlist, timeout=2,
    )

    assert count == 2
    assert duration == 8.0
    assert estimate is None
    assert exact is False
    assert probes == []


def test_hls_exact_size_handles_initialization_map(monkeypatch):
    from mediagrab.media_inspector import _hls_exact_size

    probed = []
    def fake_probe(url, *, timeout, source_page_url=None, require_range=False):
        probed.append(url)
        return 100 if url.endswith("init.mp4") else 250

    monkeypatch.setattr("mediagrab.media_inspector._hls_segment_size", fake_probe)
    playlist = '#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n#EXTINF:4.0,\nsegment.m4s\n'
    assert _hls_exact_size("https://cdn.example.test/video/index.m3u8", playlist, timeout=2) == 350
    assert probed == [
        "https://cdn.example.test/video/init.mp4",
        "https://cdn.example.test/video/segment.m4s",
    ]
