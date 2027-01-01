# Browser media-capture comparison: MediaGrab and Clint Gecko

**Research date:** 2027-01-01  
**Reference project:** [Clint Gecko](https://github.com/jhaiian/ClintGecko)  
**Purpose:** Explain why a stream visible to Clint Gecko can be missed or shown with incomplete metadata in MediaGrab, and record the implementation work and remaining gaps. This is a source-code comparison, not a claim that every third-party stream is supported.

## Executive summary

Clint Gecko's media capture is more than a network-request detector. It combines:

1. A page-context scanner that searches media elements, links, data attributes, inline scripts/JSON, open Shadow DOM, and common player APIs.
2. Network observation for media requests and response types.
3. Manifest parsing that expands HLS master playlists into quality/audio/subtitle choices.
4. A second HLS media-playlist pass that counts segments, reads byte ranges and initialization segments, estimates VOD size from a bounded sample, and preserves request context for later fetches.

MediaGrab already parsed HLS master variants and alternate renditions, but its page scanner was narrower. A standalone HLS media playlist was also presented as a generic video choice without the segment count/duration/size enrichment Clint shows. The changes below close part of that gap.

## 1. Clint Gecko: observed implementation

### Page scanner

Source: [media_scanner.js](https://github.com/jhaiian/ClintGecko/blob/5f532a931d55330e673fb2f807ec364510cd255d/app/src/main/assets/JavaScript/media_scanner.js)

The scanner runs in page context and collects up to 120 candidates. It:

- Reads video/audio elements, source elements, subtitle/caption tracks, links, metadata tags, embeds, and object parameters.
- Searches player-related data attributes such as `data-sources`, `data-hls`, `data-video`, `data-file`, and `data-stream`.
- Searches inline JavaScript/JSON text with a 4 MiB scan budget and decodes common escaped URL forms.
- Checks open Shadow DOM roots.
- Queries common player APIs: JW Player playlists, Video.js current/options sources, and a Plyr-style `window.player.source` object.
- Sends the frame URL and browser User-Agent along with the discovered candidate URLs.
- Watches DOM mutations and rescans after player elements are inserted or changed.

This is why a player can expose alternate qualities, audio tracks, or subtitle URLs even when those resources have not yet been requested by the currently playing rendition.

### HLS manifest and segment handling

Sources:
- [MediaCaptureDetector.kt](https://github.com/jhaiian/ClintGecko/blob/5f532a931d55330e673fb2f807ec364510cd255d/app/src/main/java/com/jhaiian/clint/mediacapture/MediaCaptureDetector.kt)
- [HlsPlaylistFetcher.kt](https://github.com/jhaiian/ClintGecko/blob/5f532a931d55330e673fb2f807ec364510cd255d/app/src/main/java/com/jhaiian/clint/mediacapture/download/HlsPlaylistFetcher.kt)
- [HlsSegmentEstimator.kt](https://github.com/jhaiian/ClintGecko/blob/5f532a931d55330e673fb2f807ec364510cd255d/app/src/main/java/com/jhaiian/clint/mediacapture/HlsSegmentEstimator.kt)

The detector fetches manifests using the page URL and browser request context. It first attempts a bounded ranged manifest request and falls back to a normal request. The HLS playlist fetcher resolves relative segment URLs and parses:

- `EXT-X-MEDIA-SEQUENCE`, `EXT-X-TARGETDURATION`, and `EXT-X-ENDLIST`;
- `EXTINF` durations;
- `EXT-X-MAP` initialization segments;
- `EXT-X-BYTERANGE` byte ranges;
- `EXT-X-KEY` encryption metadata and sequence-derived IVs;
- segment URLs and sequence numbers.

The estimator reports segment count and uses byte-range lengths when available. Otherwise, it samples at most three segment objects with HEAD requests, then estimates the total from their average. A duration × bandwidth estimate is the fallback when both are known. Live playlists are not treated as complete VOD files.

Clint also has a request-context layer that supplies Referer, User-Agent, and applicable profile cookies to manifest, key, and segment requests. Its privacy policy describes reading player configuration and checking media links as part of Media Capture.

## 2. MediaGrab before this work

Relevant files:
- `browser-extension/firefox/popup.js`
- `browser-extension/chromium/popup.js`
- `app/mediagrab/media_inspector.py`
- `app/mediagrab/main.py`
- `docs/support-matrix.md`

MediaGrab already supported HLS master-playlist parsing, quality variants, external audio/subtitle renditions, and FFmpeg-based stream capture. However:

- The current-tab scanner mainly relied on resource timing and visible DOM resources. It did not comprehensively inspect inline scripts, embedded player configuration, common player APIs, or all accessible frames.
- A direct media playlist was recognized as a video stream, but the direct-playlist choice did not carry the same segment-count, complete-duration, or sampled-size summary as a leaf variant expanded from a master playlist.
- The browser handoff did not transfer cookies or arbitrary request headers. Background observation reads response Content-Type only; it does not collect request headers or response bodies.
- Desktop manifest inspection and FFmpeg input creation did not have a general browser-origin request-context handoff. A CDN that requires a browser Referer or session cookie can therefore behave differently from Clint Gecko.

## 3. Changes implemented on MediaGrab main

### Expanded page discovery

Both Firefox and Chromium popup scripts now share byte-identical scanning logic that:

- Runs in every accessible frame.
- Scans inline JavaScript/JSON and selected media-related data attributes.
- Recognizes common JW Player, Video.js, and Plyr-style source/track objects.
- Scans open Shadow DOM roots.
- Retains labels and subtitle language metadata where available.
- Uses bounded work limits: a 4 MiB inline-script budget, at most 500 data-attribute elements per root, at most 200 open shadow roots, and a bounded search of DOM hosts.
- Merges later player labels/language into an already-discovered candidate instead of discarding the richer metadata.
- Reads page-created player globals without changing the ordinary DOM scanner's execution world: Firefox uses its content-script `wrappedJSObject` access; Chromium performs a bounded read-only player-API scan in the `MAIN` world and returns only candidate records. The Chromium page-world code has no extension API access and all returned URLs still pass the normal candidate validation path.

Browser extension source remains byte-identical between Firefox and Chromium.

### Standalone HLS playlist enrichment

`media_inspector.py` now inspects standalone VOD media playlists for:

- Media segment count, including an initialization segment when declared.
- Complete VOD duration from `EXTINF` entries plus `EXT-X-ENDLIST`.
- Exact size from complete byte-range declarations.
- Otherwise, a size estimate from at most three distinct segment objects.
- No fabricated total duration or size for a live playlist; only the moving-window segment count is exposed.

The manifest-choice UI displays the resulting segment count, duration, and exact/estimated size. These bounded segment requests happen during manifest inspection, not as a post-selection transfer check. Browser-side HLS manifest expansion and native manifest inspection now send a sanitized source-page Referer to the root playlist, nested playlists and bounded segment-size requests; when a source is found inside an iframe, the iframe's own page URL is preferred over the top-level watch page. Query strings and fragments are removed, and self-referrers and HTTPS-to-HTTP downgrade referrers are suppressed. Browser cookies remain omitted. The selected FFmpeg transfer does not yet inherit this page Referer.

### Regression coverage and CI

New tests cover:
- Media URLs hidden in inline scripts and JSON/data attributes.
- JW Player, Video.js, and Plyr-style source/track lists.
- Subtitle language/label extraction.
- Open Shadow DOM and all-frame execution.
- Standalone VOD HLS segment count, duration, sampled size, and byte-range exact size.
- Live playlist window counts without reporting a false total.

The latest verified GitHub CI run for the implementation passed Python 3.11–3.14, GTK process lifecycle integration, and FFmpeg stream integration. Fedora RPM build/install/service smoke-test also passed on the preceding completed run. The browser scripts are still required to remain byte-identical.

## 4. Remaining gaps

1. **Request context:** The browser handoff now carries a sanitized page Referer into native HLS manifest inspection, including nested playlists and bounded size requests. FFmpeg transfer still does not inherit it. MediaGrab does not collect browser cookies, authorization headers, or arbitrary request headers. Do not silently add cookie collection; this needs an explicit privacy/security design.
2. **Player coverage:** The scanner supports common player APIs and embedded URL patterns, not every proprietary player or obfuscated configuration scheme.
3. **Closed/opaque sources:** Closed Shadow DOM, blob/MediaSource URLs, DRM, and inaccessible frames may remain unavailable.
4. **Live HLS:** Segment count is a snapshot of the current playlist window, not a total file count or final size.
5. **Live third-party URL verification:** The signed `totallyacdn.app` manifest supplied in the conversation could not be fetched from the research environment. The new tests use controlled local HLS fixtures; they prove parser behavior, not that this specific signed URL is currently valid or that its CDN accepts MediaGrab's request context.

## 5. Interpretation of a direct `video_1080p.m3u8` URL

A URL whose path ends in `video_1080p.m3u8` looks like a single video rendition/media playlist rather than the top-level master playlist, but the path name alone cannot prove its contents.

If it is a media playlist, its segment entries are pieces of one stream, not independent video-quality choices. Clint Gecko also treats them as one stream and uses their metadata for segment count and size estimation. Other qualities, alternate audio, and subtitles are normally declared by a master playlist or exposed separately in the original player page/configuration.

To discover all qualities/tracks, the original watch/player page or the master playlist is more informative than a leaf `video_1080p.m3u8` URL.

---

**Release policy:** These changes are accumulated under the existing development version. Do not bump the release metadata per commit. When the current compatible work is ready to ship, use **0.1.51** as the next patch release rather than jumping directly to 0.2.0.
