# MediaGrab

[![Latest release](https://img.shields.io/github/v/release/SakibShahariar/MediaGrab)](https://github.com/SakibShahariar/MediaGrab/releases/latest)

A native Linux download manager with browser-to-desktop media capture. Built with GTK4 and libadwaita.

MediaGrab helps you manage downloads, capture media links from your browser, and inspect HLS/DASH streams before downloading.

## Features

- **Download management** — queue, pause/resume supported downloads, retry, cancel, and recover interrupted transfers.
- **Browser capture** — send links from Firefox and Chromium-based browsers, scan the current tab, or detect media responses in the background.
- **Stream inspection** — review available HLS and DASH video, audio, and subtitle options.
- **Download history** — search past downloads, check progress, and verify file checksums.
- **Command line** — add URLs and manage the queue with `mediagrab`.

Detection never starts a download by itself. You choose what to send to MediaGrab.

## Install

### Fedora 45

Download the RPM from the [latest release](https://github.com/SakibShahariar/MediaGrab/releases/latest), then install it:

```sh
sudo dnf install ./mediagrab-*.fc45.noarch.rpm
```

Open **MediaGrab** from the app grid, or run `mediagrab` in a terminal.

### From source

On Fedora 45, install the required system packages:

```sh
sudo dnf install git python3 python3-devel python3-gobject gtk4 libadwaita ffmpeg-free
```

Then install MediaGrab:

```sh
git clone https://github.com/SakibShahariar/MediaGrab.git
cd MediaGrab
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
python -m pip install .
mediagrab
```

Source installation requires Python 3.11 or newer. FFmpeg is optional and is used for HLS/DASH downloads.

## Connect your browser

Browser extensions need a small native-messaging host so they can communicate with the desktop app. After installing MediaGrab, run the guided setup from the source folder:

```sh
python scripts/install_browser_integration.py --browser both
```

Choose one browser with `--browser firefox`, `--browser zen`, `--browser brave`, `--browser chrome`, `--browser chromium`, `--browser vivaldi`, or `--browser edge`.

For the Fedora RPM, run:

```sh
python3 /usr/share/mediagrab/install_browser_integration.py --browser both
```

The installer finds your browser profiles and lets you choose where to set up the extension. It marks the likely default profile as a suggestion, shows the exact profile path, and supports `--profile /path/to/profile` when configuring one browser. Native messaging is registered once per browser; Firefox and Chromium-family browsers still require their normal extension-loading approval.

See the [browser setup guide](docs/browser-native-host-installer.md) for browser-specific steps and removal instructions.

## Quick start

Add a direct download from a terminal:

```sh
mediagrab --add-url 'https://example.test/video.mp4'
```

See available commands:

```sh
mediagrab --help
```

To inspect a stream without adding it to the queue:

```sh
mediagrab-inspect 'https://example.test/path/master.m3u8'
```

## Before you start

- MediaGrab is currently packaged and validated for **Fedora 45**. Other distributions are not yet packaged or fully validated.
- Not every website or protected stream is supported. MediaGrab does not bypass DRM or access controls.
- Pause/resume is available for direct HTTP(S) downloads, but not currently for FFmpeg-backed HLS/DASH transfers.
- Browser background detection needs the extension's all-sites permission. It observes response URLs and Content-Type metadata; it does not read page contents, cookies, or request/response bodies.

## Help and project information

- [Browser setup and troubleshooting](docs/browser-native-host-installer.md)
- [Supported features and validation status](docs/support-matrix.md)
- [ClintGecko stream-handling research and implementation comparison](docs/research/clintgecko-stream-handling.md)
- [Privacy details](docs/privacy.md)
- [Development guide](docs/development.md)
- [Release history](CHANGELOG.md)
- [Report a bug or request a feature](https://github.com/SakibShahariar/MediaGrab/issues)

## Project status

MediaGrab is currently pre-1.0. The desktop queue, direct downloads, browser handoff, and HLS/DASH inspection are implemented. Some browser compatibility, large-queue performance, and full accessibility validation are still in progress. See the [support matrix](docs/support-matrix.md) for current details.

## License

GNU General Public License v3.0 or later. See [LICENSE](LICENSE).
