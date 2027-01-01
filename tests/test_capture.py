"""Tests for site-independent media classification and HLS parsing."""

from __future__ import annotations

import pytest

from mediagrab.capture import (
    MediaKind,
    classify_media,
    parse_dash_representations,
    parse_hls_master_playlist,
    parse_hls_renditions,
)


@pytest.mark.parametrize(
    ("url", "content_type", "expected"),
    [
        ("https://cdn.example/video.mp4?token=secret", None, MediaKind.DIRECT),
        ("https://cdn.example/stream", "video/mp4; codecs=avc1", MediaKind.DIRECT),
        ("https://cdn.example/master.m3u8?x=1", None, MediaKind.HLS),
        ("https://cdn.example/live", "application/vnd.apple.mpegurl", MediaKind.HLS),
        ("https://cdn.example/manifest.mpd", None, MediaKind.DASH),
        ("https://cdn.example/manifest", "application/dash+xml", MediaKind.DASH),
        ("https://cdn.example/subtitles/en.vtt", None, MediaKind.DIRECT),
        ("https://cdn.example/subtitles/en.srt", None, MediaKind.DIRECT),
        ("https://example.test/page", "text/html; charset=utf-8", MediaKind.UNKNOWN),
        ("file:///tmp/video.mp4", "video/mp4", MediaKind.UNKNOWN),
    ],
)
def test_classifies_media_candidates(url, content_type, expected) -> None:
    assert classify_media(url, content_type) is expected


def test_parses_hls_variants_and_resolves_relative_urls() -> None:
    playlist = """#EXTM3U
#EXT-X-VERSION:3
#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360,CODECS="avc1.4d401e,mp4a.40.2",AUDIO="audio",SUBTITLES="subs"
low/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=2500000,AVERAGE-BANDWIDTH=2200000,RESOLUTION=1280x720
../high/index.m3u8
"""
    variants = parse_hls_master_playlist(
        "https://cdn.example/media/master.m3u8", playlist
    )

    assert len(variants) == 2
    assert variants[0].url == "https://cdn.example/media/low/index.m3u8"
    assert variants[0].bandwidth == 800000
    assert (variants[0].width, variants[0].height) == (640, 360)
    assert variants[0].codecs == "avc1.4d401e,mp4a.40.2"
    assert variants[0].audio_group == "audio"
    assert variants[0].subtitle_group == "subs"
    assert variants[1].url == "https://cdn.example/high/index.m3u8"
    assert variants[1].bandwidth == 2500000
    assert variants[1].average_bandwidth == 2200000
    assert (variants[1].width, variants[1].height) == (1280, 720)


def test_media_playlist_has_no_variants() -> None:
    playlist = """#EXTM3U
#EXT-X-TARGETDURATION:6
#EXTINF:6.0,
segment-001.ts
"""
    assert parse_hls_master_playlist(
        "https://cdn.example/live/index.m3u8", playlist
    ) == []


def test_rejects_invalid_playlist_and_base_url() -> None:
    with pytest.raises(ValueError, match="Not a valid HLS playlist"):
        parse_hls_master_playlist("https://cdn.example/master.m3u8", "not a playlist")
    with pytest.raises(ValueError, match="valid HTTP"):
        parse_hls_master_playlist("file:///tmp/master.m3u8", "#EXTM3U")



def test_parses_namespaced_dash_representations_and_inherited_metadata() -> None:
    manifest = """<?xml version="1.0"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011">
  <Period>
    <AdaptationSet mimeType="video/mp4" codecs="avc1.640028">
      <Representation id="low" bandwidth="800000" width="640" height="360">
        <BaseURL>video/low.mp4</BaseURL>
      </Representation>
      <Representation id="high" bandwidth="2500000" width="1920" height="1080">
        <BaseURL>https://cdn.example/high.mp4</BaseURL>
      </Representation>
    </AdaptationSet>
    <AdaptationSet mimeType="audio/mp4" codecs="mp4a.40.2">
      <Representation id="audio" bandwidth="128000">
        <BaseURL>audio/en.m4a</BaseURL>
      </Representation>
    </AdaptationSet>
  </Period>
</MPD>"""
    reps = parse_dash_representations("https://cdn.example/manifests/movie.mpd", manifest)
    assert len(reps) == 3
    assert reps[0].url == "https://cdn.example/manifests/video/low.mp4"
    assert (reps[0].width, reps[0].height, reps[0].bandwidth) == (640, 360, 800000)
    assert reps[0].mime_type == "video/mp4"
    assert reps[0].codecs == "avc1.640028"
    assert reps[1].url == "https://cdn.example/high.mp4"
    assert reps[2].url == "https://cdn.example/manifests/audio/en.m4a"
    assert reps[2].mime_type == "audio/mp4"
    assert reps[2].codecs == "mp4a.40.2"


def test_dash_template_representation_does_not_claim_direct_file_url() -> None:
    manifest = """<MPD><Period><AdaptationSet mimeType="video/mp4">
      <Representation id="v1" bandwidth="900000">
        <SegmentTemplate media="chunk-$Number$.m4s" initialization="init.mp4"/>
      </Representation>
    </AdaptationSet></Period></MPD>"""
    reps = parse_dash_representations("https://cdn.example/movie.mpd", manifest)
    assert len(reps) == 1
    assert reps[0].url is None
    assert reps[0].id == "v1"
    assert reps[0].mime_type == "video/mp4"


def test_dash_rejects_invalid_xml_and_non_mpd_documents() -> None:
    with pytest.raises(ValueError, match="Invalid DASH XML"):
        parse_dash_representations("https://cdn.example/movie.mpd", "<MPD>")
    with pytest.raises(ValueError, match="Not a DASH MPD"):
        parse_dash_representations("https://cdn.example/movie.mpd", "<html/>")
    with pytest.raises(ValueError, match="valid HTTP"):
        parse_dash_representations("file:///tmp/movie.mpd", "<MPD/>")


def test_dash_manifest_without_representations_returns_empty_list() -> None:
    assert parse_dash_representations(
        "https://cdn.example/movie.mpd", "<MPD><Period/></MPD>"
    ) == []



def test_parses_hls_audio_and_subtitle_renditions() -> None:
    playlist = """#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="English",LANGUAGE="en",DEFAULT=YES,AUTOSELECT=YES,URI="audio/en.m3u8"
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="English CC",LANGUAGE="en",DEFAULT=YES,AUTOSELECT=YES,FORCED=NO,URI="../subs/en.vtt"
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="Japanese",LANGUAGE="ja",URI="https://cdn.example/ja.m3u8"
#EXT-X-MEDIA:TYPE=CLOSED-CAPTIONS,GROUP-ID="cc",NAME="CC1",INSTREAM-ID="CC1"
"""
    tracks = parse_hls_renditions("https://cdn.example/show/master.m3u8", playlist)
    assert len(tracks) == 3
    assert tracks[0].kind == "audio"
    assert tracks[0].url == "https://cdn.example/show/audio/en.m3u8"
    assert tracks[0].language == "en"
    assert tracks[0].is_default and tracks[0].autoselect
    assert tracks[1].kind == "subtitles"
    assert tracks[1].url == "https://cdn.example/subs/en.vtt"
    assert tracks[1].name == "English CC"
    assert tracks[1].forced is False
    assert tracks[2].url == "https://cdn.example/ja.m3u8"
    assert tracks[2].language == "ja"


def test_hls_renditions_allow_tracks_without_separate_uri() -> None:
    playlist = """#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="Main",DEFAULT=YES
"""
    tracks = parse_hls_renditions("https://cdn.example/master.m3u8", playlist)
    assert len(tracks) == 1
    assert tracks[0].url is None


def test_hls_renditions_reject_invalid_playlist() -> None:
    with pytest.raises(ValueError, match="Not a valid HLS playlist"):
        parse_hls_renditions("https://cdn.example/master.m3u8", "not a playlist")


def test_hls_renditions_accept_utf8_bom() -> None:
    playlist = chr(0xFEFF) + "#EXTM3U" + chr(10) + '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="English",URI="audio/en.m3u8"' + chr(10)
    tracks = parse_hls_renditions("https://cdn.example/master.m3u8", playlist)
    assert len(tracks) == 1
    assert tracks[0].url == "https://cdn.example/audio/en.m3u8"


@pytest.mark.parametrize("url", ["https://[malformed", "https:///missing-host.mp4"])
def test_malformed_candidate_urls_are_unknown(url: str) -> None:
    assert classify_media(url) is MediaKind.UNKNOWN


def test_hls_rendition_parser_rejects_embedded_credentials() -> None:
    with pytest.raises(ValueError, match="embedded credentials"):
        parse_hls_renditions("https://user:secret@cdn.example/master.m3u8", "#EXTM3U")


def test_hls_master_parser_rejects_embedded_credentials() -> None:
    with pytest.raises(ValueError, match="embedded credentials"):
        parse_hls_master_playlist("https://user:secret@cdn.example/master.m3u8", "#EXTM3U")


def test_dash_parser_rejects_embedded_credentials() -> None:
    with pytest.raises(ValueError, match="embedded credentials"):
        parse_dash_representations("https://user:secret@cdn.example/manifest.mpd", "<MPD/>")


def test_dash_resolves_baseurl_inheritance_at_each_manifest_level() -> None:
    manifest = """<MPD xmlns="urn:mpeg:dash:schema:mpd:2011">
      <BaseURL>assets/</BaseURL>
      <Period>
        <BaseURL>period-1/</BaseURL>
        <AdaptationSet mimeType="video/mp4">
          <BaseURL>video/</BaseURL>
          <Representation id="inherited" bandwidth="1000000">
            <BaseURL>720/</BaseURL>
          </Representation>
          <Representation id="absolute" bandwidth="2000000">
            <BaseURL>https://cdn.example/independent/1080.mp4</BaseURL>
          </Representation>
        </AdaptationSet>
      </Period>
    </MPD>"""
    reps = parse_dash_representations("https://origin.example/manifests/movie.mpd", manifest)

    assert [item.url for item in reps] == [
        "https://origin.example/manifests/assets/period-1/video/720/",
        "https://cdn.example/independent/1080.mp4",
    ]


def test_dash_segment_template_timeline_is_not_misreported_as_direct_url() -> None:
    manifest = """<MPD xmlns="urn:mpeg:dash:schema:mpd:2011">
      <Period>
        <AdaptationSet mimeType="video/mp4">
          <SegmentTemplate timescale="1000" initialization="init-$RepresentationID$.mp4"
                           media="chunk-$RepresentationID$-$Number%05d$.m4s" startNumber="1">
            <SegmentTimeline>
              <S t="0" d="2000" r="2"/>
              <S d="1500"/>
            </SegmentTimeline>
          </SegmentTemplate>
          <Representation id="video-720" bandwidth="1800000" width="1280" height="720"/>
        </AdaptationSet>
      </Period>
    </MPD>"""
    reps = parse_dash_representations("https://cdn.example/live/manifest.mpd", manifest)

    assert len(reps) == 1
    assert reps[0].id == "video-720"
    assert reps[0].height == 720
    # SegmentTemplate/Timeline URLs require a segment-aware downloader; a
    # template string must never be presented as a directly downloadable file.
    assert reps[0].url is None


def test_dash_segment_list_and_representation_template_remain_unresolved() -> None:
    manifest = """<MPD><Period><AdaptationSet mimeType="video/mp4">
      <Representation id="list" bandwidth="800000">
        <SegmentList timescale="1">
          <Initialization sourceURL="init.mp4"/>
          <SegmentURL media="segment-1.m4s"/>
          <SegmentURL media="segment-2.m4s"/>
        </SegmentList>
      </Representation>
      <Representation id="template" bandwidth="1200000">
        <SegmentTemplate media="part-$Number$.m4s" initialization="init.mp4"/>
      </Representation>
    </AdaptationSet></Period></MPD>"""
    reps = parse_dash_representations("https://cdn.example/movie/manifest.mpd", manifest)

    assert [item.id for item in reps] == ["list", "template"]
    assert all(item.url is None for item in reps)


def test_dash_segment_base_with_baseurl_is_not_exposed_as_direct_file() -> None:
    manifest = """<MPD><Period><AdaptationSet mimeType="video/mp4">
      <Representation id="indexed" bandwidth="1400000">
        <BaseURL>indexed-video.mp4</BaseURL>
        <SegmentBase indexRange="0-999">
          <Initialization range="0-699"/>
        </SegmentBase>
      </Representation>
    </AdaptationSet></Period></MPD>"""
    reps = parse_dash_representations("https://cdn.example/movie/manifest.mpd", manifest)

    assert len(reps) == 1
    assert reps[0].id == "indexed"
    assert reps[0].url is None


def test_dash_inherited_segment_template_suppresses_representation_baseurl() -> None:
    manifest = """<MPD><Period><AdaptationSet mimeType="video/mp4">
      <SegmentTemplate media="chunk-$Number$.m4s" initialization="init.mp4"/>
      <Representation id="video" bandwidth="1800000">
        <BaseURL>video/</BaseURL>
      </Representation>
    </AdaptationSet></Period></MPD>"""
    reps = parse_dash_representations("https://cdn.example/live/manifest.mpd", manifest)

    assert len(reps) == 1
    assert reps[0].id == "video"
    assert reps[0].url is None



def test_dash_dynamic_mpd_preserves_declared_live_window_metadata() -> None:
    manifest = """<MPD type="dynamic"
      availabilityStartTime="2026-11-05T10:00:00Z"
      timeShiftBufferDepth="PT30M"
      minimumUpdatePeriod="PT5S"
      suggestedPresentationDelay="PT12S">
      <Period><AdaptationSet mimeType="video/mp4">
        <Representation id="live" bandwidth="1800000">
          <SegmentTemplate timescale="1" media="chunk-$Number$.m4s" initialization="init.mp4">
            <SegmentTimeline><S t="0" d="5" r="-1"/></SegmentTimeline>
          </SegmentTemplate>
        </Representation>
      </AdaptationSet></Period>
    </MPD>"""
    reps = parse_dash_representations("https://cdn.example/live/manifest.mpd", manifest)

    assert len(reps) == 1
    assert reps[0].mpd_type == "dynamic"
    assert reps[0].availability_start_time == "2026-11-05T10:00:00Z"
    assert reps[0].time_shift_buffer_depth == "PT30M"
    assert reps[0].minimum_update_period == "PT5S"
    assert reps[0].suggested_presentation_delay == "PT12S"
    assert reps[0].url is None


def test_dash_static_mpd_uses_static_defaults_for_live_window_metadata() -> None:
    reps = parse_dash_representations(
        "https://cdn.example/movie.mpd",
        "<MPD><Period><AdaptationSet><Representation id='static'/></AdaptationSet></Period></MPD>",
    )

    assert reps[0].mpd_type == "static"
    assert reps[0].availability_start_time is None
    assert reps[0].time_shift_buffer_depth is None


def test_dash_rejects_unknown_mpd_type() -> None:
    with pytest.raises(ValueError, match="MPD type"):
        parse_dash_representations(
            "https://cdn.example/live.mpd",
            "<MPD type='archive'><Period/></MPD>",
        )



def test_dash_period_inherited_segment_template_suppresses_child_baseurls() -> None:
    manifest = """<MPD><Period>
      <SegmentTemplate media="period-$Number$.m4s" initialization="period-init.mp4"/>
      <AdaptationSet mimeType="video/mp4">
        <Representation id="video" bandwidth="1500000"><BaseURL>video/</BaseURL></Representation>
      </AdaptationSet>
    </Period></MPD>"""
    reps = parse_dash_representations("https://cdn.example/live/manifest.mpd", manifest)

    assert len(reps) == 1
    assert reps[0].id == "video"
    assert reps[0].url is None


def test_dash_segment_addressing_does_not_leak_between_sibling_adaptations() -> None:
    manifest = """<MPD><Period>
      <AdaptationSet mimeType="video/mp4">
        <SegmentTemplate media="video-$Number$.m4s" initialization="video-init.mp4"/>
        <Representation id="segmented" bandwidth="1500000"><BaseURL>video/</BaseURL></Representation>
      </AdaptationSet>
      <AdaptationSet mimeType="audio/mp4">
        <Representation id="direct-audio" bandwidth="128000"><BaseURL>audio.m4a</BaseURL></Representation>
      </AdaptationSet>
    </Period></MPD>"""
    reps = parse_dash_representations("https://cdn.example/live/manifest.mpd", manifest)

    assert [item.id for item in reps] == ["segmented", "direct-audio"]
    assert reps[0].url is None
    assert reps[1].url == "https://cdn.example/live/audio.m4a"


def test_format_language_name_preserves_unknown_tags():
    from mediagrab.capture import format_language_name

    assert format_language_name("en") == "English (en)"
    assert format_language_name("bn-BD") == "Bengali (bn-BD)"
    assert format_language_name("zh-Hant") == "Chinese (zh-Hant)"
    assert format_language_name(None) is None


def test_dash_adaptation_language_is_preserved():
    manifest = """<MPD><Period><AdaptationSet mimeType="text/vtt" lang="en">
      <Representation id="captions" bandwidth="1200"><BaseURL>captions/en.vtt</BaseURL></Representation>
    </AdaptationSet></Period></MPD>"""
    reps = parse_dash_representations("https://cdn.example/movie.mpd", manifest)
    assert len(reps) == 1
    assert reps[0].language == "en"


@pytest.mark.parametrize(
    ("duration", "expected"),
    [
        ("PT2H3M4.5S", 7384.5),
        ("P1DT2H", 93600.0),
        ("PT90S", 90.0),
        ("P0D", None),
        ("not-a-duration", None),
        (None, None),
    ],
)
def test_dash_static_duration_and_size_estimates(duration, expected) -> None:
    manifest = (
        f'<MPD type="static" mediaPresentationDuration="{duration or ""}"><Period>'
        '<AdaptationSet mimeType="video/mp4"><Representation id="v" bandwidth="2000000"/>'
        '</AdaptationSet><AdaptationSet mimeType="audio/mp4">'
        '<Representation id="a" bandwidth="128000"/></AdaptationSet></Period></MPD>'
    )
    reps = parse_dash_representations("https://cdn.example/movie.mpd", manifest)
    assert len(reps) == 2
    assert reps[0].duration_seconds == expected
    assert reps[0].estimated_size_bytes == (round(2_000_000 * expected / 8) if expected else None)
    assert reps[1].estimated_size_bytes == (round(128_000 * expected / 8) if expected else None)


def test_dash_dynamic_duration_never_becomes_finite_size_estimate() -> None:
    manifest = '''<MPD type="dynamic" mediaPresentationDuration="PT2H">
      <Period><AdaptationSet mimeType="video/mp4">
        <Representation id="live" bandwidth="2000000"/>
      </AdaptationSet></Period></MPD>'''
    rep = parse_dash_representations("https://cdn.example/live.mpd", manifest)[0]
    assert rep.duration_seconds is None
    assert rep.estimated_size_bytes is None


def test_dash_inspection_formats_static_representation_estimates(monkeypatch):
    from mediagrab.media_inspector import inspect_manifest, format_inspection, format_dash_representation_label
    mpd = b'''<MPD type="static" mediaPresentationDuration="PT1H">
      <Period><AdaptationSet mimeType="video/mp4">
        <Representation id="720" bandwidth="2000000" width="1280" height="720"/>
      </AdaptationSet><AdaptationSet mimeType="audio/mp4">
        <Representation id="audio" bandwidth="128000"/>
      </AdaptationSet></Period></MPD>'''
    class Response:
        headers = {"Content-Type": "application/dash+xml"}
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def geturl(self): return "https://cdn.example/movie.mpd"
        def read(self, _limit): return mpd
    monkeypatch.setattr("mediagrab.media_inspector.urlopen", lambda *_args, **_kwargs: Response())
    result = inspect_manifest("https://cdn.example/movie.mpd")
    assert [item.estimated_size_bytes for item in result.representations] == [900_000_000, 57_600_000]
    assert "~858.3 MiB" in format_dash_representation_label(result.representations[0])
    assert "~858.3 MiB" in format_inspection(result)


def test_dash_inspection_keeps_dynamic_size_unknown(monkeypatch):
    mpd = b'''<MPD type="dynamic" mediaPresentationDuration="PT1H">
      <Period><AdaptationSet mimeType="video/mp4">
        <Representation id="live" bandwidth="2000000"/>
      </AdaptationSet></Period></MPD>'''
    class Response:
        headers = {"Content-Type": "application/dash+xml"}
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def geturl(self): return "https://cdn.example/live.mpd"
        def read(self, _limit): return mpd
    monkeypatch.setattr("mediagrab.media_inspector.urlopen", lambda *_args, **_kwargs: Response())
    from mediagrab.media_inspector import inspect_manifest
    result = inspect_manifest("https://cdn.example/live.mpd")
    assert result.representations[0].estimated_size_bytes is None


def test_dash_multi_period_manifest_does_not_apply_full_duration_to_each_period():
    manifest = '''<MPD type="static" mediaPresentationDuration="PT2H">
      <Period><AdaptationSet mimeType="video/mp4">
        <Representation id="part-one" bandwidth="2000000"/>
      </AdaptationSet></Period>
      <Period><AdaptationSet mimeType="video/mp4">
        <Representation id="part-two" bandwidth="2000000"/>
      </AdaptationSet></Period>
    </MPD>'''
    reps = parse_dash_representations("https://cdn.example/movie.mpd", manifest)
    assert len(reps) == 2
    assert all(item.duration_seconds is None for item in reps)
    assert all(item.estimated_size_bytes is None for item in reps)
