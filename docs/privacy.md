# Privacy and browser trust model

MediaGrab is a local application. It has no remote telemetry and does not upload diagnostics automatically. All queue, history, settings, and diagnostic data stays in the invoking user's account.

## What the browser extension can observe

- **Manual handoff only by default.** Context-menu actions send the clicked link or page URL to MediaGrab after an explicit user action.
- **Current-tab scan.** Clicking **Scan this tab** lets the popup read page-visible resource timing entries, media elements, subtitle tracks, and media-looking links in that tab. No automatic download starts from a scan.
- **Automatic background observation.** The extension requests all-HTTP(S)-sites access at install, and `webRequest.onHeadersReceived` classification runs automatically. It records response `Content-Type` and URL only, deduplicates per tab, and keeps candidates in `storage.session`. It does not read request headers, request bodies, response bodies, cookies, or authorization headers.
- **Private windows.** MediaGrab adds no private-window toggle. If the browser's own extension permission allows private-window access, the same flows work there under the same validation and retention rules; otherwise the browser prevents the extension from running.
- **Limits.** Blob URLs, opaque requests, protected resources, DRM, and authenticated streams are not accessible through these signals. Signatures may appear in signed URLs; those are preserved for download validity but redacted in UI labels and diagnostics.

## How the native host works

The browser extensions talk to `mediagrab-native-host` over Chrome/Firefox native messaging (length-prefixed JSON on stdin/stdout). The host accepts only `add-url` and `add-candidate` messages with protocol version 1 and valid, credential-free HTTP(S) URLs; anything else is rejected with an error response. It launches the desktop app with an argv list, never a shell command, and writes its own diagnostics to stderr so stdout stays reserved for protocol frames.

Registration manifests are per-user files with owner-only permissions. The `name` must be the lowercase `io.github.sakibshahariar.mediagrab`; `allowed_origins`/`allowed_extensions` restrict which extension IDs may connect. See the [installer guide](browser-native-host-installer.md).

## Local data and retention

| Data | Location | Notes |
|---|---|---|
| Settings | `$XDG_CONFIG_HOME/mediagrab/settings.json` (default `~/.config/mediagrab/settings.json`) | Exports include only recognized preferences and exclude secrets. An atomic `.bak` is made before a valid import. |
| Queue | `$XDG_STATE_HOME/mediagrab/queue.json` (default `~/.local/state/mediagrab/queue.json`) | Persists unfinished entries, including explicit container and selected-track choices. |
| History | `$XDG_STATE_HOME/mediagrab/history.json` | Records filenames, outcomes, sizes, and checksum status. Source URLs are stored redacted. |
| Diagnostics | `$XDG_STATE_HOME/mediagrab/diagnostics.jsonl` | Rotating 1 MiB log plus two backups, owner-only permissions. URLs, credentials, tokens, and personal paths are redacted. Copy-to-clipboard redacts again. |
| Detected candidates (browser) | `storage.session` | Cleared on tab navigation/close, permission revocation, or browser exit. Never sent to the app unless the user reviews and sends them. |

To remove local data, close MediaGrab and delete the files above. Uninstalling the native-host registration with `python scripts/install_native_host.py --browser ... --uninstall` removes only the registration, not downloads, queue data, or settings.

## Screenshots

![Main download queue](images/queue.png)

![Settings and diagnostics](images/settings.png)

![Browser popup with detected media and handoff actions](images/browser-capture.png)
