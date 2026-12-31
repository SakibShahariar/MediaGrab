"""Keep the shipped browser manifests aligned with the native host."""
import json
import re
import tomllib
from pathlib import Path

from mediagrab import __version__

from mediagrab.native_host import HOST_NAME

ROOT = Path(__file__).parents[1]


def test_firefox_manifest_declares_native_messaging_and_stable_id() -> None:
    manifest = json.loads((ROOT / "browser-extension/firefox/manifest.json").read_text())
    assert "nativeMessaging" in manifest["permissions"]
    assert manifest["browser_specific_settings"]["gecko"]["id"] == "mediagrab@github.com"


def test_chromium_manifest_uses_service_worker_and_native_messaging() -> None:
    manifest = json.loads((ROOT / "browser-extension/chromium/manifest.json").read_text())
    assert manifest["manifest_version"] == 3
    assert manifest["background"]["service_worker"] == "background.js"
    assert "nativeMessaging" in manifest["permissions"]


def test_native_host_templates_use_matching_name_and_expected_allowlist() -> None:
    firefox = json.loads((ROOT / f"native-host/{HOST_NAME}.json.example").read_text())
    chromium = json.loads((ROOT / "native-host/chromium-host.json.example").read_text())
    assert firefox["name"] == chromium["name"] == HOST_NAME
    assert firefox["allowed_extensions"] == ["mediagrab@github.com"]
    assert "REPLACE_WITH_EXTENSION_ID" in chromium["allowed_origins"][0]


def test_native_host_name_is_valid_for_chromium_browsers() -> None:
    # Chromium docs: lower-case alphanumerics, underscores, and dots only;
    # uppercase letters make sendNativeMessage fail before manifest lookup.
    assert re.fullmatch(r"[a-z0-9_]+(\.[a-z0-9_]+)+", HOST_NAME)


def test_all_extension_scripts_use_the_shared_host_name() -> None:
    scripts = [
        ROOT / "browser-extension/chromium/background.js",
        ROOT / "browser-extension/chromium/popup.js",
        ROOT / "browser-extension/firefox/background.js",
        ROOT / "browser-extension/firefox/popup.js",
        ROOT / "browser-extension/shared/background.js",
    ]
    for script in scripts:
        text = script.read_text()
        assert HOST_NAME in text, script
        assert "io.github.SakibShahariar.MediaGrab" not in text, script



def test_firefox_background_uses_promise_based_browser_apis() -> None:
    script = (ROOT / "browser-extension/firefox/background.js").read_text()
    assert "browser.contextMenus.removeAll()" in script
    assert "browser.runtime.sendNativeMessage(HOST_NAME" in script
    assert "removeAll(()" not in script
    assert "sendNativeMessage(HOST_NAME, {" in script


def test_browser_extensions_ship_the_shared_app_icon() -> None:
    chromium = json.loads((ROOT / "browser-extension/chromium/manifest.json").read_text())
    firefox = json.loads((ROOT / "browser-extension/firefox/manifest.json").read_text())
    expected = {
        "16": "icons/mediagrab-16.png",
        "32": "icons/mediagrab-32.png",
        "48": "icons/mediagrab-48.png",
    }
    assert chromium["action"]["default_icon"] == expected
    assert firefox["browser_action"]["default_icon"] == expected
    for icon in expected.values():
        assert (ROOT / "browser-extension/chromium" / icon).is_file()
        assert (ROOT / "browser-extension/firefox" / icon).is_file()


def test_desktop_version_sources_and_packaging_metadata_stay_aligned() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    spec = (ROOT / "packaging/rpm/mediagrab.spec").read_text(encoding="utf-8")
    firefox = json.loads((ROOT / "browser-extension/firefox/manifest.json").read_text(encoding="utf-8"))
    chromium = json.loads((ROOT / "browser-extension/chromium/manifest.json").read_text(encoding="utf-8"))
    assert project["project"]["version"] == __version__
    assert firefox["version"] == chromium["version"] == __version__
    assert re.search(r"^Version:\s+" + re.escape(__version__) + r"$", spec, re.MULTILINE)
    workflow = (ROOT / ".github/workflows/fedora-rpm.yml").read_text(encoding="utf-8")
    assert 'tomllib.load(open("pyproject.toml", "rb"))["project"]["version"]' in workflow
