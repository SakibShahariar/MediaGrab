# Privacy and browser trust model

MediaGrab is a local application. It has no remote telemetry and does not upload diagnostics automatically. All queue, history, settings, and diagnostic data stays in the invoking user's account.

## What the browser extension can observe

- **Manual handoff.** Context-menu actions send the clicked link or page URL to MediaGrab only after an explicit user action.
- **Current-tab scan.** Clicking **Scan this tab** lets the popup read page-visible resource timing entries, media elements, subtitle tracks, and media-looking links in that tab. No automatic download starts from a scan.
- **Automatic background observation.** This is enabled by default in the current extension code. The extension requests all-HTTP(S)-sites access at installation, then uses `webRequest.onHeadersReceived` to classify response URLs and Content-Type headers. It deduplicates candidates per tab and keeps them in `storage.session`. This observation does not send candidates to the desktop app and does not start downloads.
- **Data not collected.** The observer does not read request headers, request bodies, response bodies, cookies, or authorization headers. Optional size probes use credential-free requests, do not follow redirects, and skip local hostnames and IP literals. Candidate URLs can contain signed query parameters; they are retained in session storage so a user can choose to send a candidate, while UI labels and diagnostics redact sensitive URL components.
- **Private windows.** MediaGrab adds no private-window toggle. If the browser's own extension permission allows private-window access, the same flows work there under the same validation and retention rules; otherwise the browser prevents the extension from running.
- **Limits.** Blob URLs, opaque requests, protected resources, DRM, and authenticated streams are not accessible through these signals. Browser observation does not bypass access controls or supply authentication context.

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
