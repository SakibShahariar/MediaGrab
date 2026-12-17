"""Static contract tests for the automatic media capture popup."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "browser-extension"


def test_both_extensions_expose_scan_popup_with_opt_in_detection() -> None:
    for browser in ("firefox", "chromium"):
        directory = EXT / browser
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        assert {"activeTab", "scripting", "webRequest", "storage"} <= set(manifest["permissions"])
        assert "*://*/*" in manifest["permissions"]
        assert "optional_host_permissions" not in manifest
        assert "optional_permissions" not in manifest
        assert all((directory / name).is_file() for name in ("popup.html", "popup.css", "popup.js"))
        assert "default_popup" in manifest.get("action", manifest.get("browser_action", {}))


def test_popup_scan_is_user_triggered_and_redacts_secrets_in_display() -> None:
    source = (EXT / "chromium" / "popup.js").read_text(encoding="utf-8")
    assert 'scanButton.addEventListener("click"' in source
    assert "performance.getEntriesByType" in source
    assert 'display.textContent = parsed.host + " · " + sizeLabel;' in source
    assert "parsed.pathname" in source
    assert 'type = "add-candidate"' in source
    assert "MAX_CANDIDATES = 40" in source
    assert "element.currentSrc" in source
    assert 'querySelectorAll("video, audio")' in source
    assert 'querySelectorAll("track[src]")' in source
    assert 'querySelectorAll("a[href]")' in source
    assert 'path.endsWith(".m3u8")' in source
    assert 'return "Subtitle file"' in source
    assert "priority - b[1].priority" in source


def test_firefox_and_chromium_popup_implementations_stay_in_sync() -> None:
    firefox = (EXT / "firefox" / "popup.js").read_text(encoding="utf-8")
    chromium = (EXT / "chromium" / "popup.js").read_text(encoding="utf-8")
    assert firefox == chromium
    firefox_html = (EXT / "firefox" / "popup.html").read_text(encoding="utf-8")
    chromium_html = (EXT / "chromium" / "popup.html").read_text(encoding="utf-8")
    assert firefox_html == chromium_html



def test_background_detection_is_opt_in_session_only_and_header_minimal() -> None:
    for browser in ("firefox", "chromium"):
        source = (EXT / browser / "background.js").read_text(encoding="utf-8")
        assert "webRequest.onHeadersReceived.addListener" in source
        assert '"responseHeaders"' in source
        assert "storage.session" in source
        assert "tabId" in source
        assert "CANDIDATE_TTL_MS" in source
        assert "MAX_CANDIDATES = 100" in source
        assert "tabs.onRemoved" in source
        assert "permissions.onRemoved" in source
        assert "requestHeaders" not in source
        assert "filterResponseData" not in source


def test_popup_has_compact_layout_and_automatic_detection() -> None:
    source = (EXT / "chromium" / "popup.js").read_text(encoding="utf-8")
    html = (EXT / "chromium" / "popup.html").read_text(encoding="utf-8")
    css = (EXT / "chromium" / "popup.css").read_text(encoding="utf-8")
    assert 'id="toggle-detection"' not in html
    assert 'id="queue-status"' in html
    assert "api.permissions.request" not in source
    assert "api.permissions.remove" not in source
    assert "api.storage.session.get" in source
    assert "Media responses are detected as you browse." in html
    assert "getObservedCandidates(tab.id)" in source
    assert "applyBrowserTheme()" in source
    assert 'makeAction("add-url", "Download now", "Added", "download")' in source
    assert 'makeAction("add-candidate", "Send to MediaGrab", "Added", "review")' in source
    assert '"Inspect qualities"' not in source
    assert '"View stream options"' in source
    assert 'media_kind: extra.kind === "HLS playlist" ? "hls" : extra.kind === "DASH manifest" ? "dash" : undefined' in source
    assert 'kind: item.kind' in source
    assert 'loadRules().then((rules) =>' in source
    assert 'scanButton.click();' in source
    assert 'downloadAllButton.hidden = visibleCount === 0;' in source
    assert "--accent: AccentColor" in css
    assert "--accent-text: AccentColorText" in css
    assert "#d58caf" not in css
    assert "AccentColor" in css
    assert "webRequest.onHeadersReceived.addListener" not in source
    assert ".note" not in css
    assert 'makeAction("add-candidate", "View stream options", "Opening MediaGrab", "download")' in source
    assert 'makeAction("add-url", "Download now", "Added", "download")' in source
    assert "Added" in source
    assert 'display.textContent = parsed.host + " · " + sizeLabel;' in source
    assert "parsed.pathname" in source


def test_firefox_and_chromium_background_observers_share_capture_contract() -> None:
    firefox = (EXT / "firefox" / "background.js").read_text(encoding="utf-8")
    chromium = (EXT / "chromium" / "background.js").read_text(encoding="utf-8")
    for source in (firefox, chromium):
        assert "webRequest.onHeadersReceived.addListener" in source
        assert "storage.session" in source
        assert "tabId" in source
    assert "browser.contextMenus.removeAll()" in firefox
    assert "removeAll(()" not in firefox
    assert "chrome.contextMenus.removeAll(()" in chromium



def test_background_keeps_existing_context_menu_native_handoff() -> None:
    for browser in ("firefox", "chromium"):
        source = (EXT / browser / "background.js").read_text(encoding="utf-8")
        assert "contextMenus.onClicked" in source
        assert "Send link to MediaGrab" in source
        assert "sendNativeMessage" in source
        assert 'type: "add-url"' in source


def test_popup_does_not_block_browser_permitted_private_windows() -> None:
    for browser in ("firefox", "chromium"):
        source = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        assert "tab.incognito === true" not in source
        assert "Private windows are not scanned" not in source
        assert "scanTab(tab.id)" in source
    

def test_popup_filters_detected_candidates_without_reloading_scan() -> None:
    for browser in ("firefox", "chromium"):
        html = (EXT / browser / "popup.html").read_text(encoding="utf-8")
        source = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        assert 'id="candidate-filter"' in html
        assert 'filterInput.addEventListener("input", applyCandidateFilter)' in source
        assert 'node.dataset.search' in source
        assert 'node.hidden = Boolean(query)' in source


def test_popup_shows_rich_candidate_cards_and_queue_status() -> None:
    for browser in ("firefox", "chromium"):
        directory = EXT / browser
        html = (directory / "popup.html").read_text(encoding="utf-8")
        css = (directory / "popup.css").read_text(encoding="utf-8")
        js = (directory / "popup.js").read_text(encoding="utf-8")
        assert 'id="queue-status"' in html
        assert 'id="queue-progress"' in html
        assert ".candidate.card" in css
        assert ".format-chip" in css
        assert "function formatChip(" in js
        assert "function cleanPageTitle(" in js
        assert "editButton" in js
        assert 'id="download-all"' in html
        assert "downloadAllButton.addEventListener" in js
        assert "node.dataset.url = url" in js
        assert 'id="rules-panel"' in html
        assert "function ruleEffect" in js
        assert "function saveRules" in js
        assert 'id="show-ignored"' in html
        assert "showIgnored.checked" in js
        assert 'node.dataset.format = outputFormat || ""' in js
        assert "format: extra.format" in js
        assert "cleanPageTitle(extra.title || pageMeta.title)" in js
        assert "function languageLabel(" in js
        assert "function readPageMeta(" in js
        assert 'type: "get-status"' in js
        assert "document.title" in js
    

def test_popup_renders_per_download_progress() -> None:
    source = (EXT / "chromium" / "popup.js").read_text(encoding="utf-8")
    assert "counts.items" in source
    assert "queueProgress.textContent" in source


def test_popup_cards_show_rich_metadata() -> None:
    for browser in ("firefox", "chromium"):
        js = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        css = (EXT / browser / "popup.css").read_text(encoding="utf-8")
        for expression in (
            "function formatDuration(seconds)",
            "function resolutionLabel(height)",
            'function displayTitle(url, kind, serverFilename = "", language = "")',
            'duration.className = "duration"',
            'quality.className = "quality-chip"',
            'downloadGroup.className = "download-split"',
            'copyButton.textContent = "Copy link"',
            "video.videoHeight",
            "-webkit-line-clamp: 2",
            ".candidate .thumb .duration",
        ):
            assert expression in js or expression in css, (browser, expression)


def test_popup_prefers_server_filename_and_shows_only_declared_full_file_size() -> None:
    for browser in ("firefox", "chromium"):
        js = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        background = (EXT / browser / "background.js").read_text(encoding="utf-8")
        assert 'displayTitle(url, item.kind, item.filename, item.language || "")' in js
        assert "Number.isSafeInteger(item.size)" in js
        assert '"Size unknown"' in js
        assert "filename*=UTF-8" not in background  # parser handles both RFC 5987 and plain filename headers
        assert 'get("content-disposition")' in background
        assert 'get("content-length")' in background
        assert 'get("content-range")' in background
        assert 'metadata.size = null' in background
        assert "item.filename" in js and "item.size" in js


def test_popup_uses_clean_filename_titles() -> None:
    js = (EXT / "chromium" / "popup.js").read_text(encoding="utf-8")
    source = js[js.index("function displayTitle("):]
    for expression in (
        'kind.includes("HLS") ? "m3u8"',
        'kind.includes("Subtitle") ? "srt"',
        "return `${base}.${extension}`;",
    ):
        assert expression in source


def test_popup_uses_browser_theme_colors_without_brand_color_fallback() -> None:
    firefox_manifest = json.loads((EXT / "firefox" / "manifest.json").read_text(encoding="utf-8"))
    chromium_manifest = json.loads((EXT / "chromium" / "manifest.json").read_text(encoding="utf-8"))
    assert "theme" in firefox_manifest["permissions"]
    assert "theme" not in chromium_manifest["permissions"]
    for browser in ("firefox", "chromium"):
        css = (EXT / browser / "popup.css").read_text(encoding="utf-8")
        js = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        assert "--accent: AccentColor" in css
        assert "--accent-text: AccentColorText" in css
        assert "#d58caf" not in css
        assert "colors.frame" in js
        assert "colors.tab_background_text" in js
        assert "api.theme.onUpdated" in js
        assert 'typeof api.theme.getCurrent !== "function"' in js
