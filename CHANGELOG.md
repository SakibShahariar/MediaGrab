## Unreleased

- Add continuous, all-frame browser media observation so dynamic player source changes and newly navigated server iframes can add new media entries without reopening the scanner; observe DOM/player source mutations and resource timing, preserve frame/source-page identity, include sub-frame network responses, and retain explicit server/mirror IDs during URL deduplication. Browser extension version: 0.1.67.
- Add persistent desktop File visibility settings for documents, all images, archives, fonts, and miscellaneous non-media files; document hiding is enabled by default and changes immediately filter the download list without deleting or stopping downloads.
- Add a persistent browser-extension settings page to hide document files, PNG images, archives, fonts, and other downloadable resources from detected results; document and PNG hiding are enabled by default, with immediate updates in open popups and sidebars.

- Capture complete HLS segment response sizes in bounded, tab-scoped session storage and feed them into exact or sampled per-playlist totals without exposing segment URLs as download candidates.
- Include observed HLS `EXT-X-MAP` initialization objects in exact and sampled VOD size totals, and reject map byte-range totals unless the selected range can be measured safely.

- Preserve peak HLS `BANDWIDTH` separately from `AVERAGE-BANDWIDTH`; use average bitrate for duration-based size fallback when segment probes cannot provide a reliable estimate, while retaining per-quality segment sampling as the higher-confidence source.

- Recognize standalone HLS audio playlists when their segment or initialization-object suffix unambiguously identifies an audio container; expose them as audio-only downloads and estimate their segment totals without misclassifying multiplexed `.ts` playlists as audio-only or ambiguous `.m4s`/`.mp4` CMAF playlists as video; retain bounded VOD size summaries when a CMAF stream type is unknown. Inspect explicitly exposed hls.js instances for alternate quality playlists and external audio/subtitle tracks, preserving bitrate, codecs, frame rate, representation IDs, track-group IDs, language, default/autoselect, channel and codec metadata without patching page APIs or collecting request headers. When no usable master is exposed, synthesize an in-memory HLS master from player level and track-group metadata so compatible quality/audio/subtitle choices remain linked; a fetched master remains authoritative. Expose every compatible external audio language as a per-quality selector and keep the selected rendition attached to the video download handoff.

- Default subtitle candidates without a recognizable filename extension to WebVTT instead of incorrectly labelling them as SRT; preserve explicit `.srt`, `.ass`, `.ssa`, and `.ttml` extensions.

- Vendor reusable GTK4/libadwaita, Qt/QML, screenshot-to-QML, and PySide6 GUI design skills with upstream licences and agent-routing guidance.

## 0.1.66

- Preserve the declared WebVTT format for direct subtitle rendition URLs even when the source URL has a misleading `.srt` suffix; keep VTT format through review/retry and save as `.vtt`.
- Classify direct WebVTT, SRT, ASS and SSA files as subtitle-capable direct resources.

## 0.1.65

- Preserve distinct HLS variants that reuse a video playlist URL with different audio groups; fetch each shared playlist once but retain every playable language combination.
- Expand deeper nested HLS masters without replacing their child qualities with the parent placeholder; inherit audio/subtitle group associations through nested masters.
- Show every matching external audio language for each quality, include audio rendition sizes, and display combined video-plus-audio estimates on each selectable combination.
- Label HLS subtitle renditions explicitly as WebVTT in the detected-media UI and keep the output filename in the `.vtt` format.

## 0.1.64

- Accept HLS segment-size samples only from HTTP 206 responses with a matching Content-Range total; ignore CDN HEAD lengths and Range-ignored full responses that can make separate quality variants report the same size.
- Fall back to each video variant's own declared bandwidth and completed duration when validated samples are unavailable; leave unsupported audio estimates unknown.
- Count an HLS `EXT-X-MAP` byte-range as initialization data alongside normal segment samples; never mistake its shared backing object's full length (or the init range alone) for the complete playlist size.
- Mark a short VOD playlist exact when every media segment and its initialization data have been individually measured, rather than leaving a fully measured sum labelled approximate.
- Avoid double-counting external audio when falling back to HLS variant bandwidth, which already represents the aggregate playable rendition combination.

## 0.1.63

- Prefer server-validated HLS byte-range totals over CDN HEAD metadata; only label complete segment sums exact when every segment returns a valid Content-Range total. Keep HEAD-only results approximate.

## 0.1.62

- Allow explicit FFmpeg stream mirrors to be tried after HTTP 401/403/404/410 source failures; do not switch mirrors for rate limits, transient network failures, invalid media, or container errors.

## 0.1.61

- Correct CI regressions in the HLS rendition test fixture and distributed-sample expectation; align popup version-label and combined HLS audio/video ETA tests with current behavior.
- Keep FFmpeg failures with no diagnostic evidence classified as unknown instead of guessing an MP4 container incompatibility.

## 0.1.60

- Classify FFmpeg failures from explicit stderr diagnostics (authentication/authorization, missing or expired resources, rate limiting/server errors, network failures, invalid media data, and container incompatibility); do not infer a cause from the numeric exit code alone.
- Log the diagnostic category while preserving the bounded, URL-redacted FFmpeg stderr for troubleshooting.

## 0.1.59

- Refuse to retry an interrupted FFmpeg stream over an unreconciled partial output when the former child process could not be safely identified; preserve the file rather than risk truncating data still owned by an orphaned process.

## 0.1.58

- Estimate separate HLS audio renditions from their own completed media playlists and include the selected audio track in the combined video-download size; leave the total unknown when either selected component cannot be estimated.

## 0.1.57

- Restrict duration-based DASH estimates to single-period static MPDs; avoid applying the full presentation duration independently to each representation in a multi-period manifest.

## 0.1.56

- Estimate static DASH representation sizes from MPD presentation duration and declared representation bandwidth, including separate audio choices; leave dynamic/live DASH sizes unknown.
- Show approximate DASH sizes in inspection output and representation labels without treating metadata estimates as exact transfer sizes.

## 0.1.55

- Keep HLS byte-range estimates scoped to the bytes selected by the playlist; do not replace a selected-range total with the larger Content-Length of its shared backing object.
- Add a maintained ClintGecko implementation study covering HLS/DASH estimation, stream recovery, authentication context, retries, and lifecycle differences, with explicit MediaGrab implementation priorities.

## 0.1.54

- Use HLS AVERAGE-BANDWIDTH directly for browser-side size estimates instead of discounting it as though it were peak BANDWIDTH.
- Require at least three observed HLS segments spanning 18 seconds before browser-side extrapolation; the desktop inspector also requires at least half of its distributed segment samples to succeed.
- Preserve average-bandwidth metadata through nested HLS variant expansion for both Chromium and Firefox.

## 0.1.53

- Improve HLS VOD size estimates by sampling up to twelve segments distributed across the full playlist and weighting their sizes by segment duration; count initialization data separately.
- Require multiple successful segment samples before extrapolating an estimated total, reducing misleading estimates from one or two atypical segments.
- Keep compact popup/sidebar version-label expectations covered by tests and correct FFmpeg Referer argument-order coverage.

## 0.1.52

- Keep all query parameters when matching observed HLS segment sizes so separate renditions cannot inherit one another's byte counts.
- Capture bounded, URL-redacted FFmpeg stderr in failure messages and diagnostics instead of discarding it.
- Carry the sanitized originating page Referer from browser HLS/DASH inspection into FFmpeg input requests.

## 0.1.51

- Capture uncaught main-thread, worker-thread, and unraisable Python exceptions in privacy-redacted diagnostics.
- Enable private faulthandler tracebacks for native crashes in both the GTK application and independent transfer service.
- Include transfer-service logs and native crash traces in the existing Copy Diagnostics export.

# Changelog

## Unreleased

- When a media URL originates in an embedded player frame, use that frame's sanitized page URL as the HLS Referer instead of the top-level watch page.

- Forward a sanitized source-page Referer through the browser native-messaging handoff into native HLS manifest, nested-playlist, and bounded segment-size inspection; strip query/fragment data and suppress self-referrers and HTTPS-to-HTTP downgrade referrers.

- Expand browser media discovery into inline scripts, embedded player configuration, common JW Player/Video.js/Plyr APIs, open Shadow DOM, and accessible frames.
- Inspect standalone HLS media playlists for segment count, completed VOD duration, and exact or sampled size estimates; distinguish live-window counts from complete totals.
- Use a sanitized source-page Referer for browser-side HLS manifest inspection, stripping query strings/fragments and suppressing self-referrers and HTTPS-to-HTTP downgrade referrers; continue omitting cookies.

## 0.1.50

- Preserve the last known expected size when a later progress checkpoint has no new size value, just as temporary-path metadata is preserved.


## 0.1.49

- Connect GTK queue lifecycle events to TaskManager's validated transitions for running, paused, completed, failed, cancelled, and retried tasks.
- Record worker-process ownership at transfer start and clear it on terminal or paused transitions.


## 0.1.48

- Correct the progress-checkpoint regression test: set the temporary path explicitly, then verify later byte-only checkpoints preserve it.


## 0.1.47

- Add a GTK-independent TaskManager API for task submission, guarded lifecycle transitions, progress checkpoints, snapshots, and task history access.
- Make state transitions atomic in SQLite and keep periodic progress checkpoints out of the lifecycle event log.


## 0.1.46

- Correct stale regression expectations for task output-path resolution and completed queue-state persistence.


## 0.1.45

- Add concurrent-writer regression coverage for the SQLite task ledger and its transaction timeout/locking behavior.

## 0.1.44

- Restrict the MediaGrab task-state directory to the owning user where supported.
- Reject non-string task states cleanly instead of leaking type errors from set membership checks.

## 0.1.43

- Persist received and expected byte counts in the same transaction that first creates a queue-ledger task, not only on later checkpoints.

## 0.1.42

- Give each recurring scheduled occurrence a fresh task ID after the prior completed or failed occurrence has been committed to the durable ledger.
- Preserve the previous occurrence's record and avoid changing its identity if the next schedule calculation fails.

## 0.1.41

- Store the actual published filename and destination for completed downloads, including collision-renamed output paths.
- Capture the final file size as the completed task's byte count when the output remains available.

## 0.1.40

- Harden task-ledger snapshots against malformed byte checkpoints and accidental task-ID collisions.
- Make update timestamps store-managed rather than accepting caller-supplied values.
- Preserve completed download attempts as independent records when the same URL is downloaded again.

## 0.1.39

- Assign each download attempt its own persistent ID so a later download of the same URL does not overwrite the earlier completed task record.
- Preserve task IDs through queue restore and queue snapshots, while retaining a deterministic fallback for older queue entries.
- Continue periodic five-second byte checkpoints and retain completed task history independently of the active queue.

## 0.1.38

- Checkpoint active transfer progress to the durable task ledger every five seconds, keeping restart metadata current without writing on every network chunk.
- Retain completed tasks in SQLite after they leave the active queue.
- Keep progress-only checkpoints out of the lifecycle event log while preserving state-transition events.

## 0.1.37

- Mirror live queue states, byte checkpoints, resolved output paths, and terminal completion into the SQLite task ledger.
- Keep completed tasks in the durable ledger after they leave the active queue, with append-only lifecycle events.
- Reuse one ledger instance per window and keep SQLite failures isolated from normal queue persistence.

## 0.1.36

- Add a GTK-independent SQLite task ledger with transactional task updates, durable event history, process/engine ownership fields, validated state transitions, and private per-user storage. This establishes the persistence boundary for the upcoming service/reconnect work; the existing queue remains authoritative until the migration and service adapter are integrated.

## 0.1.35

- Track and disconnect recurring clipboard/scheduled-download callbacks and the network-monitor signal on actual application shutdown; persist resumable queue state and cancel active workers during a real quit.

## 0.1.34

- Make Pause and Cancel interrupt a blocked direct HTTP response read immediately instead of waiting for the socket timeout; preserve any bytes delivered with the interrupted read before saving the partial.
- Align the runtime version and regression checks with the desktop package, Firefox, Chromium, and RPM versions.

## 0.1.33

- Quarantine malformed history files instead of treating them as empty and overwriting them on the next download; fsync history-file replacements for stronger crash durability.

## 0.1.32

- Distinguish completed downloads by a private SHA-256 source fingerprint, so different query/signed URLs no longer collapse together in duplicate checks; original query credentials remain redacted from history.
- Show when a completed history entry's file is missing, including after deletion.

## 0.1.31

- Preserve completed download history when the user deletes the downloaded file; history remains a record of the transfer and duplicate checks can identify the now-missing path.

## 0.1.30

- Make FFmpeg lifecycle diagnostics tolerate process test doubles and wrappers that do not expose a PID, without affecting real subprocess tracking.

## 0.1.29

- Keep the GTK application and GLib event loop held while downloads are active or queued, so a transient window loss cannot leave worker threads running without a responsive application.
- Retain a strong reference to the live main window and reuse its in-memory queue on activation instead of rebuilding an interrupted queue from disk.

## 0.1.28

- Add privacy-safe process lifecycle diagnostics for application/window activation, download worker threads, and FFmpeg child processes to investigate GUI disappearance and stale queue restoration.
- Align desktop, Firefox, Chromium, and RPM package versions at 0.1.28.

## 0.1.27

- Keep queue rows to one subtitle line in both wide and narrow layouts, and constrain changing status/dashboard labels to stable widths.
- Closing the window now hides it while active or pending downloads continue; reopening the app reuses the hidden window and live queue.

## 0.1.26

- Keep download-row subtitles to a single line so changing file sizes, transfer progress, and ETA text cannot expand rows and shift the queue layout.

## 0.1.25

- Keep existing detected media tiles visible while a page recheck runs; replace them only after fresh results are ready.
- Preserve the previous results if a refresh fails.

## Unreleased

## v0.1.16 — 2026-12-31

- Probe direct browser-to-desktop review URLs with MediaGrab’s native HTTP client when the extension cannot expose a size through browser CORS, and update the open confirmation dialog when the size is resolved.
- Align desktop, Firefox, Chromium, and RPM versions at 0.1.16.

## v0.1.15 — 2026-12-31

- Fix incorrectly escaped size-validation patterns in the background media probe so numeric Content-Length and Content-Range headers are recognized.
- Align desktop, Firefox, Chromium, and RPM versions at 0.1.15.

## v0.1.14 — 2026-12-31

- Retry media-size discovery with the browser's session cookies when anonymous HEAD/Range requests return no usable size, and accept a valid full-response Content-Length when a server ignores Range.
- Align the desktop app, Firefox, Chromium, and RPM versions at 0.1.14.

## v0.1.13 — 2026-12-31

- Keep browser-identified media responses as video candidates even when CDN URLs are opaque and response Content-Type is absent, allowing captured response metadata and background size discovery to reach the popup.
- Align desktop, Firefox, Chromium, and RPM versions at 0.1.13.

## v0.1.12 — 2026-12-31

- Add privacy-safe size-probe diagnostics for candidate eligibility, HEAD/Range status, CORS/network errors, visible size headers, and successful size application. Logs include CDN host only, never media URLs or filenames.
- Align the desktop app, Firefox extension, Chromium extension, and RPM package at version 0.1.12.

## v0.1.11 — 2026-12-31

- Fix cross-origin media-size probes to request public CDN resources without cookies first, avoiding wildcard-CORS failures; retry with browser cookies only when the server returns 401/403.
- Align the desktop app, Firefox extension, Chromium extension, and RPM package at version 0.1.11.

## v0.1.10 — 2026-12-31

- Restore file-size probing for detected direct-video candidates; the previous guard incorrectly skipped every candidate carrying `mediaKind: direct`, leaving size unavailable even when HEAD or Range could determine it.
- Align the desktop app, Firefox extension, Chromium extension, and RPM package at version 0.1.10.

## v0.1.9 — 2026-12-31

- Improve authenticated media-size probing by preserving the sanitized source-page path as the cross-origin referrer, matching Clint Gecko's session-aware probe behavior without forwarding query tokens or fragments.
- Align the desktop app, Firefox extension, Chromium extension, and RPM package at version 0.1.9.

## v0.1.8 — 2026-12-31

- Fix stale popup-row handlers handing off outdated candidate metadata by resolving the latest merged candidate at click time.
- Exclude transient size-probe promises from session-storage metadata snapshots, preventing structured-clone failures.
- Align the desktop app, Firefox extension, Chromium extension, and RPM package at version 0.1.8.

## v0.1.7 — 2026-12-31

- Add privacy-safe size-handoff diagnostics at the extension click/send boundary, native-host receive/forward boundary, and desktop receive boundary. Diagnostics record only size values, flags, and action names—never media URLs or filenames.
- Align the desktop app, Firefox extension, Chromium extension, and RPM package at version 0.1.7.

## v0.1.6 — 2026-12-31

- Remove the misleading “Checking source…” state from download review. If the browser supplies no usable size, show “Size unavailable” immediately; retain exact and approximate sizes when supplied.
- Align the desktop app, Firefox extension, Chromium extension, and RPM package at version 0.1.6.


## v0.1.5 — 2026-12-31

- Preserve a video-stream size as an estimate when the selected download also includes a separate audio track; keep exact-size semantics for direct files.
- Align the desktop app, Firefox extension, Chromium extension, and RPM package at version 0.1.5.


## v0.1.4 — 2026-12-31

- Harden browser-to-desktop review metadata validation and add regression coverage for estimated file-size handoff.

## v0.1.3 — 2026-12-31

- Preserve estimated video sizes through muxed-stream review handoff and skip redundant native size probes when an estimate is available.
- Keep the extension version badge below the product name and move popup actions onto a separate row at narrow widths.

## v0.1.2 — 2026-12-31

- Fix the native-messaging bridge so estimated file sizes from the browser extension reach the desktop confirmation dialog instead of being discarded and triggering a redundant source check.

## v0.1.1 — 2026-12-31

- Forward estimated media sizes from the browser extension to the desktop app, display them in the confirmation dialog, and use them for approximate progress and ETA without a redundant source probe.
- Display the installed browser-extension version in both the popup and browser sidebar; expose the desktop application version in its window headers.
- Keep Firefox and Chromium extension versions aligned and bump the desktop package version together.

- Browser popup is now compact and background media detection starts automatically (all-HTTP(S)-sites permission is requested at install instead of via a popup toggle).
- Integrated Zen extension installation into the guided browser setup; no separate Zen script is needed.
- Added profile discovery and interactive profile selection for Firefox, Zen, Chromium, Chrome, Brave, Vivaldi, and Edge. The likely default/last-used profile is suggested but never silently selected when multiple profiles exist.

## v0.1.0 — 2026-11-29

Initial pre-1.0 release of MediaGrab. Version `0.1.0` is intentional: it signals a usable first release while leaving room for compatibility and feature changes before 1.0.

### Added

- GTK4/libadwaita desktop queue with queued, active, completed, failed, cancelled, interrupted, paused, and detected states; persistence across restarts; search, filters, and local history.
- Native HTTP(S) downloads with progress, ETA, retries, timeouts, redirects, validator-aware range resume, pause/cancel, and safe atomic finalization.
- Firefox and Chromium-family browser extensions with manual link/page handoff, user-triggered tab scanning, and opt-in background media detection. Detection never starts a download automatically.
- Native-messaging bridge and per-user installer for Firefox, Chromium, Chrome, Brave, Vivaldi, and Edge, with strict URL/protocol validation and redacted diagnostics.
- HLS/DASH inspection and optional FFmpeg-backed stream-copy downloads to MKV or MP4, including external audio/subtitle inputs and AES-128 streams when the key is reachable.
- `mediagrab` CLI and session D-Bus API, checksum verification, settings export/import with backup, keyboard shortcuts, and trusted site-extractor plugins.
- Fedora RPM packaging, desktop/AppStream metadata, and CI across Python 3.11–3.14 plus a Fedora RPM build.

### Fixed in this release

- Native host name is now lowercase so Chromium-family browsers accept handoff (previously `io.github.SakibShahariar.MediaGrab` was rejected before manifest lookup).
- Stream downloads now map only audio, video, and subtitle streams, so real-world playlists exposing data streams no longer fail in the MKV/MP4 muxer.

### Validated

- 376 automated tests pass locally and in CI; one test skips when Node.js is unavailable.
- Fedora 45 RPM built, installed, launched in GNOME, and used for a real browser-to-desktop handoff.
- Firefox 161 and Brave Nightly 159 handoff to the running app; invalid schemes and credentialed URLs are rejected.
- Crash during an active transfer: queue restored as `Interrupted`, partial file preserved, resume completed the exact 4 MiB file.
- Live AT-SPI check found accessible names on all 11 buttons in the main window.

### Known limitations

- No DRM bypass or access to authenticated/cookie-protected streams; browser capture does not transfer cookies or authorization headers.
- HLS/DASH downloads cannot be paused and depend on FFmpeg and source compatibility; live origins and third-party encrypted streams are not yet validated.
- Large-queue responsiveness (no GTK row virtualization) and screen-reader/translation/high-contrast validation remain open.
- Vivaldi Snap/Flatpak and Brave Flatpak native messaging are not supported or validated; only native Linux packages are covered.
- Plugins run with user permissions and are not sandboxed; install only trusted plugins.
