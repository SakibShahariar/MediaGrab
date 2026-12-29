# Browser Integration Installer

Use the guided installer to register MediaGrab's native-messaging host and get the extension-loading instructions in one step. It does not silently modify browser profiles or bypass browser extension security.

## Guided setup

From the repository root, after installing MediaGrab:

```sh
python scripts/install_browser_integration.py --browser both
```

Choose `firefox`, `zen`, `chromium`, `chrome`, `brave`, `vivaldi`, or `edge` instead of `both` to configure only one browser. Zen is handled through the Firefox-compatible extension API, with its native-host registration automatically placed in `~/.zen`. The script registers the native host using the existing native-host installer, then prints the extension directory and the steps for loading it.

For a Fedora RPM installation, use:

```sh
python3 /usr/share/mediagrab/install_browser_integration.py --browser firefox
```

The RPM ships the extension files under `/usr/share/mediagrab/browser-extension/`. Use `--browser brave` or another Chromium-family browser for Chromium extensions.

If a browser was already running during native-host registration, restart it before loading the extension. Firefox's `about:debugging` temporary-add-on flow is temporary and must be repeated after Firefox restarts. A permanently installed Firefox add-on requires a signed distribution package; this script does not attempt to bypass Firefox's signing requirements. Chromium-family browsers require Developer mode and the Load unpacked action unless the extension is distributed through a supported store or managed deployment.

To remove the native-host registration, pass `--uninstall` with the same browser selection:

```sh
python scripts/install_browser_integration.py --browser both --uninstall
```

This removes only MediaGrab's native-messaging registration files. It does not uninstall the desktop application or remove the extension from the browser.

## Advanced native-host options

The lower-level `install_native_host.py` script remains available for advanced setups:

- `--extension-id` overrides the committed Chromium extension ID.
- `--host-path` selects a non-standard native host executable.
- `--config-root` targets a custom browser configuration root (for Zen, use `--browser firefox --config-root ~/.zen`).
- `--uninstall` removes only the native host registration.

The installer creates per-user registration files, validates that the native host is executable, writes the manifest atomically, and restricts the registration directory and manifest permissions. See the browser-specific path and sandbox limitations below for details.

## Install

From the repository root, after installing MediaGrab into the Python environment you want to use:

```fish
python -m pip install --editable ".[test]"
python scripts/install_native_host.py --browser firefox
```

For Chromium-family browsers, load `browser-extension/chromium` as an unpacked extension. Its manifest contains a committed public key, so the extension ID is stable: `mblmpbogjdhlipmpfhiihmoobomfedpe`. Pass it explicitly only if you rebuilt the extension with a different key:

```fish
python scripts/install_native_host.py --browser chromium --extension-id mblmpbogjdhlipmpfhiihmoobomfedpe
python scripts/install_native_host.py --browser chrome --extension-id mblmpbogjdhlipmpfhiihmoobomfedpe
python scripts/install_native_host.py --browser brave --extension-id mblmpbogjdhlipmpfhiihmoobomfedpe
python scripts/install_native_host.py --browser vivaldi --extension-id mblmpbogjdhlipmpfhiihmoobomfedpe
python scripts/install_native_host.py --browser edge --extension-id mblmpbogjdhlipmpfhiihmoobomfedpe
```

For Firefox and Chromium, pass both settings:

```fish
python scripts/install_native_host.py --browser both --extension-id mblmpbogjdhlipmpfhiihmoobomfedpe
```

Firefox uses the fixed ID `mediagrab@github.com`. The Chromium-family ID defaults to the committed extension key above; a custom `--extension-id` must be exactly 32 lowercase letters from `a` to `p`. The installer locates `mediagrab-native-host` on `PATH`; use `--host-path /absolute/path/to/mediagrab-native-host` if necessary. It refuses to register a missing or non-executable host.

The default user-level Linux registration directories are:

| Browser | Registration directory |
|---|---|
| Firefox | `~/.mozilla/native-messaging-hosts/` |
| Chromium | `~/.config/chromium/NativeMessagingHosts/` |
| Google Chrome | `~/.config/google-chrome/NativeMessagingHosts/` |
| Brave | `~/.config/BraveSoftware/Brave-Browser/NativeMessagingHosts/` |
| Vivaldi | `~/.config/vivaldi/NativeMessagingHosts/` |
| Microsoft Edge | `~/.config/microsoft-edge/NativeMessagingHosts/` |

For Chromium-family browsers, `XDG_CONFIG_HOME` is respected when set to an absolute path. Microsoft Edge uses its documented Linux per-user location under `~/.config/microsoft-edge/NativeMessagingHosts/` ([Microsoft documentation](https://learn.microsoft.com/en-us/microsoft-edge/extensions-chromium/developer-guide/native-messaging)). The visible `--config-root /absolute/path` option can target a custom Chromium-family profile or sandbox-specific configuration directory; sandbox visibility and native-messaging permissions still depend on the browser package. Firefox uses its standard `~/.mozilla` location. The registration directory is owner-only and the manifest is mode `0600`. Existing registration files with the same MediaGrab host name are replaced.

**Packaging limitations:** Vivaldi's Snap and Flatpak packages do not expose the Native Messaging API; use the native Linux package. Brave Flatpak sandbox registration has not been validated. Browser-specific directories are implemented, but successful end-to-end handoff still needs testing in each installed browser.

## Zen Browser (permanent extension)

Zen uses its own profile at `~/.zen` and its own native-messaging directory. Register the host with:

```fish
python scripts/install_native_host.py --browser firefox --config-root ~/.zen
```

Zen's default profile is `~/.zen/xm5pwzyv.test`. To install the unpacked Firefox extension permanently instead of reloading it on every restart:

```fish
python scripts/install_zen_extension.py
```

The script registers `browser-extension/firefox` in that profile's `extensions.json`. Zen ships with unsigned add-ons enabled, so no signing is needed. Restart Zen after installing or after changing extension source files. Do not move or delete the repository while the extension is registered.

## Remove

```fish
python scripts/install_native_host.py --browser firefox --uninstall
python scripts/install_native_host.py --browser chromium --uninstall
python scripts/install_native_host.py --browser chrome --uninstall
python scripts/install_native_host.py --browser brave --uninstall
python scripts/install_native_host.py --browser vivaldi --uninstall
python scripts/install_native_host.py --browser edge --uninstall
```

Uninstalling the registration does not remove MediaGrab, its extension, the download queue, or downloaded files. Restart the browser after installing or removing a registration.
