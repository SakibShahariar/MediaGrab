"""Static contract tests for the automatic media capture popup."""
from __future__ import annotations

import json
import re
from pathlib import Path

from mediagrab import __version__

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "browser-extension"


def test_both_extensions_expose_scan_popup_with_opt_in_detection() -> None:
    for browser in ("firefox", "chromium"):
        directory = EXT / browser
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        if browser == "firefox":
            assert manifest["manifest_version"] == 2
            assert "*://*/*" in manifest["permissions"]
            assert "browser_action" in manifest and "default_popup" in manifest["browser_action"]
            assert manifest["background"].get("scripts") == ["background.js"]
            assert manifest["browser_specific_settings"]["gecko"]["id"] == "mediagrab@github.com"
        else:
            assert manifest["manifest_version"] == 3
            assert "*://*/*" in manifest["host_permissions"]
            assert "action" in manifest and "default_popup" in manifest["action"]
        assert {"activeTab", "scripting", "webRequest", "storage"} <= set(manifest["permissions"])
        assert "optional_host_permissions" not in manifest
        assert "optional_permissions" not in manifest
        assert all((directory / name).is_file() for name in ("popup.html", "popup.css", "popup.js"))
        assert "default_popup" in manifest.get("action", manifest.get("browser_action", {}))


def test_popup_scan_is_user_triggered_and_redacts_secrets_in_display() -> None:
    source = (EXT / "chromium" / "popup.js").read_text(encoding="utf-8")
    assert "async function scanActiveTab(options = {})" in source
    assert "performance.getEntriesByType" in source
    assert 'display.textContent = [languageText, sizeLabel, durationLabel ? "Duration " + durationLabel : ""].filter(Boolean).join(" · ");' in source
    assert 'parsed.host + " · "' not in source
    assert "parsed.pathname" in source
    assert 'type = "add-candidate"' in source
    assert "MAX_CANDIDATES = 100" in source
    assert "upsertCandidate(found, candidate)" in source
    assert "upsertCandidate(expanded, row)" in source
    assert "candidateCanMerge(existing, item)" in source
    assert "Probe every unresolved direct-video candidate" in source
    assert "genericVideoLabel" in source
    assert 'Math.min(4, targets.length)' in source
    probe_block = source[source.index("const unresolvedVideos ="):source.index("if (unresolvedVideos.length)")]
    assert ".slice(0, 3)" not in probe_block
    assert '"metadataProbeAttemptedAt"' in source
    assert "element.currentSrc" in source
    assert 'a[href], area[href], img, video, audio, source' in source
    assert 'track[src], iframe[src], frame[src]' in source
    assert "const subtitleTracks = [];" in source
    assert "return [...usefulResources, ...candidates, ...subtitleTracks, ...serverPages];" in source
    assert "performance.getEntriesByType(\"resource\").slice(-1000)" in source
    assert "label: typeof item.label === \"string\" ? item.label : \"\"" in source
    assert "MAX_CANDIDATES = 100" in source
    assert 'language: typeof item.language === "string" ? item.language : null' in source
    assert 'languageLabel(item.language.split(/[-_]/, 1)[0])' in source
    assert 'a[href], area[href]' in source
    assert 'path.endsWith(".m3u8")' in source
    assert 'return "Subtitle file"' in source
    assert "rank(a[1]) - rank(b[1])" in source
    observer = (EXT / "chromium" / "media-observer.js").read_text(encoding="utf-8")
    assert "function watchEventTarget(target, events)" in observer
    assert "element.audioTracks" in observer and "element.textTracks" in observer
    assert '"loadstart", "emptied", "durationchange", "loadedmetadata", "playing"' in observer
    assert '"canplay", "addtrack", "removetrack", "change", "error"' in observer


def test_firefox_and_chromium_popup_implementations_stay_in_sync() -> None:
    firefox = (EXT / "firefox" / "popup.js").read_text(encoding="utf-8")
    chromium = (EXT / "chromium" / "popup.js").read_text(encoding="utf-8")
    # Browser injection boundaries differ (Firefox wrappedJSObject vs Chromium
    # MAIN-world execution), but both implementations must expose the same
    # player-derived HLS grouping contract and shared UI/parser helpers.
    for source in (firefox, chromium):
        assert "function buildPlayerHlsMasterText(playerGroup)" in source
        assert 'mediagrab:hls-state-change' in source
        assert 'hlsManifestParsed' in source and 'hlsAudioTracksUpdated' in source
        assert 'on.call(instance, eventName' in source
        assert 'audio_only: extra.audioOnly === true' in source
        assert '(extra.kind === "Audio file" && extra.media_kind === "hls")' in source
        assert '(item.kind === "Audio file" && item.mediaKind === "hls")' in source
        assert 'item.audioOnly === true) && audioChoices.length > 1' in source
        assert 'option.selected = (choice.url || null) === activeAudioUrl' in source
        assert 'rows.push(["Audio track", item.audioLabel])' in source
        assert 'hint === "hls-player-group"' in source
        assert "playerGroup: {levels: playerLevels, audio: playerTracks.audio, subtitles: playerTracks.subtitles}" in source
        assert "function expandHlsManifest(" in source
        assert "function expandHlsVariantTree(" in source
        assert "function safeSourcePageUrl(value)" in source
        assert "safeSourcePageUrl(extra.sourcePage)" in source
        assert "safeSourcePageUrl(pageMeta.pageUrl)" in source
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
    assert "Media responses are detected as you browse." not in html
    assert "getObservedCandidates(tab.id)" in source
    assert "applyBrowserTheme()" in source
    assert 'makeAction("review-url", "Download", "Added", "download")' in source
    assert '"Inspect qualities"' not in source
    assert '"View stream options"' not in source
    assert "async function expandHlsManifest(" in source
    assert "async function expandDashManifest(" in source
    assert "await expandHlsManifest(item.url, item, result)" in source
    assert 'credentials: "omit"' in source
    assert "function isSafeProbeUrl(rawUrl)" in source
    assert "async function probeResourceSize(" not in source
    assert "estimateHlsPlaylist" not in source
    assert 'method: "HEAD"' not in source
    assert 'Range: "bytes=0-0"' not in source
    assert "[MediaGrab size-debug] popup received observed candidates" in source
    assert "[MediaGrab size-debug] final candidates before render" in source
    assert "sizeProbePromise" not in source
    assert "Checking source" not in source
    assert "function observedHlsPlaylistSize(playlist, observedCandidates)" in source
    assert 'aggregate.estimated ? "observed-hls-segment-rate" : "observed-hls-segments"' in source
    assert "async function expandHlsVariantTree(" in source
    assert "state.remaining <= 0 || depth >= 4" in source
    assert "function markExpandedHlsVariantUrlsAsGrouped(variants, hiddenUrls)" in source
    assert "hiddenUrls.add(candidateDedupKey(variant.url))" in source
    assert "function hideHlsChildUrl(url, hiddenUrls)" in source
    assert "hideHlsChildUrl(variant.url, state.hiddenChildren)" in source
    assert "hiddenHlsChildren.has(candidateDedupKey(item.url))" in source
    assert "for (const childUrl of state.hiddenChildren) hiddenHlsChildren.add(childUrl)" in source
    assert "row.variants.length > 0" in source
    assert 'className = "hls-quality-select"' not in source
    assert 'kind: item.kind' in source
    assert "scanButton" not in source
    assert "editButton" not in source
    assert "Refresh detection" not in html
    assert "capture-panel" not in html
    assert "--accent: AccentColor" in css
    assert "--accent-text: AccentColorText" in css
    assert "#d58caf" not in css
    assert "AccentColor" in css
    assert "webRequest.onHeadersReceived.addListener" not in source
    assert ".note" not in css
    assert 'makeAction("review-url", "Download", "Added", "download")' in source
    assert '"Detected in MediaGrab"' not in source
    assert "Copy link" not in source
    assert "download-all" not in html
    assert "downloadAllButton" not in source
    assert 'display.textContent = [languageText, sizeLabel, durationLabel ? "Duration " + durationLabel : ""].filter(Boolean).join(" · ");' in source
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
        css = (EXT / browser / "popup.css").read_text(encoding="utf-8")
        source = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        assert 'id="candidate-filter"' in html
        assert 'class="crawl-options"' in html
        assert 'id="crawl-start"' in html
        assert 'filterInput.addEventListener("input", applyCandidateFilter)' in source
        assert 'node.dataset.search' in source
        assert 'node.hidden = !matchesText || !matchesType' in source
        assert 'group.hidden = visible === 0' in source
        assert 'count.textContent = String(visible)' in source
        assert 'heading.className = "group-heading"' in source
        assert 'heading.setAttribute("aria-expanded", "true")' in source
        assert 'groupList.hidden = expanded' in source
        assert 'group-items[hidden]' in css


def test_popup_shows_rich_candidate_cards_and_queue_status() -> None:
    for browser in ("firefox", "chromium"):
        directory = EXT / browser
        html = (directory / "popup.html").read_text(encoding="utf-8")
        css = (directory / "popup.css").read_text(encoding="utf-8")
        js = (directory / "popup.js").read_text(encoding="utf-8")
        assert 'id="queue-status"' in html
        assert 'id="queue-progress"' not in html
        assert ".candidate.card" in css
        assert ".format-chip" in css
        assert "function formatChip(" in js
        assert 'if (kind.includes("Subtitle")) return "VTT";' in js
        assert "function cleanPageTitle(" in js
        assert "node.dataset.url = activeUrl" in js
        assert 'node.dataset.format = outputFormat || ""' in js
        assert "format: extra.format" in js
        assert "const pageTitle = cleanPageTitle(pageMeta.title);" in js
        assert "function languageLabel(" in js
        assert "function readPageMeta(" in js
        assert 'type: "get-status"' in js
        assert "document.title" in js
    

def test_popup_renders_per_download_progress() -> None:
    source = (EXT / "chromium" / "popup.js").read_text(encoding="utf-8")
    assert "counts.items" not in source
    assert "queueProgress" not in source


def test_popup_cards_show_rich_metadata() -> None:
    for browser in ("firefox", "chromium"):
        js = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        css = (EXT / browser / "popup.css").read_text(encoding="utf-8")
        for expression in (
            "function formatDuration(seconds)",
            "function resolutionLabel(height)",
            'function displayTitle(url, kind, serverFilename = "", language = "")',
            'quality.className = "quality-chip"',
            'downloadGroup.className = "download-split"',
            "descriptor = resolutionLabel(item.height);",
            "-webkit-line-clamp: 2",
        ):
            assert expression in js or expression in css, (browser, expression)


def test_popup_prefers_server_filename_and_shows_only_declared_full_file_size() -> None:
    for browser in ("firefox", "chromium"):
        js = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        background = (EXT / browser / "background.js").read_text(encoding="utf-8")
        assert 'displayTitle(url, item.kind, item.filename, item.language || "")' in js
        assert "Number.isSafeInteger(item.size)" in js
        assert '"Unknown size"' in js
        assert "filename*=UTF-8" not in background  # parser handles both RFC 5987 and plain filename headers
        assert 'get("content-disposition")' in background
        assert 'get("content-length")' in background
        assert 'get("content-range")' in background
        assert 'metadata.size = null' in background
        assert "item.filename" in js and "item.size" in js
        assert "item.estimatedSize ? \"~\" : \"\"" in js


def test_popup_hands_off_server_or_generated_download_filename() -> None:
    for browser in ("firefox", "chromium"):
        js = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        assert "function safeFilenamePart(value)" in js
        assert "function downloadFilename(url, item, titleText, outputFormat)" in js
        assert 'const filename = downloadFilename(activeUrl, liveItem, titleText, outputFormat);' in js
        assert 'sendNative(activeUrl, type, {' in js
        assert 'thumbnail_data: extra.thumbnailData || undefined' in js
        assert 'await capturePageThumbnail(liveItem.thumbnail)' in js
        assert 'if (isVideo && !item.thumbnail && pageMeta.thumbnail) item.thumbnail = pageMeta.thumbnail;' in js
        assert 'duration_seconds: extra.duration || undefined' in js
        assert 'posterUrl.protocol !== "https:"' in js
        assert 'posterHost.endsWith(".local")' in js
        assert 'const candidate = rawThumbnail ? new URL(rawThumbnail, document.baseURI) : null;' in js
        assert 'canvas.convertToBlob({type: "image/jpeg", quality: 0.68})' in js
        assert 'title: safeFilenamePart(extra.filename || extra.title || pageMeta.title)' in js
        assert 'const leaf = serverName.replace(/\\\\/g, "/").split("/").pop();' in js
        assert 'descriptor = resolutionLabel(item.height);' in js
        assert 'descriptor = "Audio " + safeFilenamePart(languageLabel' in js
        assert 'descriptor = safeFilenamePart(languageLabel' in js


def test_popup_uses_clean_filename_titles() -> None:
    js = (EXT / "chromium" / "popup.js").read_text(encoding="utf-8")
    source = js[js.index("function displayTitle("):]
    for expression in (
        'kind.includes("HLS") ? "m3u8"',
        'kind.includes("Subtitle") ? "vtt"',
        "return extension ? `${base}.${extension}` : candidateTitle(url, kind, serverFilename, language);",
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
        assert "--browser-popup-border" in css
        assert "var(--browser-field-text, var(--browser-popup-text, CanvasText))" in css
        assert "#d58caf" not in css
        assert '"--accent": colors && colors.button_background' in js
        assert '"--accent-text": colors && colors.button_text' in js
        assert "function cssThemeColor(value)" in js
        assert "Array.isArray(value)" in js
        assert "colors.button_background || colors.frame" not in js
        assert "colors.tab_background_text" not in js
        assert "api.theme.onUpdated" in js
        assert 'typeof api.theme.getCurrent !== "function"' in js


def test_popup_restores_media_thumbnails_and_applies_full_browser_theme_palette() -> None:
    for browser in ("firefox", "chromium"):
        js = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        css = (EXT / browser / "popup.css").read_text(encoding="utf-8")
        assert 'thumb.className = "thumb"' in js
        assert 'image.src = item.thumbnail' in js
        assert 'videoUrl,' in js
        assert 'candidateDedupKey(pageMeta.videoUrl) === candidateDedupKey(item.url)' in js
        assert 'image.loading = "lazy"' in js
        assert 'durationNode.className = "duration"' in js
        assert '"--browser-popup": colors && colors.popup' in js
        assert '"--browser-toolbar": colors && colors.toolbar' in js
        assert '"--browser-field": colors && colors.toolbar_field' in js
        assert "var(--browser-popup, Canvas)" in css


def test_popup_recheck_button_and_video_first_quality_sorting() -> None:
    for browser in ("chromium", "firefox"):
        directory = EXT / browser
        html = (directory / "popup.html").read_text(encoding="utf-8")
        js = (directory / "popup.js").read_text(encoding="utf-8")
        css = (directory / "popup.css").read_text(encoding="utf-8")
        assert 'id="recheck"' in html
        assert 'recheckButton?.addEventListener("click", () => scanActiveTab({force: true}))' in js
        assert 'recheckButton.textContent = "Checking…"' in js
        assert 'item.kind.includes("Video") || item.kind === "Preview clip" ? 0' in js
        assert '(Number(b[1].height) || 0) - (Number(a[1].height) || 0)' in js
        assert "topbar-actions" in css
        assert "const parsedHeight = candidateHeight(item) || null" in js


def test_persistent_sidebar_is_available_in_both_browsers() -> None:
    chromium = json.loads((EXT / "chromium" / "manifest.json").read_text(encoding="utf-8"))
    firefox = json.loads((EXT / "firefox" / "manifest.json").read_text(encoding="utf-8"))
    assert "sidePanel" in chromium["permissions"]
    assert chromium["side_panel"]["default_path"] == "sidebar.html"
    assert int(chromium["minimum_chrome_version"]) >= 141
    assert firefox["sidebar_action"]["default_panel"] == "sidebar.html"
    for browser in ("chromium", "firefox"):
        directory = EXT / browser
        assert (directory / "sidebar.html").is_file()
        html = (directory / "popup.html").read_text(encoding="utf-8")
        sidebar = (directory / "sidebar.html").read_text(encoding="utf-8")
        js = (directory / "popup.js").read_text(encoding="utf-8")
        assert 'id="pin-toggle"' in html
        assert 'class="sidebar-page"' in sidebar
        for control_id in ("crawl-start", "crawl-cancel", "crawl-depth", "crawl-pages",
                           "type-filter", "sort-candidates", "minimum-size-filter",
                           "hide-added", "selection-summary", "select-visible",
                           "invert-selection", "clear-selection", "bulk-download"):
            assert f'id="{control_id}"' in sidebar
        sidebar_ids = re.findall(r'\bid="([^"]+)"', sidebar)
        assert len(sidebar_ids) == len(set(sidebar_ids)), "sidebar control IDs must be unique"
        assert 'pinToggleButton.textContent = "Close sidebar"' in js
        assert 'Open sidebar</button>' in html
        assert "browser.sidebarAction.open()" in js
        assert "await releaseSharedScan(activeSharedScanLease);" in js
        assert js.index("await releaseSharedScan(activeSharedScanLease);") < js.index("window.close();")
        assert "api.sidePanel.open({windowId: api.windows.WINDOW_ID_CURRENT})" in js
        assert "api.sidePanel.close({windowId: api.windows.WINDOW_ID_CURRENT})" in js


def test_pin_opens_sidebar_then_closes_temporary_popup() -> None:
    for browser in ("chromium", "firefox"):
        source = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        open_call = "await browser.sidebarAction.open();" if browser == "firefox" else "const opening = api.sidePanel.open({windowId: api.windows.WINDOW_ID_CURRENT});"
        assert open_call in source
        assert "window.close();" in source
        assert source.index(open_call) < source.index("window.close();")


def test_hls_fetch_supports_public_cors_and_authenticated_fallback() -> None:
    for browser in ("chromium", "firefox"):
        source = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        assert "async function fetchMediaResource(url, options = {})" in source
        assert 'credentials: "omit"' in source
        assert 'response.status !== 401 && response.status !== 403' in source
        assert 'credentials: "include"' in source
        assert "const response = await fetchMediaResource(url);" in source
        assert "async function fetchManifestText(url)" in source
        assert "const response = await fetchMediaResource(url);" in source
        # Segment-size probes are intentionally absent: MediaGrab uses
        # observed response headers/manifest metadata, not post-selection HEAD
        # or Range requests that delay the download review flow.
        assert 'method: "HEAD"' not in source
        assert 'Range: "bytes=0-0"' not in source


def test_sidebar_header_controls_wrap_below_brand() -> None:
    for browser in ("chromium", "firefox"):
        css = (ROOT / "browser-extension" / browser / "popup.css").read_text(encoding="utf-8")
        assert "body.sidebar-page .topbar {" in css
        assert "flex-direction: column;" in css
        assert "body.sidebar-page .topbar-actions {" in css
        assert "flex-wrap: wrap;" in css
        assert "body.sidebar-page .desktop-status {" in css


def test_sidebar_does_not_repeat_browser_extension_branding() -> None:
    for browser in ("chromium", "firefox"):
        css = (EXT / browser / "popup.css").read_text(encoding="utf-8")
        assert "body.sidebar-page .brand { display: none; }" in css


def test_malformed_percent_escapes_do_not_break_candidate_titles() -> None:
    for browser in ("chromium", "firefox"):
        source = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        assert "const encodedLeaf = parsed.pathname.split" in source
        assert "try { leaf = decodeURIComponent(encodedLeaf); } catch" in source
        assert "Keep malformed escapes readable." in source


def test_chromium_side_panel_open_keeps_the_user_gesture_synchronous() -> None:
    source = (EXT / "chromium" / "popup.js").read_text(encoding="utf-8")
    click = source.split('pinToggleButton.addEventListener("click", async () => {', 2)[2].split("\n    });", 1)[0]
    assert "const opening = api.sidePanel.open({windowId: api.windows.WINDOW_ID_CURRENT});" in click
    assert click.index("api.sidePanel.open(") < click.index("await opening;")
    assert "await api.windows.getCurrent()" not in click

 
def test_popup_supports_stable_sorting_and_hide_added_filter() -> None:
    for browser in ("firefox", "chromium"):
        html = (EXT / browser / "popup.html").read_text(encoding="utf-8")
        css = (EXT / browser / "popup.css").read_text(encoding="utf-8")
        js = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        assert 'id="sort-candidates"' in html
        assert 'id="hide-added"' in html
        assert "function sortCandidateGroup(group)" in js
        assert 'mode === "name"' in js and 'mode === "size"' in js
        assert "matchesAdded" in js
        assert 'node.dataset.added = "true"' in js
        assert ".sort-filter-label" in css


def test_individual_handoff_clears_bulk_selection_and_disables_readd() -> None:
    for browser in ("chromium", "firefox"):
        source = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        action = source.split("function makeAction(type, label, doneLabel, className) {", 1)[1].split("\n  const actions =", 1)[0]
        success = action.split('if (!response || response.ok !== true)', 1)[1].split('applyCandidateFilter();', 1)[0]
        assert "selectedCandidates.delete(activeUrl);" in success
        assert 'node.querySelector(".candidate-select")' in success
        assert "checkbox.disabled = true;" in success
        assert 'node.classList.remove("selected");' in success
        assert "updateSelectionSummary();" in success


def test_recheck_ignores_stale_scan_results_and_finalizers() -> None:
    for browser in ("chromium", "firefox"):
        source = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        scan = source.split("async function scanActiveTab(options = {}) {", 1)[1].split("\n\nif (pinToggleButton)", 1)[0]
        assert "const scanSequence = ++activeScanSequence;" in scan
        assert scan.count("if (scanSequence !== activeScanSequence) return;") >= 5
        assert "await fetchHlsManifestText(item.url, item.sourcePage || pageMeta.pageUrl)" in scan
        assert "await expandHlsManifest(item.url, item, result)" in scan
        assert "await expandDashManifest(item.url, item)" in scan
        assert "const shared = await acquireSharedScan(tab, forceScan);" in scan
        assert scan.index("const shared = await acquireSharedScan(tab, forceScan);") < scan.index("if (scanSequence !== activeScanSequence) return;", scan.index("const shared = await acquireSharedScan(tab, forceScan);"))
        assert scan.index("if (scanSequence !== activeScanSequence) return;") < scan.index("currentTabForCrawl = tab;")
        assert "if (scanSequence !== activeScanSequence) return;" in scan
        assert "if (scanSequence === activeScanSequence) {" in scan
        assert "if (scanSequence === activeScanSequence && recheckButton)" in scan


def test_bulk_handoff_disables_already_added_candidate_selection() -> None:
    for browser in ("chromium", "firefox"):
        source = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        bulk = source.split("async function addSelectedCandidates() {", 1)[1].split("function selectVisibleCandidates", 1)[0]
        assert "selectedCandidates.delete(item.url);" in bulk
        assert 'node.querySelector(".candidate-select")' in bulk
        assert "checkbox.checked = false;" in bulk
        assert "checkbox.disabled = true;" in bulk
        assert 'node.dataset.added = "true";' in bulk


def test_bulk_handoff_cleans_up_observed_candidates() -> None:
    for browser in ("chromium", "firefox"):
        source = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        bulk = source.split("async function addSelectedCandidates() {", 1)[1].split("function selectVisibleCandidates", 1)[0]
        assert "if (item.observed && handoffTabId !== null)" in bulk
        assert "removeObservedCandidate(handoffTabId, item.observedUrl || item.url)" in bulk
        assert "MediaGrab candidate cleanup failed:" in bulk


def test_bulk_handoff_prevents_individual_race_and_skips_deselected_items() -> None:
    for browser in ("chromium", "firefox"):
        source = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        bulk = source.split("async function addSelectedCandidates() {", 1)[1].split("function selectVisibleCandidates", 1)[0]
        assert 'const individualButtons = [...list.querySelectorAll("button.download")];' in bulk
        assert "for (const button of individualButtons) button.disabled = true;" in bulk
        assert "if (!selectedCandidates.has(item.url)) continue;" in bulk
        assert 'node.dataset.added !== "true"' in bulk


def test_bulk_handoff_cleanup_uses_original_tab_after_rescan() -> None:
    for browser in ("chromium", "firefox"):
        source = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        bulk = source.split("async function addSelectedCandidates() {", 1)[1].split("function selectVisibleCandidates", 1)[0]
        assert "const handoffTabId = currentTabForCrawl" in bulk
        assert "removeObservedCandidate(handoffTabId, item.observedUrl || item.url)" in bulk
        assert "removeObservedCandidate(currentTabForCrawl.id, item.url)" not in bulk


def test_candidate_identity_tracks_explicit_and_metadata_derived_variants() -> None:
    for browser in ("chromium", "firefox"):
        source = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        identity = source.split("function candidateIdentityKey(item) {", 1)[1].split("\n}", 1)[0]
        assert "candidateDedupKey(item.url)" in identity
        assert "candidateUrlHasVariantParameter(item.url)" in identity
        assert "candidateVariantFacts(item)" in identity
        assert '"|representation:"' in identity
        assert 'item.mediaKind === "hls" && Array.isArray(item.variants)' in identity
        assert "function mergeCandidateVariants(existing, incoming)" in source
        assert "merged.variants = mergeCandidateVariants" in source
        assert 'other.kind === "HLS playlist"' in source
        assert "const incomingHlsGroup = incoming && incoming.mediaKind === \"hls\"" in source
        assert "const existingHlsGroup = existing && existing.mediaKind === \"hls\"" in source
        assert "function candidateVariantsCompatible(left, right)" in source
        assert "candidateKindsCompatible(existing.kind, incoming.kind)" in source
        assert "candidateVariantsCompatible(existing, incoming)" in source
        assert "candidateIdentityKey(merged)" in source


def test_candidate_store_preserves_known_metadata_and_rejects_ambiguous_partial_observations() -> None:
    for browser in ("chromium", "firefox"):
        source = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        assert "if (compatible.length === 1)" in source
        assert "A metadata-poor observation matching several known variants is ambiguous." in source
        assert "if (!hasVariantFacts && compatible.length > 1) return null;" in source
        assert "if (!facts.representationId && !facts.width && !facts.height && !facts.bandwidth) return null;" in source
        assert "incomingWidth * incomingHeight > existingWidth * existingHeight" in source


def test_probe_attempt_timestamp_is_refreshed_and_variant_identity_ignores_query_noise() -> None:
    for browser in ("chromium", "firefox"):
        source = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        identity = source.split("function candidateIdentityKey(item) {", 1)[1].split("\n}", 1)[0]
        assert "incomingProbeAt > previousProbeAt" in source
        assert '"video", "audio", "mime", "type"' not in source
        assert "return resourceKey;" in identity
        assert "candidateUrlHasVariantParameter(item.url)" in identity

def test_popup_progressively_discloses_secondary_controls_without_losing_actions() -> None:
    required_controls = (
        "selection-summary", "bulk-download", "type-filter", "sort-candidates",
        "minimum-size-filter", "hide-added", "select-visible", "invert-selection",
        "clear-selection",
    )
    for browser in ("firefox", "chromium"):
        directory = EXT / browser
        html = (directory / "popup.html").read_text(encoding="utf-8")
        css = (directory / "popup.css").read_text(encoding="utf-8")
        assert '<details class="filter-options">' in html
        assert '<details class="selection-tools">' in html
        assert 'class="filter-options"' in html and 'open>' not in html
        assert 'class="selection-tools"' in html
        assert all(f'id="{control}"' in html for control in required_controls)
        assert ".selection-primary" in css
        assert ".filter-fields" in css
        assert ".candidate.card:hover" in css

def test_video_cards_use_page_and_video_thumbnail_metadata() -> None:
    for browser in ("firefox", "chromium"):
        source = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        assert 'document.querySelectorAll("video")' in source
        assert 'meta[property="og:image"]' in source
        assert 'meta[name="twitter:image"]' in source
        assert 'script[type="application/ld+json"]' in source
        assert 'if (isVideo && !item.thumbnail && pageMeta.thumbnail) item.thumbnail = pageMeta.thumbnail;' in source
        assert 'image.src = item.thumbnail;' in source




def test_individual_download_action_opens_native_review_without_marking_added() -> None:
    for browser in ("chromium", "firefox"):
        source = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        assert 'makeAction("review-url", "Download", "Added", "download")' in source
        assert 'const reviewOnly = type === "review-url";' in source
        assert 'node.dataset.reviewOpened = "true";' in source
        assert 'statusNode.textContent = "Download confirmation opened in MediaGrab. Confirm or cancel there."' in source


def test_both_browser_popups_forward_only_exact_direct_file_sizes() -> None:
    for browser in ("firefox", "chromium"):
        source = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        handoff = source.split("function sendNative(", 1)[1].split("\n}", 1)[0]
        assert "expected_size:" in handoff
        assert "Number.isSafeInteger(extra.size)" in handoff
        assert "estimated_size:" in handoff
        assert "&& (extra.estimatedSize || extra.audio_url)" in handoff
        assert "!extra.audio_url" in handoff
        assert 'extra.kind !== "HLS playlist"' in handoff
        assert 'extra.kind !== "DASH manifest"' in handoff
        assert "size: item.size, estimatedSize: item.estimatedSize" in source
        assert "probeResourceSize" not in source
        assert "sizeProbePromise" not in source
        assert "Size unavailable" not in source
        assert "Unknown size" in source


def test_extension_version_is_kept_in_manifest_without_taking_popup_space() -> None:
    for browser in ("firefox", "chromium"):
        directory = EXT / browser
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        popup = (directory / "popup.html").read_text(encoding="utf-8")
        sidebar = (directory / "sidebar.html").read_text(encoding="utf-8")
        assert manifest["version"] == __version__
        assert 'id="extension-version"' in popup
        assert 'id="extension-version"' not in sidebar


def test_estimated_video_size_is_not_dropped_for_muxed_streams_or_hidden_by_popup_actions() -> None:
    for browser in ("firefox", "chromium"):
        directory = EXT / browser
        source = (directory / "popup.js").read_text(encoding="utf-8")
        css = (directory / "popup.css").read_text(encoding="utf-8")
        handoff = source.split("function sendNative(", 1)[1].split("\n}", 1)[0]
        assert "(extra.estimatedSize || extra.audio_url)" in handoff
        assert "estimated_size: estimatedSize" in handoff
        assert "expected_size: expectedSize" in handoff
        assert ".brand-copy { display: flex;" in css
        assert "flex-direction: column" in css
        assert "body:not(.sidebar-page) .topbar-actions { width: 100%" in css


def test_recheck_keeps_existing_candidate_tiles_visible_until_results_are_ready() -> None:
    for browser in ("firefox", "chromium"):
        source = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        scan = source[source.index("async function scanActiveTab(options = {})"):source.index("\n\nif (pinToggleButton)")]
        assert 'const previousCandidateCount = list.querySelectorAll(".candidate").length;' in scan
        assert 'statusNode.textContent = previousCandidateCount ? "Updating results…" : "Scanning…";' in scan
        assert "list.replaceChildren();" not in scan.split("try {", 1)[0]
        assert "resetCandidateListForReplacement();" in scan
        assert 'Refresh failed; showing previous results.' in scan
        assert "function resetCandidateListForReplacement()" in source




def test_live_server_switch_scan_inspects_explicit_embed_targets() -> None:
    for browser in ("chromium", "firefox"):
        source = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        observer = (EXT / browser / "media-observer.js").read_text(encoding="utf-8")
        assert '[data-server-url]' in source
        assert '[data-embed-url]' in source
        assert 'hint:"server-page"' in source
        assert 'crawlPages(target.url, 1, 6, fetchCrawlPage' in source
        assert 'type: "mediagrab:page-change"' in observer
        assert 'record.attributeName === "src"' in observer

def test_persistent_hidden_file_type_preferences_are_available_in_both_extensions() -> None:
    for browser in ("chromium", "firefox"):
        directory = EXT / browser
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        popup = (directory / "popup.js").read_text(encoding="utf-8")
        popup_html = (directory / "popup.html").read_text(encoding="utf-8")
        sidebar_html = (directory / "sidebar.html").read_text(encoding="utf-8")
        options_html = (directory / "options.html").read_text(encoding="utf-8")
        options_js = (directory / "options.js").read_text(encoding="utf-8")
        assert manifest["options_ui"]["page"] == "options.html"
        assert 'id="extension-settings"' in popup_html
        assert 'id="extension-settings"' in sidebar_html
        assert 'data-hidden-type="documents"' in options_html
        assert 'data-hidden-type="images"' in options_html
        assert 'data-hidden-type="archives"' in options_html
        assert 'data-hidden-type="fonts"' in options_html
        assert 'data-hidden-type="other"' in options_html
        assert 'const DEFAULT_HIDDEN_FILE_TYPES = ["documents"]' in popup
        assert 'api.storage.local.get(HIDDEN_FILE_TYPES_KEY)' in popup
        assert 'api.storage.local.set({[KEY]:values})' in options_js
        assert "candidateIsHiddenByPreference(node._mediagrabItem)" in popup
        matcher = popup.split("function candidateIsHiddenByPreference(item) {", 1)[1].split("\n}", 1)[0]
        assert "path.match(/\\.([a-z0-9]{1,12})$/)" in matcher
        assert 'item.kind === "Image file"' in matcher
        assert "filename.match(/\\.([a-z0-9]{1,12})$/)" in matcher
        assert 'areaName === "local" && changes[HIDDEN_FILE_TYPES_KEY]' in popup
        assert "applyCandidateFilter();" in popup
        assert "api.storage.onChanged.addListener" in popup
        assert "runtime.openOptionsPage()" in popup


def test_hls_segment_response_sizes_reach_the_browser_estimator_without_becoming_candidates() -> None:
    for browser in ("chromium", "firefox"):
        background = (EXT / browser / "background.js").read_text(encoding="utf-8")
        popup = (EXT / browser / "popup.js").read_text(encoding="utf-8")
        assert 'const SEGMENT_STORAGE_KEY = "mediagrabObservedSegments"' in background
        assert 'function rememberObservedSegment(details, metadata)' in background
        assert 'details.statusCode !== 200' in background
        assert 'metadata.sizeSource !== "content-length"' in background
        assert 'MAX_OBSERVED_SEGMENTS = 512' in background
        assert 'api.storage.session.get("mediagrabObservedSegments")' in popup
        assert 'kind:"Media segment"' in popup
        assert 'if (kind && kind !== "Media segment") upsertCandidate(found' in popup
        assert 'observedHlsPlaylistSize(playlist, observed)' in popup


def test_browser_options_unify_image_formats_and_migrate_legacy_preferences() -> None:
    for browser in ("chromium", "firefox"):
        options = (ROOT / "browser-extension" / browser / "options.html").read_text(encoding="utf-8")
        script = (ROOT / "browser-extension" / browser / "options.js").read_text(encoding="utf-8")
        assert 'data-hidden-type="images"' in options
        assert 'data-hidden-type="png"' not in options
        assert 'const DEFAULTS = ["documents"]' in script
        assert 'value==="other_images"?"images":value' in script
