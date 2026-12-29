#!/usr/bin/env python3
"""Set up MediaGrab's native browser bridge and print extension-loading steps."""
from __future__ import annotations

import argparse
from pathlib import Path

try:
    from .install_native_host import (
        BROWSER_CHOICES,
        CHROMIUM_EXTENSION_ID,
        main as install_native_host_main,
    )
except ImportError:  # Direct execution from the scripts directory.
    from install_native_host import (
        BROWSER_CHOICES,
        CHROMIUM_EXTENSION_ID,
        main as install_native_host_main,
    )

ROOT = Path(__file__).resolve().parent
EXTENSION_ROOTS = (ROOT / "browser-extension", ROOT.parent / "browser-extension")
GUIDED_BROWSER_CHOICES = (*BROWSER_CHOICES[:-1], "zen", "both")


def extension_directory(browser: str) -> Path:
    folder = "firefox" if browser in {"firefox", "zen"} else "chromium"
    for root in EXTENSION_ROOTS:
        candidate = root / folder
        if (candidate / "manifest.json").is_file():
            return candidate
    return EXTENSION_ROOTS[0] / folder


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Register MediaGrab with a browser and show the extension setup steps."
    )
    parser.add_argument("--browser", choices=GUIDED_BROWSER_CHOICES, default="both")
    parser.add_argument("--extension-id", default=CHROMIUM_EXTENSION_ID)
    parser.add_argument("--host-path")
    parser.add_argument("--config-root", type=Path)
    parser.add_argument("--uninstall", action="store_true")
    args = parser.parse_args(argv)

    if args.browser == "zen" and args.config_root:
        parser.error("Zen uses ~/.zen automatically; do not pass --config-root")
    if args.config_root and args.browser == "both":
        parser.error("--config-root can only be used with one --browser")

    native_browser = "firefox" if args.browser == "zen" else args.browser
    config_root = args.config_root or (Path.home() / ".zen" if args.browser == "zen" else None)
    install_args = ["--browser", native_browser]
    if args.extension_id:
        install_args.extend(["--extension-id", args.extension_id])
    if args.host_path:
        install_args.extend(["--host-path", args.host_path])
    if config_root:
        install_args.extend(["--config-root", str(config_root)])
    if args.uninstall:
        install_args.append("--uninstall")

    result = install_native_host_main(install_args)
    if result or args.uninstall:
        return result

    browsers = ("firefox", "chromium") if args.browser == "both" else (args.browser,)
    print("\nThe script registers native messaging; it does not bypass browser")
    print("security or silently modify browser profiles.")
    print("If the browser was already open during registration, restart it before")
    print("loading the extension. Reload Firefox's temporary add-on after each restart.")
    for browser in browsers:
        directory = extension_directory(browser)
        if browser == "zen":
            print("\nZen: the native host is registered in ~/.zen.")
            print("For a temporary test, open about:debugging#/runtime/this-firefox,")
            print(f"choose Load Temporary Add-on…, then select {directory / 'manifest.json'}")
            print("For permanent installation from a source checkout, run:")
            print("python scripts/install_zen_extension.py")
        elif browser == "firefox":
            print("\nFirefox: open about:debugging#/runtime/this-firefox and choose")
            print(f"Load Temporary Add-on…, then select {directory / 'manifest.json'}")
            print("Note: Firefox temporary add-ons are removed when Firefox restarts.")
        else:
            print(f"\n{browser.title()}: open the browser's extensions page, enable")
            print(f"Developer mode, choose Load unpacked, and select {directory}")
            print(f"Extension ID expected by the native host: {args.extension_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
