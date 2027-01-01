# ClintGecko implementation study: stream estimation and download lifecycle

**Reference inspected:** `jhaiian/ClintGecko`, commit `40b643fee066c0d6558b2c562a99ba5b9802304c` (source snapshot reviewed 2027-01-01).

This is an implementation study, not a claim that every behavior in ClintGecko is universally better. It records concrete mechanisms, identifies limitations, and maps them to MediaGrab's architecture. No code is copied from ClintGecko.

## 1. HLS estimation and inspection

### Observed in ClintGecko

- Parses master variants and their bandwidth/resolution metadata.
- Resolves media playlists and segment URLs.
- For ordinary segment objects, probes up to three URLs using HTTP HEAD, with a one-byte ranged GET fallback when HEAD does not provide a useful Content-Length.
- For byte-range playlists, uses declared byte-range lengths.
- Falls back to duration multiplied by bitrate divided by eight when direct size information is unavailable.
- Handles separate audio and subtitle renditions as distinct tracks.
- Treats live playlists differently from completed VOD playlists.

### Limitations identified

- Three samples can be unrepresentative on variable-bitrate content, especially when a long video contains intros, credits, scene changes, or changing complexity.
- A small sample is not necessarily distributed across the full playlist.
- A plain average of segment sizes is misleading when segment durations differ.
- HEAD is not consistently supported and Content-Length may be absent or refer to a backing resource rather than the selected byte ranges.
- A bandwidth estimate is metadata-based, not an exact output-size measurement.

### MediaGrab status and decisions

MediaGrab improves on the three-sample approach: it samples up to twelve evenly distributed segments, weights bytes by actual EXTINF duration, counts fMP4 initialization data separately, and requires at least half of the selected probes to succeed. It preserves separate per-variant samples and does not run post-selection probes.

**HLS probe safety (0.1.64):** Segment samples are accepted only when a one-byte Range request receives HTTP 206 and a matching `Content-Range: bytes 0-0/<total>` response. A server that ignores Range or returns only HEAD `Content-Length` contributes no sample. This avoids CDN metadata that is stale or identical across quality variants. When video samples are unavailable, a master variant may fall back to its own declared average/peak bandwidth and completed duration; separate audio remains unknown unless its own segment samples or playlist byte ranges are usable. These fallback values remain approximate. An `EXT-X-MAP` byte-range is counted as the selected initialization data when ordinary media segments are sampled; its shared backing-object length is never substituted, and a malformed map range stays unknown. The HLS master expansion preserves separate Variant Stream entries even when they reuse the same video playlist URI but declare different AUDIO or SUBTITLES groups. Shared video playlists are fetched once per inspection, while each language combination remains a distinct choice. Nested masters are expanded to a deeper bounded level and parent audio/subtitle group associations are inherited where child variants omit them. Audio rendition rows carry their own measured/estimated size, and each video quality is offered with every compatible external audio language instead of silently selecting only DEFAULT. Subtitle renditions are presented as WebVTT, with a `.vtt` output suffix. If the rendition URI points directly to a text file whose path misleadingly ends in `.srt`, the declared HLS subtitle format wins: MediaGrab keeps the HTTP download engine but forces the review/retry/output filename format to `.vtt`. The bandwidth fallback also follows RFC 8216 §4.3.4.2: `BANDWIDTH` and `AVERAGE-BANDWIDTH` describe the aggregate playable Variant Stream, including associated audio renditions. MediaGrab therefore does not add a separately estimated audio playlist again when the video estimate came from this aggregate fallback; it does add selected audio when the video size came from video-playlist segment measurements.

**Implemented in 0.1.55:** When a playlist selects byte ranges from a shared resource, the exact estimate is the sum of the selected ranges (including a declared initialization range). A whole-resource Content-Length must not override that total. This prevents unrelated bytes in the backing MP4 from inflating the estimate.

## 1.1 Explicit mirror failover for FFmpeg streams

MediaGrab now maps FFmpeg's explicit HTTP source diagnostics into the existing mirror-failover contract:

- HTTP 401/403 and 404/410 are source-specific failures. They raise `DownloadSourceError`, so the GTK lifecycle can advance to the next URL only when the user configured a finite mirror list.
- HTTP 429/5xx and network failures remain ordinary `DownloadError` failures. FFmpeg already has bounded reconnect handling for network errors and 429/5xx; immediately switching mirrors can worsen rate limiting and obscure transient outages.
- Invalid manifests, unsupported media data, and container/muxer failures never trigger mirror failover.
- No mirrors are discovered automatically, and no cookies or authorization headers are copied across origins. A fallback is limited to a URL explicitly supplied by the user.

## 2. DASH estimation

### Observed in ClintGecko

- Parses MPD representations and their bandwidth, dimensions, and media kind.
- Its manual-download planning uses duration and representation bandwidth to estimate output size.
- Accounts for separate audio and video tracks in the selected combination.
- This is primarily a metadata estimate; it should not be confused with exact segment accounting.

### MediaGrab status and decision

MediaGrab parses representation IDs, bandwidth, dimensions, MIME types, codecs, language, explicit BaseURL values, and dynamic-MPD timing metadata. It deliberately avoids fabricating a direct media URL for SegmentTemplate/SegmentList resources.

**Implemented in 0.1.56–0.1.57:** For a single-period static MPD with a valid ISO-8601 `mediaPresentationDuration`, MediaGrab now exposes a per-representation approximate size using declared bandwidth × duration ÷ 8. Audio representations are estimated independently so the planner can account for a selected audio track without silently adding every audio rendition. Dynamic MPDs and multi-period static MPDs remain unknown rather than receiving a misleading finite estimate. This remains metadata-based, not exact segment accounting.

## 3. Request context and protected resources

### Observed in ClintGecko

Its stream request path carries User-Agent, Referer, cookies, and additional headers into manifest, key, and segment requests. This helps when a site requires the browser session context for individual resources, not just the manifest.

### MediaGrab status and decision

MediaGrab forwards a sanitized originating-page Referer through inspection and FFmpeg input requests, and preserves signed media URLs. It does not collect or transfer browser cookies or Authorization headers. Consequently, authenticated streams can remain unsupported even when their manifest is discoverable.

Do not silently imply that Referer support equals authenticated-session support. Any future credential-context feature needs explicit user consent, secure storage, redaction, origin scoping, and tests for redirects and cross-origin leakage. MediaGrab must not bypass DRM or access controls.

## 4. Segment recovery and playlist refresh

### Observed in ClintGecko

Its stream worker stores segment files independently, checks saved segments when a job resumes, refreshes playlists after failed segment passes, retries resolution with bounded backoff, and persists completed track-stage markers. Live capture also records seen segment URLs and saved segment state so new playlist windows can be appended without redownloading known segments.

### MediaGrab status and decision

MediaGrab currently delegates HLS/DASH transfer and remuxing to FFmpeg. Direct HTTP downloads support pause/resume, but FFmpeg-backed HLS/DASH transfers do not have equivalent segment-level resume. This is a real architectural gap, not something that can be fixed by changing the estimator.

A native segmented stream engine would need durable segment identity, playlist refresh semantics, encryption-key handling, atomic segment writes, cancellation, audio/video synchronization, container assembly, and recovery tests. Implement it as a separate transfer-engine project with explicit format/source capability gates; do not pretend FFmpeg's partial output is segment-resumable.

## 5. Retry and lifecycle behavior

### Observed in ClintGecko

- Distinguishes retryable and non-retryable failures.
- Uses bounded retry attempts and backoff for stream playlist/segment work.
- Preserves successful segments after a partial failure.
- Separates completion, pause/stop, cancellation, and failure paths.
- Uses persistent work state and stage markers to recover completed work.

### MediaGrab status and decision

MediaGrab already has a durable task ledger, queue recovery, retry handling, transfer-service ownership, and FFmpeg stderr diagnostics. The biggest remaining stream-specific difference is the absence of segment-level state and resumability for FFmpeg-backed HLS/DASH jobs.

Do not copy ClintGecko's retry counts blindly. Retry decisions must reflect MediaGrab's own HTTP failure categories, FFmpeg exit diagnostics, cancellation state, and whether the operation can resume safely.

## 6. Scenario matrix

| Scenario | ClintGecko mechanism | MediaGrab position |
|---|---|---|
| HLS master with multiple qualities | Per-variant playlist resolution and estimation | Per-variant playlist sampling; query-specific segment identities |
| Variable-bitrate HLS VOD | Up to three segment probes | Up to twelve distributed, duration-weighted samples |
| HLS byte ranges | Declared range lengths | Exact selected-range sum; 0.1.55 prevents whole-object length overriding it |
| fMP4 initialization | Includes initialization object in stream work | Initialization size counted separately |
| Separate audio | Track-aware combinations | External audio renditions can be selected as FFmpeg inputs |
| Live HLS | Polling and seen-segment persistence | FFmpeg live input; no total size claim |
| DASH static VOD | Duration × selected representation bandwidth | 0.1.56–0.1.57 per-representation estimates for single-period MPDs; multi-period remains unknown |
| DASH dynamic/live | Live MPD metadata and refresh | Dynamic metadata preserved; no fabricated finite total |
| Missing or untrusted segment length | Ranged GET fallback | Bounded Range GET; accept only HTTP 206 with a matching Content-Range denominator; never use HEAD Content-Length for HLS samples |
| Cookie-protected media | Carries browser cookies/additional headers | Cookies/Auth are not collected or transferred |
| Interrupted stream | Saved segment reuse and playlist refresh | FFmpeg-backed stream pause/resume not supported |
| Retry after segment failure | Bounded retry with retained segments | FFmpeg/task retry path; no segment-level retention |
| Final assembly | Track stages and output finalization | FFmpeg output finalization and diagnostics |

## 7. Source files reviewed

ClintGecko:
- `app/src/main/java/com/jhaiian/clint/mediacapture/HlsSegmentEstimator.kt`
- `app/src/main/java/com/jhaiian/clint/mediacapture/MediaCaptureDetector.kt`
- `app/src/main/java/com/jhaiian/clint/downloads/DownloadManualDialog.kt`
- `app/src/main/java/com/jhaiian/clint/downloads/DownloadLifecycle.kt`
- `app/src/main/java/com/jhaiian/clint/downloads/DownloadRetryPolicy.kt`
- `app/src/main/java/com/jhaiian/clint/downloads/DownloadPersistence.kt`
- `app/src/main/java/com/jhaiian/clint/mediacapture/download/StreamDownloadJob.kt`

MediaGrab:
- `app/mediagrab/media_inspector.py`
- `app/mediagrab/capture.py`
- `app/mediagrab/media_stream.py`
- `tests/test_media_inspector.py`
- `docs/support-matrix.md`

## 8. Follow-up implementation priorities

1. Design a native segmented HLS/DASH transfer engine with durable segment state and resume; keep FFmpeg as a fallback for unsupported manifests and containers.
2. Extend static DASH estimates to multi-period MPDs only when each period's effective duration and selected audio/video combination can be derived safely.
3. Improve authenticated request-context support only with a deliberate privacy/security design; Referer alone is not equivalent to cookies or Authorization.
4. Continue testing HLS size estimates against actual completed outputs across VBR, byte-range, fMP4, separate audio, and unusual CDN behavior.


## 7. Separate HLS audio rendition size accounting

MediaGrab now inspects a declared alternate audio rendition's own media playlist when it is selected by a video variant. For completed VOD playlists it uses the same exact-byte-range or distributed, duration-weighted sample estimator used for video playlists. The video row's combined estimate adds the selected audio estimate. If either component is unknown, the combined total remains unknown rather than presenting video-only bytes as the size of a muxed audio/video download. Subtitle tracks are not included in the media-size total. This remains an estimate unless every component is known exactly; it does not inspect the final FFmpeg output or perform a post-download size check.
