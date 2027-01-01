# MediaGrab Support Matrix

This matrix describes behavior implemented and covered by the repository's current tests. It is not a promise that every URL or streaming service is supported.

## Media input and transfer

| Input | Detection and inspection | Download behavior | Important limits |
|---|---|---|---|
| Direct HTTP(S) file | Classified from a recognized path extension or response MIME type. Unknown HTTP(S) URLs are still eligible for the generic direct-download path. | Native HTTP downloader; partial files, validator-aware range resume, pause, cancellation, safe output names, atomic finalization, configurable concurrency, optional ranged multi-connection transfers (1–16 connections), mirror failover URLs, an optional credential-free HTTP(S) proxy, and a global KB/s speed limit. | Resume depends on server range and validator behavior. Unknown URLs may not be downloadable files. The speed limit applies to direct transfers only; FFmpeg-backed streams are unthrottled. Multi-connection falls back to a single connection when the server ignores Range requests. |
| HLS master playlist | Parses declared variants, bandwidth, resolution, codecs, audio groups, subtitle groups, and external audio/subtitle renditions. Real-world master fixtures cover multiple variants and alternate audio/subtitle groups. | FFmpeg stream-copy to MKV. A selected HLS variant can be queued; the selected alternate audio playlist is size-estimated independently and included in the combined estimate when known; selected external audio/subtitle playlists can be passed as separate inputs. Standard AES-128 HLS encryption is handled by FFmpeg when the key is accessible. | Manifest declarations do not guarantee playability. Embedded/default tracks remain controlled by FFmpeg. No DRM bypass or authenticated-cookie transfer. Third-party origin compatibility still depends on the source. |
| HLS media playlist | Recognizes standalone media playlists and reports the segment count, complete VOD duration, and an exact selected-byte-range total or bounded sampled size estimate when available. Up to twelve segment objects are sampled across the playlist using one-byte Range requests; a sample is accepted only for HTTP 206 with a matching Content-Range total (HEAD Content-Length is not trusted). Estimates are duration-weighted and require at least half of the selected probes to succeed. If segment sampling is unsupported, video variants may fall back to their own declared bandwidth and completed duration; otherwise size remains unknown. | FFmpeg handles VOD and event/live-style playlists as stream inputs. Standard AES-128 decryption works when the key URI is reachable; cancellation removes partial output. | Live playlists expose only a moving-window segment count; no total duration or size is claimed. Size sampling is inspection-time metadata work, not a post-selection transfer probe. Byte-range estimates count only the ranges selected by the playlist, not the entire shared backing resource. DRM and authenticated transfer context are unsupported; browser-side inspection and FFmpeg input requests use a sanitized source-page Referer when available. |
| DASH MPD | Extracts representation IDs, bandwidth, dimensions, MIME type, codecs, language, and explicit BaseURL values. For a single-period static MPD with a valid `mediaPresentationDuration`, it also estimates each representation's size from declared bandwidth × duration ÷ 8, including audio representations. | The MPD URL can be passed to FFmpeg as a stream input. | The parser's regression tests cover nested BaseURL inheritance, SegmentBase, SegmentList, SegmentTemplate/SegmentTimeline, and the rule that segmented resources are not misreported as direct file URLs. Dynamic MPD declarations (`availabilityStartTime`, `timeShiftBufferDepth`, `minimumUpdatePeriod`, and `suggestedPresentationDelay`) are preserved as metadata; dynamic/live size remains unknown. Multi-period static MPDs also remain unestimated because applying the full MPD duration to each period would overcount. Static bandwidth estimates are approximate, not segment-accounted exact sizes. The inspector does not calculate live segment availability, expand initialization/media templates into requests, or implement per-representation segmented downloading; these remain unsupported. |
| Transport-stream segment (`.ts`) | Classified as a media segment and routed to FFmpeg instead of being saved as raw bytes. | Stream-copy remux to MP4 by default, or to an explicitly chosen container. | Requires compatible codecs (typically H.264/AAC); incompatible streams fail clearly and partial output is not finalized. |
| Other MIME types or URLs | Classified as unknown unless a supported media path or MIME type is recognized. | Unknown HTTP(S) URLs use the generic direct-download path. | This fallback does not imply that the resource is media or that the server allows downloading it. |

## Browser integration

| Capability | Current behavior | Limitations |
|---|---|---|
| Firefox | Manual link/page context-menu handoff and popup scan. | Temporary add-on installation requires reloading after browser restart during development. |
| Chromium-family | Shared extension code supports Chromium, Chrome, Brave, Vivaldi, and Microsoft Edge extension APIs where compatible. | Native host registration paths are documented for native Linux packages; Edge has a tested per-user path, Brave Flatpak has not been validated, and other custom Chromium profiles can use `--config-root`. |
| Current-tab scan | User clicks **Scan this tab**; the popup inspects page-visible resource timing, media elements, subtitle tracks, links, inline scripts/JSON, common player configuration attributes, JW Player/Video.js/Plyr APIs, open Shadow DOM, and every accessible frame. | Scanning is bounded (script text and DOM/player collection caps). Closed shadow roots, blob/opaque URLs, inaccessible frames, and player APIs outside the supported set may remain unavailable. |
| Background observation | `webRequest.onHeadersReceived` observer classifies response Content-Type and URL automatically, deduplicates per tab/URL, and shows candidates in the popup. | All-HTTP(S)-sites access is requested at install. Candidate URLs live in `storage.session` and are cleared on tab navigation/close or browser exit. Request headers and bodies are not read. |
| Native handoff | Context-menu actions use `add-url` for explicit immediate downloads. Popup candidates use `add-candidate`; manifest candidates open stream choices automatically, while direct media candidates enter the queue ready to download. | End-to-end handoff was verified in installed Brave Browser Nightly 159 with an unpacked extension on Fedora 45. Firefox and other Chromium-family browsers remain pending. |
| Private/incognito windows | The same page scan, background response observation, and context-menu handoff are available when the user allows the extension to run in private windows through the browser's native extension settings. | Browser permission is required; MediaGrab adds no separate private-window toggle. Real-browser validation is pending. |
| Request context | Signed query parameters are preserved for legitimate downloads. | Browser cookies and authorization headers are not collected or stored. Authenticated streams may fail. |

## Security and unsupported content

- Only HTTP(S) URLs are accepted by the native host and transfer engines; embedded username/password credentials are rejected.
- Query strings may contain signed access tokens. UI labels and inspector output redact query/fragment values; the queue still retains the original URL so retries work.
- MediaGrab does not bypass DRM or other access controls.
- Browser capture does not transfer cookies, authorization headers, or other authenticated request context. Background observation reads response Content-Type only and does not inspect request headers or response bodies. Page scanning can discover URLs embedded in player configuration. Browser-side manifest inspection and FFmpeg stream inputs use a sanitized source-page Referer when available; embedded-player discoveries prefer the originating iframe URL. Query strings and fragments are stripped; cookies and authorization headers are not collected.
- Vivaldi Snap and Flatpak builds do not expose the Native Messaging API. Brave Flatpak registration is not validated.
- Private/incognito availability is controlled by the browser's native extension permission. When enabled, MediaGrab can observe and hand off the same candidate URLs as in regular windows; observed candidates remain in browser-session storage. Browser cookies and authorization headers are not collected or transferred.

## Automated test evidence

The current suite is site-independent and uses fixtures, local HTTP servers, and mocked FFmpeg processes rather than live third-party services:

- `tests/test_capture.py`: URL/MIME classification, synthetic HLS variants and renditions, DASH representation metadata, malformed manifests, and credential rejection.
- `tests/test_hls_real_world_fixtures.py`: parser regression checks against Apache-2.0-licensed real-world master playlists with multiple variants, external audio, and subtitles; fixture provenance is recorded in `tests/fixtures/hls/README.md`.
- `tests/test_media_stream_integration.py`: optional local HTTP HLS segment download, remux, finalization, decode verification, and cancellation of an event playlist without an end marker.
- `tests/test_hls_aes_integration.py`: optional real-FFmpeg AES-128 decryption and output decode verification.
- `tests/test_media_stream.py`: cancellation-state preservation and failure cleanup.
- `tests/test_media_inspector.py`: local-server manifest fetches, response-size and timeout limits, HTTP errors, and redirect validation.
- `tests/test_task_factory.py`: routing HLS/DASH manifests to the stream adapter and direct/unknown URLs to the HTTP downloader.
- `tests/test_media_stream.py`: FFmpeg command construction, stream finalization, cancellation, error handling, and optional external tracks using a fake process.
- `tests/test_dash_representation_selection.py`: single-period representation ordering, multi-period fallback, FFmpeg stream mapping, and adapted real-world MPD structures from dash.js (multi-variant SegmentTemplate and mixed SegmentList/SegmentTemplate).
- `tests/test_dash_media_stream_integration.py`: an optional generated DASH SegmentTemplate download that verifies the selected output resolution with real FFmpeg.
- `tests/test_downloader.py`: local HTTP transfers, resume behavior, pause/cancel, malformed responses, and safe finalization.
- `tests/test_native_host.py` and `tests/test_browser_popup.py`: native-messaging validation and static browser-extension contracts.
- `tests/browser-extension-resource-scan.test.cjs`: Node-based Firefox/Chromium scan harness covering DOM resources, embedded scripts/data attributes, common player APIs, subtitle labels/languages, open Shadow DOM, and all-frame execution.
- `tests/browser-extension-background.test.cjs`: Node-based Firefox/Chromium background API harness covering response classification, per-tab deduplication, navigation cleanup, permission revocation, and context-menu handoff.

These tests establish core behavior in controlled environments. Real-world HLS master-playlist metadata is covered by retained upstream fixtures and public Apple/Mux playlists; a public Apple HLS VOD master was also streamed through the app after restricting FFmpeg mapping to A/V/S streams. Other FFmpeg end-to-end tests use generated local VOD, AES-128, and event-playlist fixtures rather than third-party segment origins. This does not establish compatibility with every site, DRM scheme, or authenticated stream. Browser handoff is verified in installed Brave Browser Nightly with an unpacked extension; Firefox and GTK visual/accessibility end-to-end testing remains outstanding. See the remaining validation work for [real-world HLS sources](https://github.com/SakibShahariar/MediaGrab/issues/3) and [browser handoff testing](https://github.com/SakibShahariar/MediaGrab/issues/14).


## Diagnostics

| Capability | Current behavior | Limitations |
|---|---|---|
| Structured logging | JSONL lifecycle events for downloads, retries, manifest inspection, and browser candidate review; secrets and personal paths are redacted. | No per-chunk progress logging; diagnostics are local to the user account. |
| Storage and export | Rotating 1 MiB log plus two backups, owner-only file permissions, and a copy-to-clipboard action that redacts again. | Clipboard export is user-triggered; no automatic upload or remote telemetry. |
| Verbosity | ERROR, WARNING, INFO, and DEBUG can be selected in the app and persisted in settings. | DEBUG may contain more operational detail, but sensitive fields still pass through redaction. |
