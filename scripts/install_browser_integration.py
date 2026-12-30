#!/usr/bin/env python3
"""Set up MediaGrab's native browser bridge and stage/install its extension."""
from __future__ import annotations

import argparse
import configparser
import json
import os
import shlex
import shutil
import tempfile
import zipfile
from pathlib import Path

try:
    from .install_native_host import (
        BROWSER_CHOICES,
        CHROMIUM_EXTENSION_ID,
        FIREFOX_ID,
        main as install_native_host_main,
    )
except ImportError:  # Direct execution from the scripts directory.
    from install_native_host import (
        BROWSER_CHOICES,
        CHROMIUM_EXTENSION_ID,
        FIREFOX_ID,
        main as install_native_host_main,
    )

ROOT = Path(__file__).resolve().parent
EXTENSION_ROOTS = (ROOT / "browser-extension", ROOT.parent / "browser-extension")
GUIDED_BROWSER_CHOICES = (*BROWSER_CHOICES[:-1], "zen", "both")
EXTENSION_INSTALL_ROOT = Path.home() / ".local/share/mediagrab/browser-extension"

class TerminalUI:
    """Compact, dependency-free terminal styling for the guided installer."""
    def __init__(self) -> None:
        self.color = os.isatty(1) and os.environ.get("NO_COLOR") is None
    def paint(self, value: str, code: str) -> str:
        return f"\033[{code}m{value}\033[0m" if self.color else value
    def title(self, subtitle: str) -> None:
        print()
        print(self.paint("  MediaGrab", "1;36") + "  /  Browser integration")
        print(self.paint("  " + "─" * 42, "90"))
        print("  " + subtitle)
        print()
    def section(self, number: str, heading: str) -> None:
        print(self.paint(f"  {number}  {heading}", "1;36"))
    def detail(self, label: str, value: str) -> None:
        print(f"      {self.paint(label, '2')}: {value}")
    def success(self, message: str) -> None:
        print(f"  {self.paint('✓', '1;32')} {message}")
    def note(self, message: str) -> None:
        print(f"  {self.paint('i', '1;34')} {message}")



def extension_directory(browser: str) -> Path:
    """Find the bundled extension source for a browser family."""
    folder = "firefox" if browser in {"firefox", "zen"} else "chromium"
    for root in EXTENSION_ROOTS:
        candidate = root / folder
        if (candidate / "manifest.json").is_file():
            return candidate
    return EXTENSION_ROOTS[0] / folder


def staged_extension_directory(browser: str) -> Path:
    """Return a stable per-user copy, independent of the source checkout."""
    folder = "firefox" if browser in {"firefox", "zen"} else "chromium"
    return EXTENSION_INSTALL_ROOT / folder


def stage_extension(browser: str) -> Path:
    source = extension_directory(browser)
    if not (source / "manifest.json").is_file():
        raise FileNotFoundError(f"MediaGrab {browser} extension is missing: {source}")
    destination = staged_extension_directory(browser)
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, destination, dirs_exist_ok=True)
    return destination


def discover_zen_profile(zen_root: Path, explicit: Path | None = None) -> Path:
    """Find the default Zen profile without assuming a generated profile name."""
    if explicit:
        profile = explicit.expanduser().resolve()
        if not (profile / "extensions.json").is_file():
            raise FileNotFoundError(f"Not a Zen profile (extensions.json missing): {profile}")
        return profile

    profiles_file = zen_root / "profiles.ini"
    parser = configparser.ConfigParser()
    if profiles_file.is_file():
        parser.read(profiles_file, encoding="utf-8")
        for section in parser.sections():
            if section.lower().startswith("install"):
                default_path = parser[section].get("Default")
                if default_path:
                    candidate = Path(default_path)
                    if not candidate.is_absolute():
                        candidate = zen_root / candidate
                    candidate = candidate.expanduser().resolve()
                    if (candidate / "extensions.json").is_file():
                        return candidate

        profiles: list[tuple[Path, bool]] = []
        for section in parser.sections():
            if not section.lower().startswith("profile"):
                continue
            value = parser[section].get("Path")
            if not value:
                continue
            candidate = Path(value)
            if parser[section].getboolean("IsRelative", fallback=True):
                candidate = zen_root / candidate
            candidate = candidate.expanduser().resolve()
            if (candidate / "extensions.json").is_file():
                profiles.append((candidate, parser[section].getboolean("Default", fallback=False)))
        defaults = [path for path, is_default in profiles if is_default]
        if len(defaults) == 1:
            return defaults[0]
        if len(profiles) == 1:
            return profiles[0][0]
        if len(profiles) > 1:
            choices = ", ".join(str(path) for path, _ in profiles)
            raise ValueError(
                "Multiple Zen profiles were found; select one with --profile. "
                f"Available profiles: {choices}"
            )

    candidates = sorted({
        metadata.parent
        for pattern in ("*/extensions.json", "Profiles/*/extensions.json")
        for metadata in zen_root.glob(pattern)
        if metadata.is_file()
    }) if zen_root.is_dir() else []
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        choices = ", ".join(str(path) for path in candidates)
        raise ValueError(
            "Multiple Zen profiles were found; select one with --profile. "
            f"Available profiles: {choices}"
        )
    raise FileNotFoundError(
        f"No Zen profile found under {zen_root}. Start Zen once to create a profile, "
        "then rerun this installer or pass --profile /path/to/profile."
    )


def browser_profile_root(browser: str) -> Path:
    """Return the profile container for a supported browser."""
    if browser == "zen":
        return Path.home() / ".zen"
    if browser == "firefox":
        return Path.home() / ".mozilla" / "firefox"
    try:
        from .install_native_host import browser_config_root
    except ImportError:
        from install_native_host import browser_config_root
    return browser_config_root(browser)


def discover_browser_profiles(browser: str) -> list[tuple[str, Path, bool]]:
    """Discover Firefox-style or Chromium-family profiles."""
    root = browser_profile_root(browser)
    found: list[tuple[str, Path, bool]] = []
    if browser in {"firefox", "zen"}:
        parser = configparser.ConfigParser()
        ini = root / "profiles.ini"
        if ini.is_file():
            parser.read(ini, encoding="utf-8")
            install_defaults: set[Path] = set()
            for section in parser.sections():
                if section.lower().startswith("install") and parser[section].get("Default"):
                    candidate = Path(parser[section]["Default"])
                    if not candidate.is_absolute(): candidate = root / candidate
                    install_defaults.add(candidate.expanduser().resolve())
            for section in parser.sections():
                if not section.lower().startswith("profile"): continue
                value = parser[section].get("Path")
                if not value: continue
                candidate = Path(value)
                if parser[section].getboolean("IsRelative", fallback=True): candidate = root / candidate
                candidate = candidate.expanduser().resolve()
                if (candidate / "extensions.json").is_file():
                    default = candidate in install_defaults or parser[section].getboolean("Default", fallback=False)
                    found.append((parser[section].get("Name", candidate.name), candidate, default))
        if not found and root.is_dir():
            candidates = sorted({p.parent.resolve() for pattern in ("*/extensions.json", "Profiles/*/extensions.json") for p in root.glob(pattern) if p.is_file()})
            found = [(p.name, p, False) for p in candidates]
        return found
    state = root / "Local State"
    if not state.is_file(): return found
    try: data = json.loads(state.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError): return found
    profile_data = data.get("profile", {})
    for directory, details in profile_data.get("info_cache", {}).items():
        candidate = (root / directory).resolve()
        if (candidate / "Preferences").is_file():
            found.append((details.get("name") or directory, candidate, directory == profile_data.get("last_used")))
    return found


def choose_browser_profile(browser: str, profiles: list[tuple[str, Path, bool]]) -> Path:
    """Present discovered profiles as a compact numbered selection."""
    if not profiles:
        raise FileNotFoundError(f"No {browser.title()} profiles found. Start the browser once, then retry.")
    ui = TerminalUI()
    defaults = [i for i, item in enumerate(profiles, 1) if item[2]]
    preferred = defaults[0] if len(defaults) == 1 else None
    ui.section("1", f"Choose a {browser.title()} profile")
    for number, (name, path, default) in enumerate(profiles, 1):
        marker = "  ★ recommended" if default else ""
        print(f"      {ui.paint(str(number).rjust(2), '1;36')}  {name}{ui.paint(marker, '32')}")
        print(f"          {ui.paint(str(path), '2')}")
    if len(profiles) == 1:
        ui.note("Only one profile was found; it will be used.")
        return profiles[0][1]
    suffix = f" (Enter for {preferred})" if preferred else ""
    while True:
        answer = input(f"      Select 1–{len(profiles)}{suffix}: ").strip()
        if not answer and preferred:
            return profiles[preferred - 1][1]
        if answer.isdigit() and 1 <= int(answer) <= len(profiles):
            return profiles[int(answer) - 1][1]
        print(ui.paint("      Enter a number from the list.", "31"))


BROWSER_PROCESS_NAMES = {
    "firefox": {"firefox", "firefox-bin", "firefox-esr"},
    "zen": {"zen", "zen-bin", "zen-browser"},
    "chromium": {"chromium", "chromium-browser"},
    "chrome": {"chrome", "google-chrome", "google-chrome-stable"},
    "brave": {"brave", "brave-browser"},
    "vivaldi": {"vivaldi", "vivaldi-bin"},
    "edge": {"msedge", "microsoft-edge"},
}


def browser_is_running(browser: str) -> bool:
    """Detect a running instance of a supported browser from Linux process names."""
    names = BROWSER_PROCESS_NAMES.get(browser, set())
    proc = Path("/proc")
    if not names or not proc.is_dir():
        return False
    for comm in proc.glob("[0-9]*/comm"):
        try:
            if comm.read_text(encoding="utf-8").strip().casefold() in names:
                return True
        except OSError:
            continue
    return False


def zen_is_running() -> bool:
    """Backward-compatible Zen process check."""
    return browser_is_running("zen")


def wait_for_browser_to_close(browser: str) -> bool:
    """Wait for the user to close a running browser; return False on cancellation."""
    ui = TerminalUI()
    while browser_is_running(browser):
        ui.section("!", f"{browser.title()} is still running")
        ui.note("MediaGrab must update the browser profile while the browser is closed.")
        print("      Close the browser completely, then choose Retry.")
        print("      [R] Retry     [C] Cancel")
        try:
            answer = input("      Your choice: ").strip().casefold()
        except (EOFError, KeyboardInterrupt):
            print()
            ui.note("Setup cancelled. No browser profile was changed.")
            return False
        if answer in {"c", "cancel", "q", "quit"}:
            ui.note("Setup cancelled. No browser profile was changed.")
            return False
        if answer not in {"r", "retry", ""}:
            print(ui.paint("      Enter R to check again or C to cancel.", "31"))
    return True


ZEN_USERJS_BEGIN = "// >>> MediaGrab Zen extension settings >>>"
ZEN_USERJS_END = "// <<< MediaGrab Zen extension settings <<<"
ZEN_EXTENSION_PREFS = {
    "xpinstall.signatures.required": False,
    "extensions.autoDisableScopes": 14,
    "extensions.startupScanScopes": 1,
}


def _managed_userjs_block() -> str:
    lines = [ZEN_USERJS_BEGIN]
    lines.extend(
        f'user_pref("{name}", {json.dumps(value)});'
        for name, value in ZEN_EXTENSION_PREFS.items()
    )
    lines.append(ZEN_USERJS_END)
    return "\n".join(lines) + "\n"


def _replace_managed_userjs_block(profile: Path, install: bool) -> None:
    """Update only MediaGrab's marked user.js block; preserve all user settings."""
    path = profile / "user.js"
    original = path.read_text(encoding="utf-8") if path.exists() else ""
    import re
    pattern = re.escape(ZEN_USERJS_BEGIN) + r".*?" + re.escape(ZEN_USERJS_END) + r"\n?"
    remaining = re.sub(pattern, "", original, flags=re.S)
    if install:
        if remaining and not remaining.endswith("\n"):
            remaining += "\n"
        updated = remaining + _managed_userjs_block()
    else:
        updated = remaining
    if updated == original:
        return
    if updated.strip():
        fd, temporary = tempfile.mkstemp(prefix=".mediagrab-userjs-", dir=profile, text=True)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(updated)
                stream.flush()
                os.fsync(stream.fileno())
            if path.exists():
                shutil.copystat(path, temporary)
            Path(temporary).replace(path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
    else:
        path.unlink(missing_ok=True)


def _pack_zen_extension(source: Path, destination: Path) -> None:
    """Create a profile-sideloadable XPI without changing the source tree."""
    manifest_path = source / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    gecko = (manifest.get("browser_specific_settings") or {}).get("gecko") or {}
    ext_id = gecko.get("id") or ((manifest.get("applications") or {}).get("gecko") or {}).get("id")
    if ext_id != FIREFOX_ID:
        raise ValueError(
            f"Zen extension manifest must declare Gecko ID {FIREFOX_ID!r}; got {ext_id!r}"
        )
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".xpi", dir=destination.parent
    )
    os.close(fd)
    try:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(source.rglob("*")):
                relative = path.relative_to(source)
                if not path.is_file() or any(
                    part in {".git", "__pycache__"} for part in relative.parts
                ):
                    continue
                archive.write(path, relative.as_posix())
        Path(temporary).replace(destination)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def install_zen_extension(profile: Path, source: Path) -> None:
    """Install through Zen's profile XPI scan; never edit extensions.json."""
    profile = profile.expanduser().resolve()
    if not (profile / "extensions.json").is_file():
        raise FileNotFoundError(f"Not a Zen profile (extensions.json missing): {profile}")
    destination = profile / "extensions" / f"{FIREFOX_ID}.xpi"
    _pack_zen_extension(source, destination)
    _replace_managed_userjs_block(profile, install=True)


def remove_zen_extension(profile: Path) -> None:
    """Remove MediaGrab; retain shared sideload prefs while other profile XPIs remain."""
    profile = profile.expanduser().resolve()
    extension_dir = profile / "extensions"
    (extension_dir / f"{FIREFOX_ID}.xpi").unlink(missing_ok=True)
    other_xpis = [
        path for path in extension_dir.glob("*.xpi")
        if path.name != f"{FIREFOX_ID}.xpi"
    ]
    if not other_xpis:
        _replace_managed_userjs_block(profile, install=False)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Set up MediaGrab's native browser connection and extension."
    )
    parser.add_argument("--browser", choices=GUIDED_BROWSER_CHOICES, default="both")
    parser.add_argument("--extension-id", default=CHROMIUM_EXTENSION_ID)
    parser.add_argument("--host-path")
    parser.add_argument("--config-root", type=Path)
    parser.add_argument("--profile", type=Path, help="Explicit profile directory for a single selected browser")
    parser.add_argument("--uninstall", action="store_true")
    args = parser.parse_args(argv)

    if args.browser == "zen" and args.config_root:
        parser.error("Zen uses ~/.zen automatically; use --profile to select its profile")
    if args.profile and args.browser == "both":
        parser.error("--profile requires selecting one browser; it cannot target both browsers")
    if args.config_root and args.browser == "both":
        parser.error("--config-root can only be used with one --browser")

    ui = TerminalUI()
    ui.title("Connect your browser to MediaGrab")
    ui.note("This setup registers the local bridge and prepares the browser extension.")
    print("  Browser: " + args.browser.title())
    print("  Mode: " + ("Remove integration" if args.uninstall else "Install integration"))
    print()
    zen_root = Path.home() / ".zen"
    zen_profile = None
    selected_profiles: dict[str, Path] = {}
    staged_zen_extension = None
    staged_directories: dict[str, Path] = {}
    browsers = ("firefox", "chromium") if args.browser == "both" else (args.browser,)
    for browser in browsers:
        if not wait_for_browser_to_close(browser):
            return 1
    if not args.uninstall or args.browser == "zen":
        try:
            for browser in browsers:
                profiles = discover_browser_profiles(browser)
                if args.profile:
                    selected = args.profile.expanduser().resolve()
                    valid_markers = ("extensions.json",) if browser in {"firefox", "zen"} else ("Preferences",)
                    if not any(path.resolve() == selected for _, path, _ in profiles) and not any((selected / marker).is_file() for marker in valid_markers):
                        raise FileNotFoundError(f"Selected {browser} profile is not valid: {selected}")
                else:
                    selected = choose_browser_profile(browser, profiles)
                selected_profiles[browser] = selected
            if not args.uninstall:
                staged_directories = {browser: stage_extension(browser) for browser in browsers}
        except (OSError, ValueError, EOFError) as exc:
            parser.error(str(exc) or "Profile selection was cancelled.")
    zen_profile = selected_profiles.get("zen")
    staged_zen_extension = staged_directories.get("zen")
    native_browser = "firefox" if args.browser == "zen" else args.browser
    config_root = args.config_root or (zen_root if args.browser == "zen" else None)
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
    if result:
        return result

    if args.browser == "zen":
        if zen_profile:
            try:
                if args.uninstall:
                    remove_zen_extension(zen_profile)
                    ui.success("Removed MediaGrab XPI and its managed user.js settings from the selected Zen profile.")
                    ui.detail("Profile", str(zen_profile))
                else:
                    assert staged_zen_extension is not None
                    install_zen_extension(zen_profile, staged_zen_extension)
                    ui.success(f"Packaged MediaGrab into the Zen profile: {zen_profile / 'extensions' / (FIREFOX_ID + '.xpi')}")
                    ui.note("Restart Zen to load the profile-installed extension. This does not edit extensions.json.")
                    ui.note("Three marked user.js preferences enable profile sideloading; all other preferences are preserved.")
            except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
                print(f"Zen extension setup failed: {exc}")
                return 1
        return 0

    if args.uninstall:
        return 0

    ui.success("Native browser connection registered.")
    ui.success("Extension files copied to a stable per-user location.")
    ui.section("2", "Finish extension setup")
    ui.note("Browser security requires one manual load/approval step for unpacked extensions.")
    for index, browser in enumerate(browsers, 1):
        directory = staged_directories[browser]
        profile = selected_profiles[browser]
        ui.section(f"{index + 2}", browser.title())
        ui.detail("Selected profile", str(profile))
        if browser == "firefox":
            print("      1. Close Firefox completely.")
            print("      2. Launch this profile:")
            print(f"         firefox --no-remote --profile {shlex.quote(str(profile))}")
            print("      3. Open about:debugging#/runtime/this-firefox.")
            print("      4. Choose “Load Temporary Add-on…” and select:")
            print(f"         {directory / 'manifest.json'}")
            ui.note("Firefox temporary add-ons are removed when Firefox restarts.")
        else:
            executable = {
                "chromium": "chromium",
                "chrome": "google-chrome",
                "brave": "brave-browser",
                "vivaldi": "vivaldi",
                "edge": "microsoft-edge",
            }[browser]
            print("      1. Close the browser completely.")
            print("      2. Launch the selected profile:")
            print(f"         {executable} --user-data-dir={shlex.quote(str(profile.parent))} "
                  f"--profile-directory={shlex.quote(profile.name)}")
            print("      3. Open the extensions page and enable Developer mode.")
            print("      4. Choose “Load unpacked” and select:")
            print(f"         {directory}")
            ui.detail("Expected native host extension ID", args.extension_id)
    ui.note("Restart the browser after completing the extension load step.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
