# MediaGrab Architecture

## Components

### 1. Browser extensions (Firefox and Chromium family)

Firefox and Chromium-family extensions should provide the same core features: observe browser-visible download/media signals and present a user-controlled handoff to MediaGrab. Share common logic and the versioned message schema; keep browser-specific API adapters thin. Support Brave, Vivaldi, and other Chromium-derived browsers when their extension APIs and native-host registration are compatible. Avoid site-specific assumptions unless an adapter is justified by tests.

The extension should not try to implement the full download engine. Its role is detection, context gathering, and user interaction.

### 2. Native messaging host

A small local bridge registered with the browser. It accepts length-prefixed JSON messages, validates protocol version, schema, URL scheme, embedded credentials, and payload size, then invokes the registered `mediagrab --add-url URL` application command without a shell. The GTK application uses `GApplication` command-line forwarding to enqueue the URL in an existing window or launch a new one.

Security requirements:
- Treat all browser messages as untrusted input.
- Validate URL schemes and reject malformed payloads.
- Never execute received strings as commands.
- Avoid logging cookies, authorization headers, or other secrets.
- Keep the message protocol versioned.

### 3. Capture engine

Responsible for turning a candidate into a useful download option. It will distinguish direct media files from manifests and progressively add support for formats that can be handled reliably.

The engine should return explicit results: detected format, available variants when known, required metadata, and a clear reason when a candidate cannot be handled.

### 4. Download core

Responsible for transfer lifecycle: queueing, progress, cancellation, retries, output paths, partial files, and recovery. It should be independently testable without the GUI or browser extension.

### 5. GTK4/libadwaita application

Responsible for the queue, download details, settings, notifications, and user decisions. Long-running work must not block the UI thread. UI code should consume core state rather than own transfer logic.

## Suggested data flow

1. A supported browser extension observes a candidate resource or the user chooses a browser download.
2. The extension sends a versioned message through native messaging.
3. The native host validates the message.
4. MediaGrab inspects the candidate and determines whether it is a direct file or a supported stream.
5. The UI presents available choices and any limitations.
6. The download core performs the transfer and emits state updates.
7. The UI displays progress and completion/failure details.

## Initial implementation order

Start with the download core and a small desktop queue. Define the shared native-messaging protocol, then provide manual browser-to-app handoff in Firefox and Chromium-family browsers before automatic media detection. This validates the end-to-end architecture while keeping browser-specific APIs and extraction logic separate and testable.

## Open design decisions

- Whether to use a subprocess or an in-process service boundary for the first version.
- Which HTTP transfer library best supports cancellation, streaming, and robust tests.
- How queue state should be persisted across restarts.
- How to represent HLS/DASH variants and associated audio tracks.
- How to package and register native messaging for Firefox and each Chromium-family browser on each target distribution.


## Current browser handoff boundary

The first implementation deliberately supports manual link/page handoff rather than broad network interception. Firefox and Chromium-family extensions send the same versioned `add-url` message. The native host is GTK-free and can be tested with framed input/output fixtures. It rejects malformed frames, unknown message types, non-HTTP(S) URLs, and URLs with embedded credentials. Signed query parameters are retained because they may be required for legitimate downloads, so they must not be printed in diagnostics.

The repository includes a user-level native-host installer for Firefox, Chromium, Google Chrome, Brave, and Vivaldi on Linux. It writes browser-specific registration manifests, validates the absolute executable path, and scopes Chromium-family access to the supplied extension ID. Vivaldi Snap/Flatpak do not expose native messaging; Brave Flatpak has not been validated. The end-to-end path still requires installing the extension, registering the host, and testing handoff in the actual browser. Automatic background media request observation and stream extraction are separate milestones.


## Command-line and desktop activation boundary

The `mediagrab` entry point uses `GApplicationFlags.HANDLES_COMMAND_LINE`. A second invocation is forwarded to the primary application over GApplication's D-Bus activation channel, so queue actions operate on the same in-memory GTK queue rather than a second process editing state files. The CLI supports add-url/add-candidate, JSON list/status, and pause/resume/retry/cancel by the current 1-based queue position. Queue IDs are intentionally ephemeral. Inputs are validated before reaching queue methods; the native host applies its own independent HTTP(S)-only validation. This is a CLI-over-GApplication integration, not yet a stable separately exported D-Bus method/signal contract.


## Direct-download recovery and integrity

The direct HTTP(S) downloader uses a single-stream path by default and can optionally split sufficiently large, range-capable resources into independently resumable segments. Segmented transfers require a strong ETag or Last-Modified validator; each range is checked against the probed representation before its bytes are accepted.

Single-stream transfers persist partial data and response validators. If a connection drops mid-body, the downloader makes up to two additional attempts: it resumes from the last written byte with `If-Range` when a usable validator exists, and otherwise truncates/restarts from byte zero. A resumed response must provide the same validator type and value (ETag or Last-Modified) and a consistent `Content-Range`; it is never appended solely because the server accepted a Range header. Redirects are followed for both the initial request and subsequent range requests, with the final response subject to the same validation. When the queue switches to a configured mirror, it may reuse the previous source's partial only if that source URL is explicitly recorded as an accepted resume alias and the mirror confirms the same representation validator; otherwise the transfer restarts or fails safely. Automatic mirror failover is limited to classified remote-source and transport failures. Local file I/O errors, checksum failures, cancellation, pause, and invalid local state do not trigger another source attempt. Retry waits remain interruptible by pause and cancellation. Final output is checksum-verified when configured and atomically renamed only after the expected byte count is complete.


## Task lifecycle ownership (0.1.49)

The GTK queue now reports lifecycle transitions to the GTK-independent `TaskManager` at the points where work actually changes state. Task creation is ensured before transition; queued/retried tasks move through the explicit state graph; worker start records the owning process ID; completion, failure, pause, and cancellation clear the live process owner. The periodic JSON/SQLite snapshot remains as a compatibility mirror and is not yet the authoritative source of scheduling or worker ownership. A separate user service and reconnecting client remain future milestones.
