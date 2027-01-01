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

The app writes rotating JSON Lines diagnostics to `$XDG_STATE_HOME/mediagrab/diagnostics.jsonl` (or `~/.local/state/mediagrab/diagnostics.jsonl`). The active log and its two rotations are bounded to 1 MiB each and are created with owner-only permissions. The GTK process also records uncaught Python exceptions and native fatal-signal tracebacks in `crash.log`; the independent transfer service writes its own `service-diagnostics.jsonl` and `service-crash.log`. Use the Diagnostics button in the main window to select ERROR, WARNING, INFO, or DEBUG verbosity, or copy the redacted combined logs to the clipboard. URLs, credentials, authorization/cookie headers, tokens, and personal paths are redacted before records are written and again before copying. Logging is limited to lifecycle and failure events; per-chunk progress is not logged.