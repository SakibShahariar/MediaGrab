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
- The initial audit found no general browser-origin request-context handoff. This is now partly closed: sanitized page Referer is carried through manifest inspection, FFmpeg inputs, and direct HTTP requests. Browser cookies and arbitrary request headers remain intentionally excluded, so authenticated-session-only sources can still behave differently from Clint Gecko.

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

The manifest-choice UI displays the resulting segment count, duration, and exact/estimated size. These bounded segment requests happen during manifest inspection, not as a post-selection transfer check. Browser-side HLS manifest expansion and native manifest inspection now send a sanitized source-page Referer to the root playlist, nested playlists and bounded segment-size requests; when a source is found inside an iframe, the iframe's own page URL is preferred over the top-level watch page. Query strings and fragments are removed, and self-referrers and HTTPS-to-HTTP downgrade referrers are suppressed. Browser cookies remain omitted. The selected FFmpeg transfer now inherits the sanitized Referer on each FFmpeg input, and direct HTTP transfers attach it to HEAD, range-probe, and body requests. The shared sanitizer strips query strings and fragments, rejects credentials, suppresses self-referrers and HTTPS-to-HTTP downgrades, and never forwards cookies or arbitrary browser headers.

### Regression coverage and CI

New tests cover:
- Media URLs hidden in inline scripts and JSON/data attributes.
- JW Player, Video.js, and Plyr-style source/track lists.
- Subtitle language/label extraction.
- Open Shadow DOM and all-frame execution.
- Standalone VOD HLS segment count, duration, sampled size, and byte-range exact size.
- Live playlist window counts without reporting a false total.

CI for the latest standalone-audio implementation initially exposed a malformed newline escape in its new test fixture (the rest of the Python suite and FFmpeg integration passed); the fixture has been corrected and the rerun is pending. The browser scripts are still required to remain byte-identical.

## 4. Additional reference: Getter (Boostryx/getter)

Repository: https://github.com/Boostryx/getter

Getter is an Android/Kotlin application, so its UI and platform APIs are not portable to MediaGrab. Its media-capture and HLS behavior is nevertheless a useful independent reference. The repository is GPL-3.0; this work records behavioral findings and does not copy its implementation.

Inspected source:
- `app/src/main/java/com/getter/media/MediaSniffer.kt`
- `app/src/main/assets/scripts/media_sniffer.js`
- `app/src/main/java/com/getter/media/HlsPlaylist.kt`
- `app/src/main/java/com/getter/media/MediaExtractor.kt`
- `app/src/main/java/com/getter/media/MediaDownloader.kt`
- `app/src/main/java/com/getter/media/HlsResumeCheck.kt`
- `app/src/main/java/com/getter/media/LiveRecorder.kt`
- `app/src/main/java/com/getter/media/MediaHttp.kt`

### Player-aware capture

Getter's page-world sniffer observes fetch and XHR responses, recognizes manifests by content type or response bytes even when their URL has no `.m3u8`/ `.mpd` suffix, observes HTML media elements and subtitle tracks, and detects blob/MediaSource playback as evidence that a player exists.

Its HLS.js integration is the most relevant finding:
- Hooks the HLS.js `trigger` event path.
- Reads manifest levels, audio tracks, subtitle tracks, group IDs, language, default/autoselect state, codecs, resolution and bandwidth from player events.
- Reconstructs a synthetic master playlist that preserves the relationship between each video level and its declared audio/subtitle groups.
- Uses a helper HLS instance to load otherwise-unrequested quality and audio playlists, within explicit time and count bounds.
- Captures loaded VOD media-playlist text from player events, rather than assuming every observed network URL represents an independent quality.

MediaGrab now also performs bounded, read-only HLS.js instance discovery in the page's main world in both Firefox and Chromium. When a scan finds an exposed HLS.js instance, it subscribes once per instance to manifest, level, audio-track, and subtitle-track lifecycle events. Those callbacks dispatch a narrowly named DOM event; the isolated-world observer converts it into a debounced page-change signal, and the popup rescans the live player metadata. The scan returns only validated media URLs and bounded rendition metadata (quality, bandwidth, codecs, group IDs, language, labels, channels, and default/autoselect flags). It does not patch Hls.prototype, collect cookies, or copy arbitrary request headers.

The event subscription is currently installed when the popup/sidebar scan reaches the page. Continuous background network observation remains active independently, so newly requested resources after a server switch can still be captured while the popup is closed.

The background now keeps a bounded, short-lived request lifecycle map keyed by request ID. Recognizable media/download URLs can appear provisionally at request start, response headers promote them and enrich them with MIME/filename/size metadata, successful completion settles the provisional state, and redirects or failures remove only their own unconfirmed candidates. Request duration, tab/frame/parent-frame identity, and initiator are retained where the browser exposes them. The implementation deliberately does not read request headers, cookies, response bodies, or authentication material. Manifest contents are fetched separately through the bounded, credential-omitting manifest probe.

### HLS track selection and download behavior

Getter models HLS master variants and renditions explicitly:
- Video variants retain bandwidth, average bandwidth, resolution, frame rate, codecs and audio-group identity.
- Audio renditions retain group ID, name, language, URI, default state and channel metadata.
- Audio selection is resolved against the variant's referenced group, not by pairing URLs that merely appeared on the same page.
- It exposes standalone audio choices and handles the case where the default audio is multiplexed into the video variant.
- It probes a selected high-bandwidth media playlist for duration/live status and detects DRM before offering a normal download.
- Where bandwidth metadata is clearly unreliable, it can measure variant and separate-audio resources to estimate actual bitrate.

MediaGrab expands master playlist audio groups and pairs compatible renditions with variants. It classifies codec-declared audio-only variants separately (audio codec present, no video codec or resolution), routes HLS audio renditions through the audio-only FFmpeg path, distinguishes in-band audio renditions (no URI) from external playlists, exposes the embedded track label, and carries nested-master audio/subtitle groups through bounded recursive expansion. Automated fixtures cover in-band defaults, external language choices, audio-only variants, nested groups, and subtitle formats. The remaining parity gate is real-site validation in Firefox and Chromium. Standalone-playlist work must remain conservative: `.m4s`/generic `.mp4` suffixes alone cannot distinguish audio from video CMAF.

### Resume, live recording and request context

Getter's HLS downloader persists individual segment files and an assembled-state record, retries segment transfers, downloads multiple tracks concurrently, and checks a stream fingerprint before reusing partial segments. Its fingerprint deliberately ignores signed URL changes and instead compares segment count, durations, byte ranges, discontinuities, init-section presence and container type. This is a useful model for MediaGrab's future segment-aware recovery; MediaGrab currently delegates HLS transfer to FFmpeg and does not have equivalent per-segment recovery.

Getter's live recorder separately follows changing media playlists, uses media sequence numbers to identify new pieces, persists recording sections, handles temporary network loss, and stops when a live playlist no longer advances. This is more than simply retrying a failed VOD download.

Getter's request session carries Referer, User-Agent, selected extra headers and optional cookies. Browser-cookie use can be disabled for incognito and is gated by its cookie preference. MediaGrab should not copy this policy blindly: any authenticated-session handoff needs an explicit user-visible permission, strict origin scoping, private-window isolation and a clear retention policy.

The browser scanner reads bounded metadata from explicitly exposed hls.js instances: level URLs, dimensions, bitrate, codecs, frame rate, representation IDs, audio/subtitle group IDs, and track language/name/default/autoselect/channel/codec fields. When a usable master playlist is unavailable, it builds an in-memory master from those exact group relationships and sends it through the existing HLS parser/variant pipeline. A fetched master remains authoritative. It subscribes to public lifecycle events on discovered instances, but does not monkey-patch Hls.prototype or capture instances hidden inside private closures. It does not collect request headers. Chromium inspects exposed instances in MAIN world; Firefox uses its wrapped page-object access.

### Practical implementation priorities for MediaGrab

1. Broader hls.js player discovery for nonstandard wrappers and instances hidden behind private closures; current event subscriptions attach only to safely exposed instances.
2. Codec/container-aware classification for standalone audio/video playlists; never infer audio/video from ambiguous CMAF suffixes.
3. Stronger HLS resume/recovery design, initially around persisted FFmpeg state and verified partial outputs; only consider a segment engine if it can be integrated safely with current queue/service lifecycle.
4. Dedicated live-stream support with an explicit recording workflow, rather than presenting a moving live window as a completed VOD.
5. Preserve the credential-free request-context policy. Any authenticated browser-session support requires explicit user-visible permission, strict origin scoping, private-window isolation, and a clear retention policy.

## 5. Remaining gaps

1. **Request context:** A sanitized source-page Referer is now propagated to HLS/DASH manifest inspection, nested playlists, bounded size requests, FFmpeg inputs, and direct HTTP HEAD/range/body requests. Query strings and fragments are stripped; self-referrers, embedded credentials, and HTTPS-to-HTTP downgrade referrers are suppressed. MediaGrab does not collect browser cookies, authorization headers, or arbitrary request headers. Any authenticated-session handoff would need a separate explicit privacy/security design.
2. **Player coverage:** The scanner supports common player APIs and embedded URL patterns, not every proprietary player or obfuscated configuration scheme.
3. **Closed/opaque sources:** Closed Shadow DOM, blob/MediaSource URLs, DRM, and inaccessible frames may remain unavailable.
4. **Live HLS:** Segment count is a snapshot of the current playlist window, not a total file count or final size.
5. **Live third-party URL verification:** The signed `totallyacdn.app` manifest supplied in the conversation could not be fetched from the research environment. The new tests use controlled local HLS fixtures; they prove parser behavior, not that this specific signed URL is currently valid or that its CDN accepts MediaGrab's request context.

## 5.1 Live player/server changes: ClintGecko's actual observation model

The source review of ClintGecko's built-in WebExtension (app/src/main/assets/clint-ext/background.js) shows why a one-time server-selector crawl is not equivalent:

- Its content-script bundle is registered at document_start with allFrames enabled. This lets the page-side detector run inside newly navigated player iframes, not only in the top document.
- Its background observer listens to webRequest.onSendHeaders for GET requests across media, XHR/fetch, other, object, object_subrequest, and sub-frame request types. It records the request URL and safe request metadata before the response arrives.
- For non-direct candidates it keeps a bounded pending-request map and settles observations from response headers/completion, rejecting non-success, tiny, segment, and non-media responses.
- The native bridge maps WebExtension tab IDs back to the browser view and forwards both network observations and page-discovered media candidates to ClintWebViewClient.
- MediaCaptureDetector.onRequestObserved handles network-derived URLs; onPageMediaFound handles page/player-derived candidates. Both feed the same per-tab media store.

The key behavior is continuous observation across frames and page/player source discovery. It is not a generic "click every server button" crawler. ClintGecko's own privacy description also says it inspects page content (including media players, links, and player settings) alongside network requests.

### MediaGrab gap and correction

Before this update, MediaGrab primarily used a popup-triggered scan plus a background onHeadersReceived observer limited to media, xmlhttprequest, and other. It had no persistent content script to notice a player source mutation after the popup scan, and did not include sub-frame responses in the network observer.

The current implementation adds a passive content script in every HTTP(S) frame at document start. It observes video/audio/source/track elements, player configuration attributes, inline player configuration, resource timing entries, and DOM/source mutations. New candidates are sent to the background with their frame and source-page identity; the background validates HTTP(S) URLs and stores them in the existing per-tab candidate store. The popup/sidebar's existing session-storage change listener then schedules a refresh. The response observer also includes sub-frame requests.

This is a clean-room behavior implementation; no ClintGecko source code is copied. The content observer does not click server controls, alter playback, or forward cookies/authorization headers. It only reports media URLs and lightweight labels/language metadata.

## 6. Alternate video-server discovery

The browser extension's explicit same-origin crawl now also recognizes alternate server/embed targets exposed by player iframes and server-like buttons/tabs. It reads common URL-bearing attributes and quoted URLs in inline click handlers without invoking those handlers or changing the active player. These targets are carried as explicit server-page entries so the crawler can distinguish them from ordinary navigation links.

An explicitly identified server/embed page may be on another public HTTP(S) origin. After that transition, ordinary links discovered on the server page remain restricted to that page's own origin; unrelated external links are not followed. The crawl retains its existing page/depth limits, per-page timeout and response-size bounds, omits cookies, and skips inaccessible or unsupported pages. Media candidates retain the page URL and title from which they were found, allowing the user to distinguish resources discovered through different server pages.

This is a bounded discovery pass, not a universal server-switch interpreter. Sites that construct server URLs only after API calls, require a user gesture, or hide their choices inside inaccessible/closed player contexts may still need dedicated site/player support. The extension never clicks server controls or changes playback automatically.

## 7. Interpretation of a direct `video_1080p.m3u8` URL

A URL whose path ends in `video_1080p.m3u8` looks like a single video rendition/media playlist rather than the top-level master playlist, but the path name alone cannot prove its contents.

If it is a media playlist, its segment entries are pieces of one stream, not independent video-quality choices. Clint Gecko also treats them as one stream and uses their metadata for segment count and size estimation. Other qualities, alternate audio, and subtitles are normally declared by a master playlist or exposed separately in the original player page/configuration.

To discover all qualities/tracks, the original watch/player page or the master playlist is more informative than a leaf `video_1080p.m3u8` URL.

---

**Release policy:** Accumulate compatible development changes under the current version. The current project version is **0.1.66**; use **0.1.67** as the next patch release when this batch is ready to ship. Do not bump the version for every intermediate commit.


### HLS bitrate estimate refinement

MediaGrab now preserves peak `BANDWIDTH` separately from `AVERAGE-BANDWIDTH` in each HLS variant. Peak bitrate remains available for stream metadata; duration-based size fallback prefers average bitrate when reliable segment measurements are unavailable. Exact byte-range totals and per-quality segment sampling remain higher-confidence sources. The Chromium and Firefox player scanners also retain hls.js `averageBitrate` values and carry them through candidate normalization and synthetic-master generation, so the browser fallback does not discard player-supplied average rates.


### HLS segment observation path correction

A follow-up audit found that the browser size aggregator accepted observed segment samples, but the background response handler deliberately nulled every `Media segment` size and the popup filtered segment records before building its observation set. That meant the segment-sampling estimator had no real browser response sizes to consume. Chromium and Firefox now store complete HTTP 200 segment `Content-Length` observations in a separate bounded (512-entry), 30-minute session-only store, scoped to the tab. Partial HTTP 206 responses are excluded because the recorded content-range total is not the selected segment length. The popup passes those samples to the HLS size aggregator but never renders them as independent download candidates. Samples are cleared on navigation, tab close, and removal of optional host permissions. No follow-up requests or request-header/cookie capture are introduced.
