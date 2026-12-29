# Development Setup

These instructions target Fedora with GNOME. MediaGrab includes a GTK4/libadwaita download queue, HTTP(S) transfers, an FFmpeg-backed HLS/DASH adapter, a bounded manifest inspector, and user-triggered browser media scanning and handoff.

## Install system dependencies

```fish
sudo dnf install python3 python3-gobject gtk4 libadwaita ffmpeg
```

## Set up a development environment

```fish
python3 -m venv --system-site-packages .venv
source .venv/bin/activate.fish
python -m pip install --editable ".[test]"
```

## Run the app and tests

```fish
mediagrab
python -m pytest -v
```

Node.js is optional for development. When installed, `pytest` also runs a mocked Firefox/Chromium background API harness; run it directly with `node --test tests/browser-extension-background.test.cjs`.

## Inspect HLS/DASH quality metadata

When the browser hands off an HLS or DASH manifest, MediaGrab resolves it automatically in a background worker and opens the available stream choices. For manual links, use **Add URL → Inspect media…**. Selecting a listed HLS variant queues that video playlist. Where the master manifest declares external audio/subtitle playlists, the dialog offers optional selectors; FFmpeg opens the chosen inputs and stream-copies the selected audio and subtitle streams into the MKV. These selections are persisted with unfinished queue entries and restored for manual retry. Use tracks belonging to the selected variant’s audio/subtitle groups; not every manifest declares compatible external tracks.

Install the editable package, then run:

```fish
mediagrab-inspect 'https://example.test/master.m3u8'
mediagrab-inspect 'https://example.test/manifest.mpd' --timeout 20
```

The inspector fetches only the manifest, caps its response at 4 MiB, uses a finite timeout, and prints URLs without query strings or fragments. It reports declared metadata, not a guarantee that a representation is playable. It does not collect browser cookies or authorization headers.

## Queue recovery

Unfinished queue entries are stored in `$XDG_STATE_HOME/mediagrab/queue.json` (or `~/.local/state/mediagrab/queue.json`). When the app starts, unfinished entries return as **Interrupted** rows and can be retried. Direct HTTP downloads keep a `.part` file and validator metadata beside the destination; retry resumes with a byte-range request only when a strong ETag or Last-Modified validator is available. Buffered partial data is flushed when the response stream closes, including on pause or transfer error, while finalization still uses an atomic rename. If the server does not support a safe resume, MediaGrab restarts the transfer rather than appending unvalidated bytes. FFmpeg HLS/DASH tasks do not currently support pause/resume.



### Direct-download safety and retry behavior

Segmented downloads require a strong ETag or Last-Modified validator. If the server supports byte ranges but provides neither, MediaGrab falls back to one response instead of combining parallel ranges that might belong to different versions of a same-sized resource. Saved segment layouts are reused only when the probed representation and URL still match; changing the connection count does not invalidate a matching layout.

The initial range capability probe and segment requests retry transient HTTP statuses (408, 425, 429, 500, 502, 503, and 504) up to three attempts. A numeric or HTTP-date `Retry-After` is honored up to 30 seconds. Permanent client errors are not retried. Retry waits are interruptible by pause/cancel. The same transient-status policy applies to single-stream requests. Rate limits apply to bytes transferred in the current attempt, not bytes already present in a resumed segment.

## Diagnostics

The app writes rotating JSON Lines diagnostics to `$XDG_STATE_HOME/mediagrab/diagnostics.jsonl` (or `~/.local/state/mediagrab/diagnostics.jsonl`). The active log and its two rotations are bounded to 1 MiB each and are created with owner-only permissions. Open the diagnostics button in the main window to select ERROR, WARNING, INFO, or DEBUG verbosity, or copy the redacted log to the clipboard. URLs, credentials, authorization/cookie headers, tokens, and personal paths are redacted before records are written and again before copying. Logging is limited to lifecycle events; per-chunk progress is not logged.

## Browser integration

MediaGrab provides Firefox and Chromium-family extensions. Manual scanning remains user-triggered and inspects page-visible resource timing entries, media elements, subtitle tracks, and links. Background response observation is enabled by default after the browser grants the extension its all-HTTP(S)-sites permission during installation; there is no separate popup toggle. The observer reads response `Content-Type` and candidate URLs from `webRequest.onHeadersReceived`; it does not read request headers, cookies, authorization values, or response bodies. Candidate URLs are kept in `storage.session` memory, deduplicated by tab and URL, and cleared on navigation, tab close, permission revocation, or browser exit. Choosing **Review in MediaGrab** sends a candidate message to the native host; the app adds a persistent **Detected** row without starting a transfer. Review the row in the app, then download it, inspect an HLS/DASH manifest, or dismiss it. Context-menu link/page handoff remains an explicit immediate-download action.

### Install the extension

- **Firefox:** open `about:debugging#/runtime/this-firefox`, choose **Load Temporary Add-on…**, and select `browser-extension/firefox/manifest.json`. Temporary add-ons must be loaded again after Firefox restarts.
- **Chromium, Chrome, Brave, or Vivaldi:** open the browser's extensions page, enable Developer mode, choose **Load unpacked**, and select the `browser-extension/chromium` directory. Copy the extension ID shown on that browser's extension details page.

### Register the native host

The native host is installed as the `mediagrab-native-host` console command when the editable package is installed. Register it for the browser you use:

```fish
python scripts/install_native_host.py --browser firefox
python scripts/install_native_host.py --browser chromium --extension-id YOUR_32_LETTER_EXTENSION_ID
python scripts/install_native_host.py --browser chrome --extension-id YOUR_32_LETTER_EXTENSION_ID
python scripts/install_native_host.py --browser brave --extension-id YOUR_32_LETTER_EXTENSION_ID
python scripts/install_native_host.py --browser vivaldi --extension-id YOUR_32_LETTER_EXTENSION_ID
```

For Firefox and Chromium together, `--browser both` registers both default locations; supply the Chromium extension ID as well. The installer writes user-level manifests and validates the executable path and extension ID. It respects `XDG_CONFIG_HOME` for Chromium-family browser configuration directories.

See [Browser Native Host Installer](browser-native-host-installer.md) for exact paths, removal commands, and package limitations. See the [support matrix](support-matrix.md) for implemented formats, test evidence, and known gaps.

### Use the extension

- Right-click a link and choose **Send link to MediaGrab**, or right-click the page and choose **Send page to MediaGrab**.
- Open the extension popup and choose **Scan this tab**. Review the candidates and send an individual URL to MediaGrab.
- The native host accepts HTTP(S) URLs and rejects malformed URLs and embedded username/password credentials. Signed query parameters may be required for legitimate downloads and are not logged by the bridge.

### Troubleshooting

1. **The browser says the native host is missing.** Confirm `mediagrab-native-host` is installed with `command -v mediagrab-native-host`. If it is outside `PATH`, pass its absolute executable path using `--host-path /absolute/path/to/mediagrab-native-host`.
2. **The browser cannot connect to the host.** Check that the registration file exists in the browser-specific directory listed in [the installer guide](browser-native-host-installer.md). Its `path` must point to an executable file, its `name` must be `io.github.sakibshahariar.mediagrab` (lowercase, as required by Chromium-family browsers), and its allowed extension ID must match the ID shown by that browser.
3. **You changed or reloaded the unpacked extension.** Recheck its extension ID and rerun the installer with the current ID. Do not reuse an ID copied from a different browser.
4. **The extension still reports a connection error.** Restart the browser after registration changes. Inspect the extension's background/service-worker console for native-messaging errors; the host reserves stdout for protocol frames and writes diagnostics to stderr.
5. **A URL is rejected.** Only valid HTTP(S) URLs without embedded credentials are accepted. A signed query string is allowed, but unsupported schemes such as `file:` and `javascript:` are not.
6. **The browser package is sandboxed.** Vivaldi Snap and Flatpak packages do not expose the Native Messaging API. Brave Flatpak registration has not been validated; use a native browser package for the supported user-level handoff path.

## Current limitations

- Manual browser scanning is user-triggered. Optional background observation requires the user to grant the broad `*://*/*` HTTP(S) host permission; it is limited to response Content-Type and candidate URLs and does not capture request headers or bodies. Browser-session candidates are cleared when their tab navigates/closes or the permission is revoked. Sending a candidate to the desktop creates a persisted review row; it does not automatically start the download.
- Browser cookies and authorization headers are not currently collected; authenticated streams may fail.
- HLS alternate track selection works for external rendition playlists that FFmpeg can open and mux. Embedded/default tracks remain controlled by FFmpeg; track group compatibility and codec/container support depend on the source manifest.
- HLS/DASH downloads require FFmpeg and remux to MKV without re-encoding. DRM is not bypassed.
- Queue state stores full URLs so retry works; signed query parameters may be sensitive. The queue UI and inspector output redact query/fragment values.
- Unfinished downloads restore as Interrupted and require manual retry.
- At most three downloads run at once. Existing completed files are preserved; repeated names use numbered alternatives such as `file (1).zip`. Filename selection also skips names with an existing partial download.
- Actual Firefox/Chromium-family browser-to-desktop handoff and GTK UI behavior still need end-to-end testing on installed browsers.


## Site extractor plugin API

Register a plugin using Python package metadata:

```toml
[project.entry-points."mediagrab.extractors"]
example-site = "example_mediagrab_plugin:ExampleExtractor"
```

The entry point may reference a class or factory. A plugin declares the `candidate-expansion` capability and provides:

```python
from mediagrab.extractors import ExtractedMedia

class ExampleExtractor:
    name = "example-site"
    capabilities = frozenset({"candidate-expansion"})

    def supports(self, url: str) -> bool:
        return "example.test" in url

    def extract(self, url: str):
        return [
            ExtractedMedia(
                "https://cdn.example.test/video.mp4",
                title="Example video",
                media_type="video/mp4",
            )
        ]
```

When a browser candidate enters the review inbox, MediaGrab discovers compatible plugins on a worker thread. Returned candidates are revalidated, de-duplicated, and added as **Detected** rows. No plugin result starts a download automatically. The plugin API supplies only the source URL—not browser cookies, request headers, authorization data, or page-session objects. Exceptions are isolated per plugin and logged without exception text or candidate URLs. Plugins execute as ordinary installed Python code with the user's permissions; they are not sandboxed. At most two extractor workers run concurrently; each plugin is limited to 50 returned candidates per source URL, with a total cap of 100. A plugin that hangs can occupy one of those slots, but cannot create an unbounded number of extractor threads. Only install plugins you trust.


## Benchmark direct-download throughput

Use the local-only benchmark to compare the actual HTTP download core across connection counts without involving an external server:

```fish
python scripts/benchmark_downloads.py
python scripts/benchmark_downloads.py --sizes-mib 16 64 128 --connections 1 2 4 8 16 --latency-ms 0 25 75 --per-connection-mib 0 8 --runs 5 --json /tmp/mediagrab-download-benchmark.json
```

The benchmark starts a deterministic local HTTP range server, verifies every downloaded payload by size and SHA-256, and reports median throughput, request count, and peak concurrent requests. Simulated latency is applied once per HTTP request, including the range probe. The optional per-response bandwidth cap approximates a server that limits each parallel transfer independently; neither setting emulates a particular ISP or server. Run it on an otherwise idle machine and compare repeated runs on the same system. Results are diagnostic, not CI pass/fail thresholds. Do not enable automatic connection scaling or change defaults based on one machine's result. The Tests workflow also has an opt-in GitHub-hosted run: include `[benchmark]` in a push commit message to run the same benchmark matrix once on an Ubuntu runner.
