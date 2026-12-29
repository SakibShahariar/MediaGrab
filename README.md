# MediaGrab

[![Latest release](https://img.shields.io/github/v/release/SakibShahariar/MediaGrab)](https://github.com/SakibShahariar/MediaGrab/releases/latest)

A native Linux download manager with browser-to-desktop media capture, built with GTK4 and libadwaita.

> **Status:** v0.1.0 (pre-1.0). The desktop queue, direct HTTP(S) downloads, browser handoff, and HLS/DASH inspection are implemented and tested. The Fedora RPM builds in CI and was installed and launched on Fedora 45. Firefox and Brave handoff, crash recovery, and live accessibility names are validated; other browsers, large-queue responsiveness, and full desktop/accessibility validation remain in progress. See the [support matrix](docs/support-matrix.md) and [release notes](CHANGELOG.md).

## What it does

- **Manage downloads:** queue, pause/resume supported direct transfers, retry, cancel, recover interrupted work, and control concurrent downloads, a global direct-download speed limit, scheduled starts, and mirror failover URLs.
- **Capture from browsers:** Firefox and Chromium-family extensions hand off links, scan the current tab on request, and automatically observe media-related HTTP(S) responses in the background after the extension is installed with its all-sites permission.
- **Inspect streams:** review HLS variants, alternate audio/subtitle playlists, and DASH representations before choosing a stream.
- **Download media:** direct HTTP(S) transfers run natively; HLS/DASH downloads use optional FFmpeg integration.
- **Keep track:** search and filter local download history, verify checksums, view progress and ETA, and receive optional desktop notifications.
- **Automate:** use the `mediagrab` command or the session-scoped D-Bus API to add URLs and control queue items.

## Browser integration

The browser extensions support manual link/page handoff, user-triggered tab scanning, and automatic background observation of media-related HTTP(S) responses. The extensions request all-HTTP(S)-sites access at installation so this observation can run; it is not an off-by-default feature or a separate popup toggle. Detected candidates are reviewed in the browser or the app's inbox; **detection never starts a download automatically**. Only an explicit user action sends a candidate to the app.

Background observation classifies response URLs and Content-Type headers, deduplicates candidates per tab, and keeps them in browser-session storage. The extension does not read request headers, request bodies, response bodies, cookies, or authorization headers. Private-window access is controlled by the browser's own extension permission. See the [browser installation guide](docs/browser-native-host-installer.md) and [privacy guide](docs/privacy.md).

## Installation

### Fedora 45 (recommended packaged install)

Download the RPM attached to the [latest release](https://github.com/SakibShahariar/MediaGrab/releases/latest), then install it with DNF:

```sh
curl -LO https://github.com/SakibShahariar/MediaGrab/releases/download/v0.1.0/mediagrab-0.1.0-1.fc45.noarch.rpm
sudo dnf install ./mediagrab-0.1.0-1.fc45.noarch.rpm
```

Launch **MediaGrab** from the GNOME app grid, or run:

```sh
mediagrab
```

The RPM is built for Fedora 45. Other Fedora releases and Linux distributions are not yet packaged or validated. Flatpak is not currently available.

### Install from source

For Fedora 45, install the system dependencies first:

```sh
sudo dnf install git python3 python3-devel python3-gobject gtk4 libadwaita ffmpeg-free
```

Then clone and install MediaGrab in a virtual environment that can access the system GTK/PyGObject bindings:

```sh
git clone https://github.com/SakibShahariar/MediaGrab.git
cd MediaGrab
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install .
mediagrab
```

The source install requires Python 3.11 or newer, GTK 4, libadwaita, and PyGObject. FFmpeg is optional and is used for HLS/DASH stream downloads. On other distributions, install the equivalent system packages using that distribution's package manager before running the Python installation steps.

### Set up browser integration

The browser extensions are not silently installed into browser profiles. Use the guided installer to register the native messaging host and print the exact extension-loading steps.

For a source install, from the repository root:

```sh
python scripts/install_browser_integration.py --browser both
```

Choose a single browser when preferred: `--browser firefox`, `--browser chromium`, `--browser chrome`, `--browser brave`, `--browser vivaldi`, or `--browser edge`. The installer registers the native host and tells you how to load the matching extension. Firefox's temporary add-on flow must be repeated after browser restarts; permanent Firefox distribution requires a signed extension package.

For the Fedora RPM, use the same guided installer installed with the package:

```sh
python3 /usr/share/mediagrab/install_browser_integration.py --browser firefox
```

Use `--browser brave` (or another Chromium-family browser) for Chromium-based browsers. The RPM includes the extension files under `/usr/share/mediagrab/browser-extension/`. If the browser was already open during registration, restart it before loading the extension; reload Firefox's temporary add-on after each restart. Use `--uninstall` with the same browser selection to remove native-host registrations; this does not remove the extension from the browser.

The extension's all-sites permission is needed for its automatic response observation; detection does not start downloads without your action. See the [browser installation guide](docs/browser-native-host-installer.md) for custom IDs, Zen setup, and removal details.

## Quick use

Once MediaGrab is installed, the command-line client can send work to the running desktop application:

```sh
mediagrab --help
mediagrab --add-url 'https://example.test/video.mp4'
mediagrab --list
mediagrab --status
```

Queue IDs are positional and can change when items are removed; run `mediagrab --list` before controlling a specific item. The CLI and D-Bus interface use the same URL validation and queue-state checks.

To inspect a stream manifest without adding it to the queue:

```sh
mediagrab-inspect 'https://example.test/path/master.m3u8'
mediagrab-inspect 'https://example.test/path/manifest.mpd'
```

## Important limitations

- Not every website or protected stream is supported. MediaGrab does not bypass DRM or access controls.
- Pause/resume is supported for direct HTTP(S) downloads; FFmpeg-backed HLS/DASH transfers cannot currently be paused.
- Stream capture depends on the site's delivery method and may require authentication or site-specific behavior that MediaGrab does not provide.

## Development

The project is organized into the GTK application and download core (`app/`), browser extensions (`browser-extension/`), native messaging bridge (`native-host/`), documentation (`docs/`), and automated tests (`tests/`).

An optional [GNOME Quick Settings extension](docs/gnome-quick-settings.md) shows queue counts and launches the app. See [development setup and workflow](docs/development.md), [contributing guidelines](CONTRIBUTING.md), and the [support matrix](docs/support-matrix.md) for setup, testing, and validation details.

## Privacy and safety

Download history, queue data, settings, and diagnostics are stored locally. Diagnostic logs redact sensitive values and are bounded; no remote telemetry or automatic diagnostics upload is implemented. Browser response observation starts automatically when the extension is installed with its all-sites permission. It records only response URLs and Content-Type metadata, and detected candidates remain in browser-session storage. No candidate is sent to the app and no download starts without an explicit user action. See the [browser guide](docs/browser-native-host-installer.md) and [privacy guide](docs/privacy.md) for details.

MediaGrab also supports trusted Python site-extractor plugins through the `mediagrab.extractors` entry-point group. Plugins run with the user's permissions and are **not sandboxed**; install only plugins you trust. See the [plugin API documentation](docs/development.md#site-extractor-plugin-api) and the [user-facing privacy guide](docs/privacy.md).

## Roadmap

Fedora packaging, Firefox/Brave handoff, and crash recovery have been validated on Fedora 45. Remaining priorities:

- [Complete browser end-to-end validation](https://github.com/SakibShahariar/MediaGrab/issues/14) (other browsers, extension updates, host restarts)
- [Validate other Chromium-family browsers](https://github.com/SakibShahariar/MediaGrab/issues/12)
- [Verify large-queue responsiveness](https://github.com/SakibShahariar/MediaGrab/issues/1)
- [Validate HLS behavior with real-world samples](https://github.com/SakibShahariar/MediaGrab/issues/3)
- [Finish accessibility and localization validation](https://github.com/SakibShahariar/MediaGrab/issues/40)

## License

GNU General Public License v3.0 or later. See [LICENSE](LICENSE).
