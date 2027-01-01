const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const ROOT = path.resolve(__dirname, "..");
const EXTENSIONS = ["firefox", "chromium"];

function functionSource(source, name, nextName) {
  const start = source.indexOf("function " + name + "(");
  const candidates = [
    source.indexOf("function " + nextName + "(", start),
    source.indexOf("async function " + nextName + "(", start)
  ].filter(index => index >= 0);
  const end = Math.min(...candidates);
  assert.notEqual(start, -1, name + " exists");
  assert.ok(Number.isFinite(end), nextName + " exists");
  return source.slice(start, end);
}

function element(tagName, attrs = {}, extra = {}) {
  return {
    tagName: tagName.toUpperCase(),
    currentSrc: extra.currentSrc || "",
    naturalWidth: extra.naturalWidth || 0,
    naturalHeight: extra.naturalHeight || 0,
    src: extra.src || "",
    poster: extra.poster || "",
    srclang: extra.srclang || "",
    label: extra.label || "",
    track: extra.track,
    parentElement: extra.parentElement || null,
    contentDocument: extra.contentDocument,
    shadowRoot: extra.shadowRoot || null,
    textContent: extra.textContent || "",
    attributes: extra.attributes || Object.entries(attrs).map(([name, value]) => ({name, value})),
    getAttribute(name) { return Object.prototype.hasOwnProperty.call(attrs, name) ? attrs[name] : null; },
    hasAttribute(name) { return Object.prototype.hasOwnProperty.call(attrs, name); },
    querySelectorAll(selector) { return extra.children && extra.children[selector] || []; }
  };
}

for (const browserName of EXTENSIONS) {
  const popupPath = path.join(ROOT, "browser-extension", browserName, "popup.js");
  const source = fs.readFileSync(popupPath, "utf8");

  test(browserName + ": popup and sidebar reuse one coordinated scan snapshot", () => {
    assert.match(source, /SHARED_SCAN_SNAPSHOT_KEY = "mediagrabSharedScanSnapshots"/);
    assert.match(source, /SHARED_SCAN_MAX_AGE_MS = 120000/);
    assert.match(source, /async function acquireSharedScan\(tab, force\)/);
    assert.match(source, /function settleWithin\(task, timeoutMs, fallback\)/);
    assert.match(source, /const waitDeadline = Date\.now\(\) \+ 5000/);
    assert.match(source, /attempt < 16/);
    assert.match(source, /response && response\.error/);
    assert.match(source, /const staleSnapshot = force \? null : await readSharedScanSnapshot/);
    assert.match(source, /await releaseSharedScan\(activeSharedScanLease\);\s*\/\/ Close the transient browser-action popup/);
    assert.match(source, /function renderSharedScanSnapshot\(snapshot, tab\)/);
    assert.match(source, /await publishSharedScanSnapshot\(tab, snapshotCandidates, pageMeta\)/);
    assert.match(source, /recheckButton\?\.addEventListener\("click", \(\) => scanActiveTab\(\{force: true\}\)\)/);
    const backgroundPath = path.join(ROOT, "browser-extension", browserName, "background.js");
    const background = fs.readFileSync(backgroundPath, "utf8");
    assert.match(background, /const SHARED_SCAN_LEASES_KEY = "mediagrabSharedScanLeases"/);
    assert.match(background, /message\.type !== "mediagrab:shared-scan"/);
    assert.match(background, /let sharedScanLeaseQueue = Promise\.resolve\(\)/);
    assert.match(background, /message\.action === "acquire"/);
    assert.match(background, /message\.action === "release"/);
  });

  test(browserName + ": serializes automatic rescans and coalesces refreshes", () => {
    assert.match(source, /let activeScanInProgress = false;/);
    assert.match(source, /let autoRefreshQueued = false;/);
    assert.match(source, /async function scanActiveTab\(options = \{\}\)/);
    assert.match(source, /if \(activeScanInProgress\) \{\s*if \(automatic\) autoRefreshQueued = true;\s*return;/);
    assert.match(source, /activeScanInProgress = false;\s*if \(sharedScanLease\) await releaseSharedScan\(sharedScanLease\);\s*(?:if \(pendingSidebarTabSwitch\) \{\s*pendingSidebarTabSwitch = false;\s*scanActiveTab\(\{automatic: true\}\);\s*return;\s*\}\s*)?if \(autoRefreshQueued\) \{\s*autoRefreshQueued = false;\s*scheduleCandidateRefresh\(\);/);
    const schedulerStart = source.indexOf("function scheduleCandidateRefresh(");
    assert.notEqual(schedulerStart, -1, "automatic refresh scheduler must exist");
    const schedulerEnd = source.indexOf("\nif (api.storage && api.storage.onChanged)", schedulerStart);
    const scheduler = source.slice(schedulerStart, schedulerEnd);
    assert.equal((scheduler.match(/scanActiveTab\(\{automatic: true\}\)/g) || []).length, 2,
      "both auto-refresh timer paths must use the serialized automatic-scan entry point");
  });

  test(browserName + ": classifies common webpage download types", () => {
    const code = functionSource(source, "classify", "priorityFor") + "\nthis.classify = classify;";
    const context = {URL};
    vm.runInNewContext(code, context);
    assert.equal(context.classify("https://cdn.example.com/photo.webp"), "Image file");
    assert.equal(context.classify("https://cdn.example.com/manual.pdf"), "Document file");
    assert.equal(context.classify("https://cdn.example.com/bundle.tar.gz"), "Archive file");
    assert.equal(context.classify("https://cdn.example.com/font.woff2"), "Font file");
    assert.equal(context.classify("https://cdn.example.com/embed", "frame"), "Web page");
    assert.equal(context.classify("https://cdn.example.com/no-extension", "download"), "Downloadable file");
    assert.equal(context.classify("https://cdn.example.com/unrelated"), null);
    const sizeFilterSource = functionSource(source, "candidatePassesSizeFilter", "applyCandidateFilter") + "\nthis.candidatePassesSizeFilter = candidatePassesSizeFilter;";
    const sizeContext = {};
    vm.runInNewContext(sizeFilterSource, sizeContext);
    assert.equal(sizeContext.candidatePassesSizeFilter({size: 50000}, 100000), false);
    assert.equal(sizeContext.candidatePassesSizeFilter({size: 150000}, 100000), true);
    assert.equal(sizeContext.candidatePassesSizeFilter({size: null}, 100000), true, "unknown sizes remain visible");
  });

  test(browserName + ": native Referer uses a safe HTTP page URL and falls back from about:blank", () => {
    const code = functionSource(source, "safeSourcePageUrl", "sendNative") +
      "\nthis.safeSourcePageUrl = safeSourcePageUrl;";
    const context = {URL};
    vm.runInNewContext(code, context);
    assert.equal(context.safeSourcePageUrl(
      "https://atlantic.bz/watch/672?session=private#player"
    ), "https://atlantic.bz/watch/672");
    assert.equal(context.safeSourcePageUrl("about:blank"), null);
    assert.equal(context.safeSourcePageUrl("javascript:alert(1)"), null);
    assert.equal(context.safeSourcePageUrl("https://user:secret@atlantic.bz/watch/672"), null);
    assert.match(source, /source_page_url:\s*safeSourcePageUrl\(extra\.sourcePage\)\s*\|\|\s*safeSourcePageUrl\(pageMeta\.pageUrl\)/);
  });

  test(browserName + ": subtitle format follows response MIME before a misleading URL suffix", () => {
    const code = functionSource(source, "inferSubtitleFormat", "buildPlayerHlsMasterText") +
      "\nthis.inferSubtitleFormat = inferSubtitleFormat;";
    const context = {URL};
    vm.runInNewContext(code, context);
    assert.equal(context.inferSubtitleFormat("https://cdn.example.test/captions/movie.srt", "text/vtt; charset=utf-8"),
      "vtt", "the server's WebVTT content type overrides an .srt-looking URL");
    assert.equal(context.inferSubtitleFormat("https://cdn.example.test/captions/movie.vtt", "application/x-subrip"),
      "srt", "SubRip MIME is authoritative when the URL suffix is misleading");
    assert.equal(context.inferSubtitleFormat("https://cdn.example.test/captions/movie.srt"), "srt",
      "the URL suffix remains the fallback when response MIME is unavailable");
    assert.match(source, /inferSubtitleFormat\(url, item\.mimeType\)/,
      "the candidate row uses observed response MIME when choosing its displayed/download format");
  });

  test(browserName + ": scans live DOM resource sources and resolves relative URLs", async () => {
    const lazyImage = element("img", {
      "data-src": "/images/lazy.webp",
      "data-srcset": "/images/small.webp 1x, /images/large.webp 2x",
      style: "background-image: url('/images/background.webp')"
    });
    const tinyTracker = element("img", {src: "/images/tracker.gif"}, {naturalWidth: 1, naturalHeight: 1});
    const declaredPixel = element("img", {src: "/images/declared-pixel.png", width: "1", height: "1"});
    const pageIcon = element("link", {rel: "icon", href: "/favicon.ico"});
    const largeBackground = element("div", {style: "background-image: url('/images/hero.webp')"});
    const download = element("a", {href: "/files/manual.pdf", download: ""});
    const archive = element("area", {href: "https://cdn.example.com/archive.zip"});
    const mediaLink = element("a", {href: "https://cdn.example.com/direct.mp4"});
    const duplicateDownload = element("a", {href: "/files/manual.pdf", download: ""});
    const frameImage = element("img", {src: "/frame/image.webp"});
    const frameDocument = {querySelectorAll() { return [frameImage]; }};
    const frame = element("iframe", {src: "/embedded"}, {contentDocument: frameDocument});
    const blockedFrame = element("iframe", {src: "https://external.test/blocked"});
    Object.defineProperty(blockedFrame, "contentDocument", {get() { throw new Error("cross-origin frame"); }});
    const video = element("video", {poster: "/images/poster.jpg"}, {
      currentSrc: "https://media.test/movie.mp4",
      children: {"source": [element("source", {src: "/media/alternate.webm"})]}
    });
    const audio = element("audio", {src: "/audio/episode.ogg"});
    const track = element("track", {src: "/captions/en.vtt"}, {srclang: "en", label: "English"});
    const meta = element("meta", {property: "og:image", content: "/social/preview.png"});
    const nodes = [lazyImage, tinyTracker, declaredPixel, pageIcon, largeBackground, download, duplicateDownload, archive, mediaLink, video, audio, track, frame, blockedFrame, meta];
    const doc = {
      baseURI: "https://page.example.org/watch/index.html",
      querySelectorAll(selector) {
        if (selector.startsWith("a[href]")) return nodes;
        if (selector === "iframe, frame") return [frame, blockedFrame];
        return [];
      }
    };
    const api = {scripting: {executeScript({func}) {
      return Promise.resolve([{result: func()}]);
    }}};
    const context = {URL, api, document: doc,
      performance: {getEntriesByType() { return [
        {name: "https://media.test/network.mp4"},
        {name: "https://page.example.org/images/tracker.gif"},
        {name: "https://page.example.org/images/pixel.gif"}
      ]; }}};
    vm.runInNewContext(functionSource(source, "scanTab", "getObservedCandidates") + "\nthis.scanTab = scanTab;", context);
    const found = await context.scanTab(3);
    const urls = found.map(item => item.url);
    for (const expected of [
      "https://page.example.org/images/lazy.webp",
      "https://page.example.org/images/large.webp",
      "https://page.example.org/images/background.webp",
      "https://page.example.org/images/hero.webp",
      "https://page.example.org/files/manual.pdf",
      "https://cdn.example.com/archive.zip",
      "https://cdn.example.com/direct.mp4",
      "https://media.test/movie.mp4",
      "https://page.example.org/media/alternate.webm",
      "https://page.example.org/audio/episode.ogg",
      "https://page.example.org/captions/en.vtt",
      "https://page.example.org/embedded",
      "https://page.example.org/frame/image.webp",
      "https://media.test/network.mp4"
    ]) assert.ok(urls.includes(expected), "missing " + expected);
    assert.ok(!urls.includes("https://page.example.org/images/small.webp"), "alternate responsive renditions are not duplicated");
    assert.ok(!urls.includes("https://page.example.org/images/tracker.gif"), "1×1 tracking pixels are suppressed from DOM and resource timing");
    assert.ok(!urls.includes("https://page.example.org/images/declared-pixel.png"), "declared 1×1 images are suppressed before load");
    assert.ok(!urls.includes("https://page.example.org/images/pixel.gif"), "known tracking pixel filenames are suppressed");
    assert.ok(!urls.includes("https://page.example.org/images/poster.jpg"), "video posters remain thumbnails, not separate results");
    assert.ok(!urls.includes("https://page.example.org/social/preview.png"), "social preview images are not downloadable candidates");
    assert.ok(!urls.includes("https://page.example.org/favicon.ico"), "site icons are not grabber results");
    assert.equal(urls.filter(url => url === "https://page.example.org/files/manual.pdf").length, 1,
      "duplicate DOM references are emitted once");
    const subtitle = found.find(item => item.hint === "subtitle");
    assert.equal(subtitle.language, "en");
    assert.equal(subtitle.label, "English");
  });

  test(browserName + ": discovers media in player configs, inline scripts, data attributes, and open shadow roots", async () => {
    const data = element("div", {
      "data-sources": '{"sources":[{"file":"https://cdn.example.net/config/1080.m3u8?sig=a","label":"1080p"}]}',
      "data-quality": "1080p"
    });
    const script = element("script", {}, {
      textContent: 'const sources = [{file: "https://cdn.example.net/inline/720.m3u8?sig=b"}, {file: "../inline/audio.m3u8"}];'
    });
    const shadowLink = element("a", {href: "/shadow/stream.m3u8"});
    const shadowRoot = {querySelectorAll(selector) {
      if (selector.startsWith("a[href]")) return [shadowLink];
      return [];
    }};
    const shadowHost = element("div", {}, {shadowRoot});
    const player = {
      getPlaylist() {
        return [{
          file: "/jw/1080.m3u8", label: "1080p", type: "application/vnd.apple.mpegurl",
          tracks: [{kind: "captions", file: "/jw/en.vtt", label: "English", srclang: "en"}]
        }];
      }
    };
    const videojsPlayer = {
      currentSources: () => [{src: "/videojs/720.mp4", type: "video/mp4", label: "720p"}],
      options_: {sources: [{src: "/videojs/720.mp4", type: "video/mp4"}]}
    };
    const hlsEventHandlers = new Map();
    const dispatchedEvents = [];
    const doc = {
      baseURI: "https://page.example.org/watch/",
      dispatchEvent(event) { dispatchedEvents.push(event.type); },
      querySelectorAll(selector) {
        if (selector === "*") return [data, script, shadowHost];
        if (selector.startsWith("[data-setup]")) return [data];
        if (selector === "script:not([src])") return [script];
        if (selector.startsWith("a[href]")) return [];
        if (selector === "iframe, frame") return [];
        return [];
      }
    };
    const pageWindow = {
      jwplayer(index) { return index === 0 ? player : null; },
      videojs: {getPlayers: () => ({main: videojsPlayer})},
      player: {source: {sources: [{file: "/plyr/audio.m3u8", type: "audio/mpegurl"}]}},
      hls: {
        levels: [{url: ["/hls/1080p.m3u8"], width: 1920, height: 1080, bitrate: 2400000, averageBitrate: 2100000,
          audioGroupIds: ["main-audio"], subtitleGroupIds: ["main-subs"],
          codecs: "avc1.640028,mp4a.40.2", frameRate: 59.94, id: "level-1080"}],
        audioTracks: [{url: "/hls/audio-en.m3u8", name: "English", lang: "en",
          groupId: "main-audio", default: true, autoselect: true, channels: "2",
          audioCodec: "mp4a.40.2"}],
        subtitleTracks: [{url: "/hls/subs-bn.m3u8", name: "Bengali", lang: "bn",
          groupId: "main-subs", default: true, autoselect: true, textCodec: "wvtt"}],
        on(eventName, callback) { hlsEventHandlers.set(eventName, callback); }
      },
      Hls: {Events: {
        MANIFEST_PARSED: "hlsManifestParsed",
        AUDIO_TRACKS_UPDATED: "hlsAudioTracksUpdated"
      }}
    };
    pageWindow.wrappedJSObject = pageWindow;
    const executionWorlds = [];
    const frameApi = {
      runtime: browserName === "firefox" ? {getBrowserInfo() { return Promise.resolve({name: "Firefox"}); }} : {},
      scripting: {executeScript({target, world, func}) {
        executionWorlds.push(world || "ISOLATED");
        const current = func();
        return Promise.resolve(world === "MAIN"
          ? [{result: current}]
          : [{result: current}, {result: [{url: "https://frame.example.org/embed/video.m3u8", hint: "video", sourcePage: "https://player.example.org/embed/episode-12"}]}]);
      }}
    };
    const context = {
      URL, document: doc, window: pageWindow, api: frameApi,
      location: {href: "https://page.example.org/watch/episode-12?tracking=private"},
      performance: {getEntriesByType() { return []; }},
      Event: class { constructor(type) { this.type = type; } }
    };
    vm.runInNewContext(functionSource(source, "scanTab", "getObservedCandidates") + "\nthis.scanTab = scanTab;", context);
    const found = await context.scanTab(12);
    assert.ok(hlsEventHandlers.has("hlsManifestParsed"), "the live HLS instance is subscribed to manifest events");
    assert.ok(hlsEventHandlers.has("hlsAudioTracksUpdated"), "the live HLS instance is subscribed to audio-track updates");
    assert.ok(hlsEventHandlers.has("hlsLevelUpdated"), "live level refreshes are observed");
    assert.ok(hlsEventHandlers.has("hlsAudioTrackSwitching"), "audio track switches are observed");
    hlsEventHandlers.get("hlsAudioTracksUpdated")();
    assert.deepEqual(dispatchedEvents, ["mediagrab:hls-state-change"],
      "HLS event callbacks notify the isolated observer to rescan player metadata");
    const byUrl = new Map(found.filter(item => item.hint !== "hls-player-group").map(item => [item.url, item]));
    const playerGroup = found.find(item => item.hint === "hls-player-group");
    assert.ok(playerGroup && playerGroup.playerGroup);
    assert.equal(playerGroup.playerGroup.levels[0].audioGroupId, "main-audio");
    assert.equal(playerGroup.playerGroup.levels[0].averageBandwidth, 2100000);
    assert.equal(playerGroup.playerGroup.audio[0].url, "https://page.example.org/hls/audio-en.m3u8");
    for (const expected of [
      "https://cdn.example.net/config/1080.m3u8?sig=a",
      "https://cdn.example.net/inline/720.m3u8?sig=b",
      "https://page.example.org/inline/audio.m3u8",
      "https://page.example.org/jw/1080.m3u8",
      "https://page.example.org/jw/en.vtt",
      "https://page.example.org/videojs/720.mp4",
      "https://page.example.org/plyr/audio.m3u8",
      "https://page.example.org/hls/1080p.m3u8",
      "https://page.example.org/hls/audio-en.m3u8",
      "https://page.example.org/hls/subs-bn.m3u8",
      "https://page.example.org/shadow/stream.m3u8"
    ]) assert.ok(byUrl.has(expected), "missing embedded media candidate " + expected);
    assert.equal(byUrl.get("https://page.example.org/jw/en.vtt").language, "en");
    assert.equal(byUrl.get("https://page.example.org/hls/1080p.m3u8").averageBandwidth, 2100000);
    assert.equal(byUrl.get("https://page.example.org/jw/en.vtt").label, "English");
    assert.equal(byUrl.get("https://page.example.org/jw/1080.m3u8").label, "1080p");
    assert.equal(byUrl.get("https://page.example.org/videojs/720.mp4").label, "720p");
    assert.equal(byUrl.get("https://page.example.org/hls/1080p.m3u8").height, 1080);
    assert.equal(byUrl.get("https://page.example.org/hls/1080p.m3u8").label, "1080p");
    assert.equal(byUrl.get("https://page.example.org/hls/1080p.m3u8").bandwidth, 2400000);
    assert.equal(byUrl.get("https://page.example.org/hls/1080p.m3u8").audioGroupId, "main-audio");
    assert.equal(byUrl.get("https://page.example.org/hls/1080p.m3u8").subtitleGroupId, "main-subs");
    assert.equal(byUrl.get("https://page.example.org/hls/1080p.m3u8").codecs, "avc1.640028,mp4a.40.2");
    assert.equal(byUrl.get("https://page.example.org/hls/1080p.m3u8").frameRate, 59.94);
    assert.equal(byUrl.get("https://page.example.org/hls/1080p.m3u8").representationId, "level-1080");
    assert.equal(byUrl.get("https://page.example.org/hls/audio-en.m3u8").language, "en");
    assert.equal(byUrl.get("https://page.example.org/hls/audio-en.m3u8").label, "English");
    assert.equal(byUrl.get("https://page.example.org/hls/audio-en.m3u8").groupId, "main-audio");
    assert.equal(byUrl.get("https://page.example.org/hls/audio-en.m3u8").isDefault, true);
    assert.equal(byUrl.get("https://page.example.org/hls/audio-en.m3u8").autoSelect, true);
    assert.equal(byUrl.get("https://page.example.org/hls/audio-en.m3u8").channels, "2");
    assert.equal(byUrl.get("https://page.example.org/hls/audio-en.m3u8").codec, "mp4a.40.2");
    assert.equal(byUrl.get("https://page.example.org/hls/subs-bn.m3u8").groupId, "main-subs");
    assert.equal(byUrl.get("https://page.example.org/hls/subs-bn.m3u8").codec, "wvtt");
    assert.equal(byUrl.get("https://page.example.org/hls/subs-bn.m3u8").language, "bn");

    assert.ok(byUrl.has("https://frame.example.org/embed/video.m3u8"));
    assert.equal(byUrl.get("https://page.example.org/jw/1080.m3u8").sourcePage,
      "https://page.example.org/watch/episode-12");
    assert.equal(byUrl.get("https://frame.example.org/embed/video.m3u8").sourcePage,
      "https://player.example.org/embed/episode-12");
    assert.ok(executionWorlds.includes("ISOLATED"));
    if (browserName === "firefox") assert.ok(!executionWorlds.includes("MAIN"));
    else assert.ok(executionWorlds.includes("MAIN"));
  });

  test(browserName + ": ignores malformed and credential-bearing subtitle URLs", async () => {
    const bad = element("track", {src: "https://user:pass@cdn.example.com/en.vtt"});
    const malformed = element("track", {src: "http://[invalid"});
    const doc = {
      baseURI: "https://page.example.org/",
      querySelectorAll(selector) {
        if (selector.startsWith("a[href]")) return [bad, malformed];
        if (selector === "iframe, frame") return [];
        return [];
      }
    };
    const api = {scripting: {executeScript({func}) { return Promise.resolve([{result: func()}]); }}};
    let executionTarget = null;
    const frameApi = {scripting: {executeScript({target, func}) {
      executionTarget = target;
      return Promise.resolve([{result: func()}]);
    }}};
    const context = {URL, api: frameApi, document: doc, performance: {getEntriesByType() { return []; }}};
    vm.runInNewContext(functionSource(source, "scanTab", "getObservedCandidates") + "\nthis.scanTab = scanTab;", context);
    const found = await context.scanTab(4);
    assert.equal(executionTarget.allFrames, true);
    assert.equal(found.length, 0);
  });
  test(browserName + ": keeps resource timing and DOM scans independently bounded", async () => {
    const anchors = Array.from({length: 1100}, (_, index) =>
      element("a", {href: "/files/" + index + ".pdf", download: ""}));
    const doc = {
      baseURI: "https://page.example.org/",
      querySelectorAll(selector) {
        if (selector.startsWith("a[href]")) return anchors;
        if (selector === "iframe, frame") return [];
        return [];
      }
    };
    const api = {scripting: {executeScript({func}) { return Promise.resolve([{result: func()}]); }}};
    const entries = Array.from({length: 1100}, (_, index) => ({name: "https://cdn.example.com/resource-" + index + ".mp4"}));
    const context = {URL, api, document: doc, performance: {getEntriesByType() { return entries; }}};
    vm.runInNewContext(functionSource(source, "scanTab", "getObservedCandidates") + "\nthis.scanTab = scanTab;", context);
    const found = await context.scanTab(5);
    assert.equal(found.length, 2000, "1000 recent resource entries plus 1000 DOM candidates");
    assert.ok(found.some(item => item.url.endsWith("/resource-100.mp4")));
    assert.ok(found.some(item => item.url.endsWith("/files/999.pdf")));
    assert.ok(!found.some(item => item.url.endsWith("/files/1000.pdf")));
  });



  test(browserName + ": restricts recursive crawl URLs to the public current origin", () => {
    const start = source.indexOf("function isSafeCrawlPageUrl(");
    const end = source.indexOf("\nasync function crawlPages(", start);
    assert.notEqual(start, -1);
    const context = {URL};
    vm.runInNewContext(source.slice(start, end) + "\nthis.isSafeCrawlPageUrl = isSafeCrawlPageUrl;", context);
    assert.equal(context.isSafeCrawlPageUrl("/chapter/2", "https://site.example.org/"), "https://site.example.org/chapter/2");
    assert.equal(context.isSafeCrawlPageUrl("https://cdn.example.net/file", "https://site.example.org/"), null);
    assert.equal(context.isSafeCrawlPageUrl("http://127.0.0.1/admin", "http://127.0.0.1/"), null);
    assert.equal(context.isSafeCrawlPageUrl("https://user:pass@site.example.org/a", "https://site.example.org/"), null);
  });

  test(browserName + ": crawls within depth and page limits while deduplicating cycles", async () => {
    const identityStart = source.indexOf("function candidateDedupKey(");
    const identityEnd = source.indexOf("\nfunction candidateIdentityKey(", identityStart);
    const start = source.indexOf("function isSafeCrawlPageUrl(");
    const end = source.indexOf("\nasync function fetchCrawlPage(", start);
    const context = {URL, DOMException, classify: (url, hint = "") => /\.pdf$/i.test(new URL(url).pathname) || hint === "download" ? "Document file" : null, priorityFor: () => 4};
    vm.runInNewContext(source.slice(identityStart, identityEnd) + "\n" + source.slice(start, end) + "\nthis.crawlPages = crawlPages;", context);
    const graph = {
      "https://site.example.org/": {title:"Home", resources:[{url:"https://cdn.example.org/home.pdf"}],
        pages:["/a", "/b", "https://outside.example.net/skip"]},
      "https://site.example.org/a": {title:"A", resources:[{url:"https://cdn.example.org/a.pdf"}], pages:["/", "/deep"]},
      "https://site.example.org/b": {title:"B", resources:[{url:"https://cdn.example.org/b.pdf"}], pages:["/a"]},
      "https://site.example.org/deep": {title:"Deep", resources:[{url:"https://cdn.example.org/deep.pdf"}], pages:[]}
    };
    const visited=[];
    const result=await context.crawlPages("https://site.example.org/",1,3,async url=>{visited.push(url);return graph[url];});
    assert.deepEqual(visited,["https://site.example.org/","https://site.example.org/a","https://site.example.org/b"]);
    assert.equal(result.pagesScanned,3);
    assert.equal(result.pagesQueued,3);
    assert.equal(result.candidates.length,3);
    assert.ok(result.candidates.every(item=>item.sourceTitle));
  });

  test(browserName + ": follows explicit alternate server pages but keeps each server crawl same-origin", async () => {
    assert.match(source, /addPage\(frameSrc, serverFrame\)/);
    assert.match(source, /const serverFrame =/);
    assert.match(source, /data-server-url/);
    assert.match(source, /const serverNodes = doc\.querySelectorAll/);
    const identityStart = source.indexOf("function candidateDedupKey(");
    const identityEnd = source.indexOf("function candidateIdentityKey(", identityStart);
    const start = source.indexOf("function isSafeCrawlPageUrl(");
    const end = source.indexOf("async function fetchCrawlPage(", start);
    const context = {URL, DOMException, classify: () => "Video file", priorityFor: () => 2};
    vm.runInNewContext(source.slice(identityStart, identityEnd) + ";" +
      source.slice(start, end) + ";this.crawlPages = crawlPages;", context);
    const visited = [];
    const graph = {
      "https://watch.example.org/": {resources: [], pages: [{url: "https://embed.example.net/player/42", serverOption: true}]},
      "https://embed.example.net/player/42": {
        title: "Alternate server",
        resources: [{url: "https://cdn.example.net/stream/master.m3u8", hint: "hls"}],
        pages: ["/related", "https://unrelated.example.com/other"]
      },
      "https://embed.example.net/related": {resources: [], pages: []}
    };
    const result = await context.crawlPages("https://watch.example.org/", 2, 5, async url => {
      visited.push(url);
      return graph[url];
    });
    assert.deepEqual(visited, [
      "https://watch.example.org/",
      "https://embed.example.net/player/42",
      "https://embed.example.net/related"
    ]);
    assert.equal(result.candidates.length, 1);
    assert.equal(result.candidates[0].sourceTitle, "Alternate server");
  });

  test(browserName + ": canonicalizes duplicate crawled media URLs but preserves quality variants", async () => {
    const identityStart = source.indexOf("function candidateDedupKey(");
    const identityEnd = source.indexOf("\nfunction candidateIdentityKey(", identityStart);
    const start = source.indexOf("function isSafeCrawlPageUrl(");
    const end = source.indexOf("\nasync function fetchCrawlPage(", start);
    const context = {URL, DOMException, classify: () => "Video file", priorityFor: () => 2};
    vm.runInNewContext(source.slice(identityStart, identityEnd) + "\n" + source.slice(start, end) + "\nthis.crawlPages = crawlPages;", context);
    const result = await context.crawlPages("https://site.example.org/", 1, 3, async url => ({
      resources: url.endsWith("/a")
        ? [{url:"https://cdn.example.org/movie.mp4?token=old&source=player",hint:"video"},
           {url:"https://cdn.example.org/movie.mp4?expires=123&session_id=one&cache=1",hint:"video"}]
        : [{url:"https://cdn.example.org/movie.mp4?token=new&source=embed",hint:"video"},
           {url:"https://cdn.example.org/movie.mp4?signature=rotated&tracking=abc",hint:"video"},
           {url:"https://cdn.example.org/movie.mp4?quality=720&token=next",hint:"video"}],
      pages: url.endsWith("/") ? ["/a", "/b"] : []
    }));
    assert.equal(result.candidates.length, 2,
      "four URL observations with changing request/session parameters must collapse to one resource");
    assert.ok(result.candidates.some(item => /quality=720/.test(item.url)),
      "a distinct quality URL remains visible");
    const identityContext = {URL};
    vm.runInNewContext(source.slice(identityStart, identityEnd) +
      "\nthis.candidateDedupKey = candidateDedupKey;", identityContext);
    assert.notEqual(
      identityContext.candidateDedupKey("https://cdn.example.org/download?id=alpha&token=1"),
      identityContext.candidateDedupKey("https://cdn.example.org/download?id=beta&token=2"),
      "stable resource IDs must remain distinct even when the endpoint path is shared"
    );
    assert.notEqual(
      identityContext.candidateDedupKey("https://cdn.example.org/stream.m3u8?server=one&token=old"),
      identityContext.candidateDedupKey("https://cdn.example.org/stream.m3u8?server=two&token=new"),
      "switching server IDs on a shared endpoint must produce a distinct candidate"
    );
    assert.equal(
      identityContext.candidateDedupKey("https://cdn.example.org/stream.m3u8?server=one&token=old"),
      identityContext.candidateDedupKey("https://cdn.example.org/stream.m3u8?server=one&token=rotated"),
      "rotating a signed token on the same server must not create a duplicate"
    );
  });


  test(browserName + ": applies canonical duplicate protection at the final render boundary", () => {
    assert.ok(source.includes('function addCandidate(url, item, tabId, pageUrl = "") {\n  const resourceKey = candidateIdentityKey({...item, url});\n  // Keep one row per stable representation, even after metadata enrichment.\n  if (renderedCandidateUrls.has(resourceKey)) return;'));
    assert.ok(source.includes("renderedCandidateUrls.add(resourceKey);"));
  });

  test(browserName + ": preserves the originating iframe URL for native manifest inspection", () => {
    assert.match(source, /source_page_url:\s*safeSourcePageUrl\(extra\.sourcePage\)\s*\|\|\s*safeSourcePageUrl\(pageMeta\.pageUrl\)\s*\|\|\s*undefined/);
    assert.ok(source.includes("sourcePage: liveItem.sourcePage"));
    assert.ok(source.includes("sourcePage: item.sourcePage"));
    assert.ok(source.includes('sourcePage: typeof item.sourcePage === "string" ? item.sourcePage : ""'));
    assert.ok(source.includes("const sourcePage = (() => { try { const page = new URL(location.href); page.search = \"\"; page.hash = \"\"; return page.href; } catch { return \"\"; } })();"));
  });

  test(browserName + ": handles failed pages and stops promptly on cancellation", async () => {
    const start = source.indexOf("function isSafeCrawlPageUrl(");
    const end = source.indexOf("\nasync function fetchCrawlPage(", start);
    const context = {URL, DOMException, classify: (url, hint = "") => /\.pdf$/i.test(new URL(url).pathname) || hint === "download" ? "Document file" : null, priorityFor: () => 4};
    vm.runInNewContext(source.slice(start, end) + "\nthis.crawlPages = crawlPages;", context);
    const result=await context.crawlPages("https://site.example.org/",2,5,async url=>{
      if(url.endsWith("/")) return {resources:[],pages:["/broken"]};
      throw new Error("network failure");
    });
    assert.equal(result.pagesScanned,2);
    assert.equal(result.candidates.length,0);
    const controller=new AbortController();
    controller.abort();
    await assert.rejects(context.crawlPages("https://site.example.org/",1,5,async()=>({resources:[],pages:[]}),null,controller.signal),
      error=>error && error.name==="AbortError");
  });


  test(browserName + ": groups resource types and reports aggregate selection size", () => {
    const start = source.indexOf("function candidateGroupForKind(");
    const end = source.indexOf("\nfunction updateSelectionSummary(", start);
    assert.notEqual(start, -1);
    const context = {URL};
    vm.runInNewContext(source.slice(start, end) + "\nthis.candidateGroupForKind = candidateGroupForKind; this.candidateIsBulkDownloadable = candidateIsBulkDownloadable;", context);
    assert.equal(context.candidateGroupForKind("Video file"), "Video");
    assert.equal(context.candidateGroupForKind("Subtitle file"), "Subtitles");
    assert.equal(context.candidateGroupForKind("HLS playlist"), "Streams");
    assert.equal(context.candidateGroupForKind("Document file"), "Documents");
    assert.equal(context.candidateIsBulkDownloadable({url:"https://cdn.example.com/file.pdf",kind:"Document file"}), true);
    assert.equal(context.candidateIsBulkDownloadable({url:"https://cdn.example.com/master.m3u8",kind:"HLS playlist"}), false);
    assert.equal(context.candidateIsBulkDownloadable({url:"https://cdn.example.com/segment.ts",kind:"Media segment"}), false);
  });

  test(browserName + ": exposes useful scan result details and size confidence", () => {
    const start = source.indexOf("function candidateDetailRows(");
    const end = source.indexOf("\nfunction addCandidate(", start);
    assert.notEqual(start, -1, "candidateDetailRows exists");
    assert.notEqual(end, -1, "candidateDetailRows ends before addCandidate");
    const code = functionSource(source, "candidateHeight", "safeFilenamePart") + "\n" +
      source.slice(start, end) + "\nthis.candidateDetailRows = candidateDetailRows;";
    const context = {
      URL,
      pageMeta: {title: "Example watch page"},
      cleanPageTitle: value => String(value || "").trim(),
      downloadFilename: () => "Example video.mp4",
      formatBytes: value => value + " B",
      formatDuration: value => value ? "1:23" : "",
      resolutionLabel: value => value + "p",
      languageLabel: value => value === "en" ? "English" : value
    };
    vm.runInNewContext(code, context);
    const rows = context.candidateDetailRows("https://cdn.example.com/video.mp4?token=abc",
      {kind: "Video file", size: 1234, estimatedSize: false, sizeSource: "content-range",
        height: 1080, duration: 83}, "https://site.example.org/watch", "Example video", "mp4");
    const details = Object.fromEntries(rows);
    assert.equal(details["Resource type"], "Video file");
    assert.equal(details["File name"], "Example video.mp4");
    assert.equal(details["File size"], "1234 B");
    assert.equal(details["Size information"], "Confirmed by HTTP Content-Range");
    assert.equal(details["Host"], "cdn.example.com");
    assert.equal(details["Resolution"], "1080p");
    assert.equal(details["Duration"], "1:23");
    assert.equal(details["Page title"], "Example watch page");
    assert.equal(details["Found on"], "https://site.example.org/watch");
    assert.equal(details["Resource URL"], "https://cdn.example.com/video.mp4?token=abc");
  });

  test(browserName + ": ignores storage metadata refreshes but rescans when resource identities change", () => {
    const code = functionSource(source, "candidateDedupKey", "candidateIdentityKey") +
      "\n" + functionSource(source, "candidateStorageChangeRequiresScan", "upsertCandidate") +
      "\nthis.candidateStorageChangeRequiresScan = candidateStorageChangeRequiresScan;";
    const context = {URL};
    vm.runInNewContext(code, context);
    const original = [{tabId: 7, url: "https://cdn.example.com/movie.mp4", kind: "Video resource",
      height: 1080, size: 1200, lastSeenAt: 100}];
    const metadataOnly = [{...original[0], size: 2400, lastSeenAt: 200}];
    assert.equal(context.candidateStorageChangeRequiresScan(
      {oldValue: original, newValue: metadataOnly}, 7), false,
    "size and activity timestamp updates must not restart the page scan");
    assert.equal(context.candidateStorageChangeRequiresScan(
      {oldValue: original, newValue: [...metadataOnly, {tabId: 7,
        url: "https://cdn.example.com/extra.mp4", kind: "Video resource"}]}, 7), true,
    "a newly observed resource must be added to the results");
    assert.equal(context.candidateStorageChangeRequiresScan(
      {oldValue: original, newValue: [{...original[0], kind: "Preview clip"}]}, 7), false,
    "classification changes for an existing canonical resource must not rebuild the popup");
    assert.equal(context.candidateStorageChangeRequiresScan(
      {oldValue: original, newValue: [{...original[0], url:
        "https://cdn.example.com/movie.mp4?token=rotated", lastSeenAt: 300}]}, 7), false,
    "rotating signed tokens must not trigger a full refresh");
    assert.equal(context.candidateStorageChangeRequiresScan(
      {oldValue: original, newValue: [{...original[0], url:
        "https://cdn.example.com/movie.mp4?quality=720"}]}, 7), true,
    "a distinct quality variant must still trigger a refresh");
    const withSegments = [...original, {tabId: 7,
      url: "https://cdn.example.com/segment-001.m4s", kind: "Media segment"}];
    assert.equal(context.candidateStorageChangeRequiresScan(
      {oldValue: original, newValue: withSegments}, 7), false,
    "invisible HLS/DASH media segments must not trigger a full popup refresh");
    assert.equal(context.candidateStorageChangeRequiresScan(
      {oldValue: original, newValue: []}, 7), true,
    "removed resources must be reflected in the result list");
    assert.equal(context.candidateStorageChangeRequiresScan(
      {oldValue: original, newValue: [{...original[0], tabId: 8}]}, 7), true,
    "tab-scoped resource removal must be detected");
  });

  test(browserName + ": preserves richer resolution metadata when refreshed candidates merge", () => {
    const code = functionSource(source, "candidateKindScore", "fetchMediaResource") +
      "\n" + functionSource(source, "mergeCandidateMetadata", "scanActiveTab") +
      "\nthis.mergeCandidateMetadata = mergeCandidateMetadata;";
    const context = {};
    vm.runInNewContext(code, context);
    const refreshed = context.mergeCandidateMetadata(
      {kind:"Video file", observed:true, height:null, width:null, duration:0, label:"", size:null},
      {kind:"Video file", height:1080, width:1920, duration:92, label:"1080p",
        size:2500000, estimatedSize:true, thumbnail:"https://cdn.example.com/poster.jpg"}
    );
    assert.equal(refreshed.height, 1080);
    assert.equal(refreshed.width, 1920);
    assert.equal(refreshed.duration, 92);
    assert.equal(refreshed.label, "1080p");
    assert.equal(refreshed.size, 2500000);
    assert.equal(refreshed.thumbnail, "https://cdn.example.com/poster.jpg");
    assert.equal(refreshed.observed, true);
    const upgradedLabel = context.mergeCandidateMetadata(
      {kind:"Video file", label:"Video"},
      {kind:"Video file", label:"1080p"}
    );
    assert.equal(upgradedLabel.label, "1080p",
      "a generic label from an earlier scan must not block later resolution metadata");
    const richer = context.mergeCandidateMetadata(
      {height:1080, label:"1080p", size:9000, estimatedSize:false},
      {height:720, label:"720p", size:10000, estimatedSize:true}
    );
    assert.equal(richer.height, 1080, "a later poorer scan cannot downgrade resolution");
    assert.equal(richer.size, 9000, "a later estimate cannot replace an existing size");
  });

  test(browserName + ": hides HLS child playlists across rotating signed URLs", () => {
    const identity = functionSource(source, "candidateDedupKey", "candidateVariantFacts");
    const mark = functionSource(source, "markExpandedHlsVariantUrlsAsGrouped", "hideHlsChildUrl");
    const hide = functionSource(source, "hideHlsChildUrl", "expandHlsVariantTree");
    const context = {URL, Set};
    vm.runInNewContext(identity + "\n" + mark + "\n" + hide +
      "\nthis.candidateDedupKey = candidateDedupKey; this.markExpandedHlsVariantUrlsAsGrouped = markExpandedHlsVariantUrlsAsGrouped; this.hideHlsChildUrl = hideHlsChildUrl;", context);
    const hidden = new Set();
    context.hideHlsChildUrl("https://cdn.example.com/nested-master.m3u8?token=old", hidden);
    context.markExpandedHlsVariantUrlsAsGrouped([
      {url:"https://cdn.example.com/720.m3u8?token=one"},
      {url:"https://cdn.example.com/1080.m3u8?token=two"},
      {label:"invalid"}
    ], hidden);
    assert.equal(hidden.size, 3);
    assert.ok(hidden.has(context.candidateDedupKey("https://cdn.example.com/720.m3u8?token=new")));
    assert.ok(hidden.has(context.candidateDedupKey("https://cdn.example.com/1080.m3u8?token=rotated")));
    assert.ok(hidden.has(context.candidateDedupKey("https://cdn.example.com/nested-master.m3u8?token=refreshed")));
  });

  test(browserName + ": keeps HLS master identity stable and merges quality options across refreshes", () => {
    const identityStart = source.indexOf("function candidateDedupKey(");
    const identityEnd = source.indexOf("\nasync function fetchMediaResource(", identityStart);
    const mergeStart = source.indexOf("function candidateCanMerge(");
    const mergeEnd = source.indexOf("\nasync function probeVideoMetadata(", mergeStart);
    const code = source.slice(identityStart, identityEnd) + "\n" +
      source.slice(mergeStart, mergeEnd) +
      "\nthis.candidateIdentityKey = candidateIdentityKey; this.candidateVariantsCompatible = candidateVariantsCompatible; this.mergeCandidateMetadata = mergeCandidateMetadata;";
    const context = {URL};
    vm.runInNewContext(code, context);
    const url = "https://cdn.example.com/master.m3u8?token=rotates";
    const first = {
      url, kind:"Video file", mediaKind:"hls", height:1080, bandwidth:4200000,
      variants:[
        {url:"https://cdn.example.com/720.m3u8?token=old",height:720,bandwidth:1800000,label:"720p"},
        {url:"https://cdn.example.com/1080.m3u8?token=old",height:1080,bandwidth:4200000,label:"1080p"}
      ]
    };
    const partialRefresh = {
      url:"https://cdn.example.com/master.m3u8?token=new", kind:"Video file", mediaKind:"hls",
      height:720, bandwidth:1800000,
      variants:[{url:"https://cdn.example.com/720.m3u8?token=new",height:720,bandwidth:1800000,label:"720p"}]
    };
    assert.equal(context.candidateIdentityKey(first), context.candidateIdentityKey(partialRefresh),
      "the preferred quality must not become the master playlist's identity");
    assert.equal(context.candidateVariantsCompatible(first, partialRefresh), true);
    const merged = context.mergeCandidateMetadata(first, partialRefresh);
    assert.equal(merged.variants.length, 2, "a partial refresh must not discard a previously discovered quality");
    assert.equal(merged.variants[0].height, 1080, "the highest known quality remains available");
    assert.equal(merged.height, 1080, "the group's preferred quality remains stable");

    const placeholder = {url:"https://cdn.example.com/master.m3u8?token=old",kind:"HLS playlist"};
    assert.equal(context.candidateVariantsCompatible(placeholder, first), true,
      "an unexpanded master placeholder must be enrichable by its expanded group");
    const upgraded = context.mergeCandidateMetadata(placeholder, first);
    assert.equal(upgraded.kind, "Video file");
    assert.equal(upgraded.mediaKind, "hls");
    assert.equal(upgraded.variants.length, 2);
    const preserved = context.mergeCandidateMetadata(first, placeholder);
    assert.equal(preserved.kind, "Video file",
      "a later failed manifest inspection must not demote the expanded group");
    assert.equal(preserved.variants.length, 2);
  });

  test(browserName + ": merges refreshed signed URLs without losing metadata or collapsing quality variants", () => {
    const code = source.slice(source.indexOf("function candidateDedupKey("), source.indexOf("\nasync function fetchMediaResource", source.indexOf("function candidateDedupKey("))) +
      "\n" + source.slice(source.indexOf("function candidateCanMerge("), source.indexOf("\nasync function probeVideoMetadata", source.indexOf("function candidateCanMerge("))) +
      "\nthis.candidateDedupKey = candidateDedupKey; this.candidateIdentityKey = candidateIdentityKey; this.retainCandidateMetadata = retainCandidateMetadata; this.mergeCandidateMetadata = mergeCandidateMetadata;";
    const context = {URL};
    vm.runInNewContext(code, context);
    const cache = new Map();
    const first = context.retainCandidateMetadata(cache, 7, {
      url:"https://cdn.example.com/movie.m3u8?token=old", kind:"Video file",
      height:null, width:null, size:1200, estimatedSize:true
    });
    const refreshed = context.retainCandidateMetadata(cache, 7, {
      url:"https://cdn.example.com/movie.m3u8?token=new", kind:"Video file",
      height:1080, width:1920, label:"1080p", size:1400, estimatedSize:false
    });
    assert.equal(refreshed.height, 1080);
    assert.equal(refreshed.width, 1920);
    assert.equal(refreshed.size, 1400, "confirmed size replaces an estimate");
    assert.equal(refreshed.estimatedSize, false);
    assert.match(refreshed.url, /token=new/, "the current signed URL replaces a stale token");

    const queryCache = new Map();
    context.retainCandidateMetadata(queryCache, 8, {
      url:"https://cdn.example.com/movie.mp4?quality=1080&auth_key=old",
      kind:"Video file", height:1080, width:1920, label:"1080p"
    });
    const reordered = context.retainCandidateMetadata(queryCache, 8, {
      url:"https://cdn.example.com/movie.mp4?auth_key=new&quality=1080",
      kind:"Video resource", height:null, width:null, label:"Video"
    });
    assert.equal(queryCache.size, 1,
      "reordered query parameters and alternate auth-key names must not create duplicate rows");
    assert.match(reordered.url, /auth_key=new/,
      "the merged row must retain the latest working signed URL");
    const conflictingMetadata = context.retainCandidateMetadata(queryCache, 8, {
      url:"https://cdn.example.com/movie.mp4?quality=1080&token=refreshed",
      kind:"Video file", height:720, width:1280, label:"720p"
    });
    assert.equal(queryCache.size, 1,
      "conflicting metadata for one canonical URL must not create another resource row");
    assert.equal(conflictingMetadata.height, 1080,
      "a conflicting later probe must not overwrite already-known dimensions");
    context.retainCandidateMetadata(queryCache, 8, {
      url:"https://cdn.example.com/movie.mp4?quality=720&auth_key=third",
      kind:"Video file", height:720, width:1280, label:"720p"
    });
    assert.equal(queryCache.size, 2,
      "meaningful quality query parameters must remain part of resource identity");
    const lower = context.retainCandidateMetadata(cache, 7, {
      url:"https://cdn.example.com/movie.m3u8?quality=720&token=third", kind:"Video file",
      height:720, width:1280, bandwidth:2500000, label:"720p"
    });
    assert.equal(lower.height, 720, "a distinct quality variant remains separate");
    assert.equal(cache.size, 2);
    assert.equal(first.height, null);
  });

  test(browserName + ": merges equivalent candidates but preserves distinct quality variants", () => {
    const identityStart = source.indexOf("function candidateDedupKey(");
    const identityEnd = source.indexOf("\nasync function fetchMediaResource", identityStart);
    const cacheStart = source.indexOf("function candidateCanMerge(");
    const cacheEnd = source.indexOf("\nasync function probeVideoMetadata(", cacheStart);
    const code = source.slice(identityStart, identityEnd) + "\n" +
      source.slice(cacheStart, cacheEnd) +
      "\nthis.upsertCandidate = upsertCandidate;";
    const context = {URL};
    vm.runInNewContext(code, context);
    const candidates = new Map();
    context.upsertCandidate(candidates, {
      url:"https://cdn.example.com/movie.mp4?token=old", kind:"Video file",
      height:null, width:null, label:"Video"
    });
    context.upsertCandidate(candidates, {
      url:"https://cdn.example.com/movie.mp4?token=new", kind:"Video file",
      height:1080, width:1920, label:"1080p"
    });
    assert.equal(candidates.size, 1, "signed URL refresh and missing metadata must merge");
    assert.equal([...candidates.values()][0].height, 1080);
    context.upsertCandidate(candidates, {
      url:"https://cdn.example.com/movie.mp4?token=other", kind:"Video element source",
      height:null, width:null, label:"Video"
    });
    assert.equal(candidates.size, 1,
      "the same video URL discovered under a different video kind must not create a duplicate");
    assert.equal([...candidates.values()][0].height, 1080,
      "the duplicate discovery must inherit the known resolution");

    context.upsertCandidate(candidates, {
      url:"https://cdn.example.com/movie.mp4?token=other", kind:"Downloadable file",
      height:null, width:null, label:""
    });
    assert.equal(candidates.size, 1,
      "a generic download classification of the same URL must not create another row");
    assert.equal([...candidates.values()][0].height, 1080,
      "a weaker classification must not erase the known video resolution");

    const genericFirst = new Map();
    context.upsertCandidate(genericFirst, {
      url:"https://cdn.example.com/another.mp4?token=old", kind:"Downloadable file",
      height:null, width:null, label:""
    });
    context.upsertCandidate(genericFirst, {
      url:"https://cdn.example.com/another.mp4?token=new", kind:"Video resource",
      height:720, width:1280, label:"720p"
    });
    assert.equal(genericFirst.size, 1,
      "a later video classification must enrich the original generic candidate");
    assert.equal([...genericFirst.values()][0].kind, "Video resource",
      "the most informative resource classification must win");
    assert.equal([...genericFirst.values()][0].height, 720,
      "the enriched candidate must retain its detected resolution");

    context.upsertCandidate(candidates, {
      url:"https://cdn.example.com/movie.mp4?quality=720&token=third", kind:"Video file",
      height:720, width:1280, bandwidth:2500000, label:"720p"
    });
    assert.equal(candidates.size, 2, "different quality variants must remain separate");
    assert.deepEqual([...candidates.values()].map(item => item.height).sort((a,b)=>b-a), [1080,720]);
  });

  test(browserName + ": retains the best video metadata across repeated scans", () => {
    const identityStart = source.indexOf("function candidateDedupKey(");
    const identityEnd = source.indexOf("\nasync function fetchMediaResource", identityStart);
    const cacheStart = source.indexOf("function candidateCanMerge(");
    const cacheEnd = source.indexOf("\nasync function probeVideoMetadata(", cacheStart);
    const code = source.slice(identityStart, identityEnd) + "\n" +
      source.slice(cacheStart, cacheEnd) +
      "\nthis.retainCandidateMetadata = retainCandidateMetadata;";
    const context = {URL};
    vm.runInNewContext(code, context);
    const cache = new Map();
    const first = context.retainCandidateMetadata(cache, 42, {
      url: "https://cdn.example.com/movie.mp4", kind: "Video file",
      width: 1920, height: 1080, label: "1080p", duration: 90
    });
    const second = context.retainCandidateMetadata(cache, 42, {
      url: "https://cdn.example.com/movie.mp4", kind: "Video file",
      width: null, height: null, label: "", duration: null
    });
    assert.equal(first.height, 1080);
    assert.equal(second.height, 1080, "a later scan with missing dimensions must retain the first resolution");
    assert.equal(second.width, 1920);
    assert.equal(second.label, "1080p");
    assert.equal(second.duration, 90);
    const otherTab = context.retainCandidateMetadata(cache, 43, {
      url: "https://cdn.example.com/movie.mp4", kind: "Video file",
      width: null, height: null
    });
    assert.equal(otherTab.height, null, "metadata must not leak between tabs");
  });

  test(browserName + ": persists best resolution across popup lifetimes and skips redundant probes", async () => {
    const identityStart = source.indexOf("function candidateDedupKey(");
    const identityEnd = source.indexOf("\nasync function fetchMediaResource", identityStart);
    const cacheStart = source.indexOf("const candidateMetadataCache = new Map()");
    const cacheEnd = source.indexOf("\nconst typeFilter =", cacheStart);
    const mergeStart = source.indexOf("function candidateCanMerge(");
    const mergeEnd = source.indexOf("\nasync function probeVideoMetadata(", mergeStart);
    const code = source.slice(identityStart, identityEnd) + "\n" +
      source.slice(cacheStart, cacheEnd) + "\n" +
      source.slice(mergeStart, mergeEnd) +
      "\nthis.retainCandidateMetadata = retainCandidateMetadata;" +
      " this.hydrateCandidateMetadataCache = hydrateCandidateMetadataCache;" +
      " this.persistCandidateMetadataCache = persistCandidateMetadataCache;" +
      " this.cache = candidateMetadataCache;";
    const storage = {value: {}, async get(key) { return {[key]: this.value[key]}; },
      async set(values) { Object.assign(this.value, values); }};
    const makeContext = () => ({URL, api: {storage: {session: storage}},
      console: {debug() {}}});
    const firstContext = makeContext();
    vm.runInNewContext(code, firstContext);
    const first = firstContext.retainCandidateMetadata(firstContext.cache, 42, {
      url: "https://cdn.example.com/movie.mp4?token=first", kind: "Video file",
      width: 1920, height: 1080, duration: 91, label: "1080p"
    });
    assert.equal(first.height, 1080);
    await firstContext.persistCandidateMetadataCache();

    // Simulate closing and reopening the popup: a fresh JS context must recover
    // the previous dimensions from browser session storage.
    const reopened = makeContext();
    vm.runInNewContext(code, reopened);
    await reopened.hydrateCandidateMetadataCache();
    const later = reopened.retainCandidateMetadata(reopened.cache, 42, {
      url: "https://cdn.example.com/movie.mp4?token=rotated", kind: "Video file",
      width: null, height: null, duration: null, label: "Video"
    });
    assert.equal(later.height, 1080, "reopened popup retains the first successful resolution");
    assert.equal(later.width, 1920);
    assert.equal(later.duration, 91);
    assert.equal(later.label, "1080p");
    assert.equal(reopened.cache.size, 1, "rotated signed URL does not create another cached resource");
    await reopened.persistCandidateMetadataCache();
    assert.equal(storage.value.mediagrabCandidateMetadataCache.length, 1);
  });

  test(browserName + ": rescans render retained metadata instead of raw scan results", () => {
    assert.match(source, /const candidateMetadataCache = new Map\(\)/);
    assert.match(source, /CANDIDATE_METADATA_CACHE_KEY = "mediagrabCandidateMetadataCache"/);
    assert.ok(source.includes("await hydrateCandidateMetadataCache()"));
    assert.ok(source.includes("await persistCandidateMetadataCache()"));
    assert.ok(source.includes("const retained = retainCandidateMetadata(candidateMetadataCache, tab.id, item)"));
    assert.ok(source.includes("!candidateHeight(item)"),
      "cached resolution is merged before unresolved-video probing");
    assert.match(source, /const retained = retainCandidateMetadata\(candidateMetadataCache, tab\.id, item\)/);
    assert.match(source, /const snapshotCandidates = sorted\.slice\(0, MAX_CANDIDATES\)\.map\(\(\[, item\]\) => \{/);
    assert.match(source, /for \(const item of snapshotCandidates\) addCandidate\(item\.url, item, tab\.id, tab\.url\)/);
  });

  test(browserName + ": carries video element dimensions into discovered resource candidates", () => {
    assert.match(source, /const mediaMetadata = tag === "video" \? \{/);
    assert.match(source, /width: Number\(element\.videoWidth\) \|\| null/);
    assert.match(source, /height: Number\(element\.videoHeight\) \|\| null/);
    assert.match(source, /add\(element\.currentSrc \|\| element\.getAttribute\("src"\), hint, mediaMetadata\)/);
    assert.match(source, /for \(const child of element\.querySelectorAll\("source"\)\) add\(child\.getAttribute\("src"\), hint, mediaMetadata\)/);
    assert.match(source, /width: Number\.isFinite\(item\.width\).*height: Number\.isFinite\(item\.height\)/s);
  });

  test(browserName + ": parses resolution labels as a fallback when dimensions are absent", () => {
    const code = functionSource(source, "candidateHeight", "safeFilenamePart");
    const context = {};
    vm.runInNewContext(code + "\nthis.candidateHeight = candidateHeight;", context);
    assert.equal(context.candidateHeight({label: "1080p"}), 1080);
    assert.equal(context.candidateHeight({label: "Video · 720p"}), 720);
    assert.equal(context.candidateHeight({height: 1440, label: "720p"}), 1440);
    assert.equal(context.candidateHeight({label: "Video"}), 0);
  });

  test(browserName + ": keeps same-URL quality representations separate and suppresses ambiguous partial repeats", () => {
    const identityStart = source.indexOf("function candidateDedupKey(");
    const identityEnd = source.indexOf("\nasync function fetchMediaResource(", identityStart);
    const mergeStart = source.indexOf("function candidateCanMerge(");
    const mergeEnd = source.indexOf("\nfunction mergeCandidateMetadata(", mergeStart);
    const cacheStart = source.indexOf("function mergeCandidateMetadata(");
    const cacheEnd = source.indexOf("\nasync function probeVideoMetadata(", cacheStart);
    const code = source.slice(identityStart, identityEnd) + "\n" +
      source.slice(mergeStart, mergeEnd) + "\n" +
      source.slice(cacheStart, cacheEnd) +
      "\nthis.upsertCandidate = upsertCandidate; this.retainCandidateMetadata = retainCandidateMetadata;";
    const context = {URL};
    vm.runInNewContext(code, context);
    const candidates = new Map();
    context.upsertCandidate(candidates, {
      url: "https://cdn.example.com/shared.mp4?token=a", kind: "Video file", width: 1280, height: 720, bandwidth: 1800000
    });
    context.upsertCandidate(candidates, {
      url: "https://cdn.example.com/shared.mp4?token=b", kind: "Video file", width: 1920, height: 1080, bandwidth: 4200000
    });
    assert.equal(candidates.size, 2, "different stream representations on one URL must remain separate");
    const cache = new Map();
    context.retainCandidateMetadata(cache, 7, {
      url: "https://cdn.example.com/shared.mp4?token=a", kind: "Video file", width: 1280, height: 720, bandwidth: 1800000
    });
    context.retainCandidateMetadata(cache, 7, {
      url: "https://cdn.example.com/shared.mp4?token=b", kind: "Video file", width: 1920, height: 1080, bandwidth: 4200000
    });
    const ambiguous = context.retainCandidateMetadata(cache, 7, {
      url: "https://cdn.example.com/shared.mp4?token=c", kind: "Video file", width: null, height: null
    });
    assert.equal(ambiguous, null, "a partial repeat must not borrow an arbitrary variant or create a third row");
    assert.equal(cache.size, 2);

    const progressive = new Map();
    context.retainCandidateMetadata(progressive, 7, {
      url: "https://cdn.example.com/progressive.mp4?token=a", kind: "Video file", width: null, height: null
    });
    context.retainCandidateMetadata(progressive, 7, {
      url: "https://cdn.example.com/progressive.mp4?token=b", kind: "Video file", width: 1280, height: 720
    });
    context.retainCandidateMetadata(progressive, 7, {
      url: "https://cdn.example.com/progressive.mp4?token=c", kind: "Video file", width: 1920, height: 1080
    });
    const progressivePartial = context.retainCandidateMetadata(progressive, 7, {
      url: "https://cdn.example.com/progressive.mp4?token=d", kind: "Video file", width: null, height: null
    });
    assert.equal(progressivePartial, null,
      "an initially unresolved candidate must be promoted to representation identity before a second quality appears");
    assert.equal(progressive.size, 2);

    const single = new Map();
    context.retainCandidateMetadata(single, 7, {
      url: "https://cdn.example.com/single.mp4?token=a", kind: "Video file", width: 1920, height: 1080
    });
    const enriched = context.retainCandidateMetadata(single, 7, {
      url: "https://cdn.example.com/single.mp4?token=b", kind: "Video file", width: null, height: null
    });
    assert.equal(enriched.height, 1080, "a unique partial repeat must retain its known resolution");
    assert.equal(single.size, 1);
  });

  test(browserName + ": enriches duplicate scan and manifest candidates instead of discarding metadata", () => {
    assert.match(source, /upsertCandidate\(found, candidate\)/);
    assert.match(source, /upsertCandidate\(expanded, row\)/);
    assert.match(source, /candidateCanMerge\(existing, item\)/);
    assert.match(source, /Probe every unresolved direct-video candidate/);
    assert.match(source, /\/Video\/\.test\(String\(item\.kind \|\| ""\)\) \|\| item\.kind === "Preview clip"/,
      "all browser-observed video resource kinds, including Video resource, must be probed");
    assert.match(source, /Math\.min\(4, targets\.length\)/, "video probes use bounded concurrency");
    assert.ok(!source.slice(source.indexOf("const unresolvedVideos ="), source.indexOf("if (unresolvedVideos.length)")).includes(".slice(0, 3)"));
    assert.ok(source.includes('"metadataProbeAttemptedAt"'), "probe cooldown survives candidate merges");
  });

  test(browserName + ": synthesizes linked HLS audio and subtitle groups from player metadata", () => {
    assert.match(source, /hint === "hls-player-group"/);
    assert.match(source, /playerGroup: \{levels: playerLevels, audio: playerTracks\.audio, subtitles: playerTracks\.subtitles\}/);
    assert.match(source, /for \(const row of splitHlsVariantRows\(\[group\]\)\) upsertCandidate\(expanded, row\)/,
      "synthetic player groups must render each quality as its own candidate");
    const code = functionSource(source, "buildPlayerHlsMasterText", "expandHlsManifest") +
      "\nthis.buildPlayerHlsMasterText = buildPlayerHlsMasterText;";
    const context = {};
    vm.runInNewContext(code, context);
    const master = context.buildPlayerHlsMasterText({
      levels: [
        {urls:["https://cdn.example.net/v/1080.m3u8"], width:1920, height:1080,
          bandwidth:5200000, averageBandwidth:4700000, audioGroupId:"aud-main", subtitleGroupId:"subs-main",
          codecs:"avc1.640028,mp4a.40.2", frameRate:25},
        {urls:["https://cdn.example.net/v/720.m3u8"], width:1280, height:720,
          bandwidth:2600000, audioGroupId:"aud-main", subtitleGroupId:"subs-main"}
      ],
      audio: [
        {url:"", groupId:"aud-main", language:"en",
          label:"Embedded English", channels:"2", isDefault:true, autoSelect:true, inBand:true},
        {url:"https://cdn.example.net/a/pt.m3u8", groupId:"aud-main", language:"pt",
          label:"Portuguese", channels:"2"},
        {url:"https://cdn.example.net/a/unrelated.m3u8", groupId:"other", language:"fr",
          label:"French"}
      ],
      subtitles: [
        {url:"https://cdn.example.net/s/en.m3u8", groupId:"subs-main", language:"en",
          label:"English", isDefault:true}
      ]
    });
    assert.match(master, /TYPE=AUDIO,GROUP-ID="aud-main"/);
    assert.match(master, /TYPE=SUBTITLES,GROUP-ID="subs-main"/);
    assert.match(master, /AUDIO="aud-main",SUBTITLES="subs-main"/);
    assert.match(master, /RESOLUTION=1920x1080/);
    assert.match(master, /BANDWIDTH=5200000/);
    assert.match(master, /AVERAGE-BANDWIDTH=4700000/);
    assert.match(master, /https:\/\/cdn\.example\.net\/a\/pt\.m3u8/);
    assert.match(master, /NAME="Embedded English"/);
    assert.doesNotMatch(master, /URI=""/, "in-band audio must not be serialized with an empty URI");
    assert.doesNotMatch(master, /unrelated\.m3u8/);
    assert.equal(master.split("#EXT-X-STREAM-INF:").length - 1, 2);
  });

  test(browserName + ": splits HLS master qualities into independent downloadable candidates", async () => {
    const start = source.indexOf("async function expandHlsManifest(");
    const end = source.indexOf("\nasync function expandDashManifest(", start);
    const helperStart = source.indexOf("function splitHlsVariantRows(");
    const helperEnd = source.indexOf("\nfunction markExpandedHlsVariantUrlsAsGrouped(", helperStart);
    const parserStart = source.indexOf("function parseHlsAttributes(");
    const parserEnd = source.indexOf("\nasync function expandHlsManifest(", parserStart);
    const code = source.slice(parserStart, parserEnd) + "\n" + source.slice(start, end) +
      "\n" + source.slice(helperStart, helperEnd) +
      "\nthis.expandHlsManifest = expandHlsManifest; this.splitHlsVariantRows = splitHlsVariantRows;";
    const masterUrl = "https://media.example.org/movie/master.m3u8";
    const playlist = ["#EXTM3U",
      '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="English",LANGUAGE="en",DEFAULT=YES,AUTOSELECT=YES',
      '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="Português",LANGUAGE="pt",URI="../audio/pt.m3u8"',
      '#EXT-X-STREAM-INF:BANDWIDTH=900000,AVERAGE-BANDWIDTH=780000,RESOLUTION=640x360,AUDIO="aud"', "hls-360p.m3u8",
      '#EXT-X-STREAM-INF:BANDWIDTH=2400000,AVERAGE-BANDWIDTH=1900000,RESOLUTION=1280x720,AUDIO="aud"', "hls-720p.m3u8", ""].join("\n");
    const context = {URL, pageMeta:{videoUrl:"",duration:0,thumbnail:""},candidateDedupKey:value=>value};
    vm.runInNewContext(code, context);
    const rows = await context.expandHlsManifest(masterUrl,{kind:"HLS playlist",observed:false},{url:masterUrl,text:playlist});
    const split = context.splitHlsVariantRows(rows);
    const videos = split.filter(item=>item.kind==="Video file");
    const audio = split.filter(item=>item.kind==="Audio file");
    assert.equal(videos.length,2);
    assert.deepEqual(Array.from(videos,item=>item.height),[360,720]);
    assert.deepEqual(Array.from(videos,item=>item.bandwidth),[900000,2400000]);
    assert.deepEqual(Array.from(videos,item=>item.averageBandwidth),[780000,1900000]);
    assert.deepEqual(Array.from(videos,item=>item.label),["360p","720p"]);
    assert.deepEqual(Array.from(videos,item=>item.url),[
      "https://media.example.org/movie/hls-360p.m3u8","https://media.example.org/movie/hls-720p.m3u8"]);
    assert.ok(videos.every(item=>!Array.isArray(item.variants)));
    assert.ok(videos.every(item=>item.observedUrl===masterUrl));
    assert.ok(videos.every(item=>item.audioUrl===null));
    assert.ok(videos.every(item=>item.audioLabel==="Embedded audio · English"));
    assert.ok(videos.every(item=>item.audioChoices.length===2));
    assert.deepEqual(Array.from(videos[0].audioChoices, choice=>choice.language), ["en","pt"]);
    assert.deepEqual(Array.from(videos[0].audioChoices, choice=>choice.isDefault), [true,false]);
    assert.deepEqual(Array.from(videos[0].audioChoices, choice=>choice.inBand), [true,false]);
    assert.equal(videos[0].audioChoices[0].url, "");
    assert.equal(audio.length,1);
    assert.equal(audio[0].language, "pt");
    const single = await context.expandHlsManifest(masterUrl,{observed:false},
      {url:masterUrl,text:["#EXTM3U",'#EXT-X-STREAM-INF:BANDWIDTH=900000,RESOLUTION=640x360',"hls-360p.m3u8",""].join("\n")});
    assert.equal(context.splitHlsVariantRows(single).filter(item=>item.kind==="Video file").length,1);
  });

  test(browserName + ": recursively expands nested HLS masters instead of hiding their quality variants", async () => {
    const start = source.indexOf("async function expandHlsManifest(");
    const end = source.indexOf("\nasync function expandDashManifest(", start);
    const parserStart = source.indexOf("function parseHlsAttributes(");
    const parserEnd = source.indexOf("\nasync function expandHlsManifest(", parserStart);
    const code = source.slice(parserStart, parserEnd) + "\n" +
      source.slice(start, end) + "\nthis.expandHlsManifest = expandHlsManifest; this.expandHlsVariantTree = expandHlsVariantTree;";
    const rootUrl = "https://media.example.org/movie/master.m3u8";
    const nestedUrl = "https://media.example.org/movie/levels/high-master.m3u8";
    const rootText = [
      "#EXTM3U",
      '#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360',
      "levels/360.m3u8",
      '#EXT-X-STREAM-INF:BANDWIDTH=3000000,RESOLUTION=1920x1080',
      "levels/high-master.m3u8",
      ""
    ].join("\n");
    const nestedText = [
      "#EXTM3U",
      '#EXT-X-STREAM-INF:BANDWIDTH=1400000,RESOLUTION=854x480,AUDIO="nested-aud",SUBTITLES="nested-subs"',
      "480.m3u8",
      '#EXT-X-STREAM-INF:BANDWIDTH=5000000,RESOLUTION=2560x1440,AUDIO="nested-aud",SUBTITLES="nested-subs"',
      "1440.m3u8",
      '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="nested-aud",NAME="English",LANGUAGE="en",DEFAULT=YES,URI="../audio/en.m3u8"',
      '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="nested-aud",NAME="Português",LANGUAGE="pt",URI="../audio/pt.m3u8"',
      '#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="nested-subs",NAME="English CC",LANGUAGE="en",URI="../subs/en.vtt"',
      '#EXT-X-STREAM-INF:BANDWIDTH=128000,CODECS="mp4a.40.2"',
      "audio-only.m3u8",
      ""
    ].join("\n");
    const requests = [];
    const context = {
      URL, pageMeta: {videoUrl: "", duration: 0, thumbnail: ""},
      candidateDedupKey: value => value,
      fetchHlsManifestText: async url => {
        requests.push(url);
        if (url.endsWith("/levels/high-master.m3u8")) return {url, text: nestedText};
        if (url.endsWith("/levels/audio-only-master.m3u8")) return {url, text: [
          "#EXTM3U", '#EXT-X-STREAM-INF:BANDWIDTH=96000,CODECS="mp4a.40.2"',
          "audio-only-leaf.m3u8", ""
        ].join("\n")};
        if (url.endsWith("/levels/360.m3u8") || url.endsWith("/levels/480.m3u8") || url.endsWith("/levels/1440.m3u8")) {
          return {url, text: "#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6,\nsegment.ts\n#EXT-X-ENDLIST"};
        }
        throw new Error("Unexpected playlist " + url);
      }
    };
    vm.runInNewContext(code, context);
    const rootRows = await context.expandHlsManifest(rootUrl, {observed: false}, {url: rootUrl, text: rootText});
    const rootGroup = rootRows.find(row => row.variants);
    const state = {results: new Map(), visited: new Set([rootUrl]), hiddenChildren: new Set(),
      remaining: 64, renditionRows: []};
    const flattened = await context.expandHlsVariantTree(rootGroup.variants, {observed: false}, state, 0);
    assert.deepEqual(Array.from(flattened, variant => variant.height), [360, 480, 1440]);
    assert.ok(state.hiddenChildren.has(nestedUrl),
      "a nested master is hidden only after its variants are expanded");
    assert.ok(state.hiddenChildren.has("https://media.example.org/movie/levels/360.m3u8"),
      "a leaf playlist is hidden after successful inspection");
    assert.ok(state.hiddenChildren.has("https://media.example.org/movie/levels/1440.m3u8"));
    assert.deepEqual(Array.from(flattened[1].audioChoices, track => track.language), ["en", "pt"]);
    assert.equal(flattened[2].width, 2560);
    assert.ok(state.renditionRows.some(row => row.audioOnly === true),
      "audio-only variants in nested masters remain visible as audio downloads");
    assert.deepEqual(
      Array.from(state.renditionRows.filter(row => row.kind === "Audio file" && row.audioOnly !== true), row => row.language).sort(),
      ["en", "pt"]
    );

    const audioOnlyMaster = "https://media.example.org/movie/levels/audio-only-master.m3u8";
    const audioState = {results: new Map(), visited: new Set(), hiddenChildren: new Set(),
      remaining: 64, renditionRows: []};
    const audioFlattened = await context.expandHlsVariantTree(
      [{url: audioOnlyMaster, height: null, bandwidth: 96000, label: "Audio-only stream"}],
      {observed: false}, audioState, 0);
    assert.equal(audioFlattened.length, 0);
    assert.ok(audioState.hiddenChildren.has(audioOnlyMaster));
    assert.equal(audioState.renditionRows.length, 1);
    assert.equal(audioState.renditionRows[0].audioOnly, true);
    assert.ok(audioState.renditionRows[0].url.endsWith("/audio-only-leaf.m3u8"));
    assert.ok(requests.length <= 5, "playlist expansion remains bounded");
  });


  test(browserName + ": totals HLS playlist size from observed segment response headers", () => {
    const start = source.indexOf("function observedHlsPlaylistSize(");
    const end = source.indexOf("\n    // Use already-observed segment headers", start);
    assert.ok(start >= 0 && end > start, "HLS size aggregation helper is present");
    const code = source.slice(start, end) +
      "\nthis.observedHlsPlaylistSize = observedHlsPlaylistSize;";
    const playlistUrl = "https://hls.example.net/video/1080p.m3u8";
    const playlist = {url: playlistUrl, text: [
      "#EXTM3U", "#EXT-X-TARGETDURATION:6",
      "#EXTINF:6,", "seg-1.ts",
      "#EXTINF:6,", "seg-2.ts",
      "#EXTINF:6,", "seg-3.ts",
      "#EXT-X-ENDLIST", ""
    ].join("\n")};
    const observed = [
      {url:"https://hls.example.net/video/seg-1.ts",size:1000,sizeSource:"content-length"},
      {url:"https://hls.example.net/video/seg-2.ts",size:2000,sizeSource:"content-length"},
      {url:"https://hls.example.net/video/seg-3.ts",size:3000,sizeSource:"content-length"}
    ];
    const variantSpecific = [
      {url:"https://hls.example.net/video/seg-1.ts?rendition=1080",size:1000,sizeSource:"content-length"},
      {url:"https://hls.example.net/video/seg-2.ts?rendition=1080",size:2000,sizeSource:"content-length"},
      {url:"https://hls.example.net/video/seg-3.ts?rendition=1080",size:3000,sizeSource:"content-length"},
      {url:"https://hls.example.net/video/seg-1.ts?rendition=2160",size:9000,sizeSource:"content-length"},
      {url:"https://hls.example.net/video/seg-2.ts?rendition=2160",size:18000,sizeSource:"content-length"}
    ];
    const context = {URL, candidateDedupKey:value=>value};
    vm.runInNewContext(code, context);
    assert.deepEqual(
      JSON.parse(JSON.stringify(context.observedHlsPlaylistSize(playlist, observed))),
      {size:6000,segmentCount:3,estimated:false}
    );
    const mappedPlaylist = {
      url: playlistUrl,
      text: ["#EXTM3U",'#EXT-X-MAP:URI="init.mp4"',
        "#EXTINF:6,", "seg-1.ts", "#EXTINF:6,", "seg-2.ts",
        "#EXTINF:6,", "seg-3.ts", "#EXT-X-ENDLIST", ""].join("\n")
    };
    const mappedObserved = [...observed, {url:"https://hls.example.net/video/init.mp4",size:500,sizeSource:"content-length"}];
    assert.deepEqual(
      JSON.parse(JSON.stringify(context.observedHlsPlaylistSize(mappedPlaylist, mappedObserved))),
      {size:6500,segmentCount:3,estimated:false},
      "fMP4 initialization maps must be included in the exact playlist total"
    );
    assert.equal(
      context.observedHlsPlaylistSize(mappedPlaylist, observed),
      null,
      "a missing initialization-map measurement must not be labelled exact"
    );
    const partialMapObserved = [
      ...observed,
      {url:"https://hls.example.net/video/init.mp4",size:9000,sizeSource:"content-range"}
    ];
    assert.equal(
      context.observedHlsPlaylistSize(mappedPlaylist, partialMapObserved),
      null,
      "a 206 Content-Range total must not be mistaken for the initialization object's response size"
    );
    const rangedMap = {...mappedPlaylist, text: mappedPlaylist.text.replace('URI="init.mp4"', 'URI="init.mp4",BYTERANGE="500@0"')};
    assert.equal(
      context.observedHlsPlaylistSize(rangedMap, mappedObserved),
      null,
      "byte-ranged initialization objects cannot use the backing object's full length"
    );
    assert.equal(
      context.observedHlsPlaylistSize(playlist, observed.slice(0,2)),
      null,
      "two possibly atypical segments are not enough to extrapolate a full video"
    );
    const fourKPlaylist = {
      ...playlist,
      url:"https://hls.example.net/video/2160p.m3u8",
      text: [
        ...playlist.text.split("\n").slice(0, -2)
          .map(line => line.replace(/^(seg-[123]\.ts)$/, "$1?rendition=2160")),
        "#EXTINF:6,", "seg-4.ts?rendition=2160", "#EXT-X-ENDLIST", ""
      ].join("\n")
    };
    variantSpecific.push({url:"https://hls.example.net/video/seg-3.ts?rendition=2160",size:27000,sizeSource:"content-length"});
    assert.deepEqual(
      JSON.parse(JSON.stringify(context.observedHlsPlaylistSize(fourKPlaylist, variantSpecific))),
      {size:72000,segmentCount:4,estimated:true,observedSegmentCount:3,observedDuration:18,totalDuration:24},
      "rendition query parameters must remain part of segment identity"
    );
    const bitrateStart = source.indexOf("function estimateHlsVariantSize(");
    const bitrateEnd = source.indexOf("\nfunction observedHlsPlaylistSize(", bitrateStart);
    assert.ok(bitrateStart >= 0 && bitrateEnd > bitrateStart,
      "unobserved quality fallback estimator is present");
    const bitrateCode = source.slice(bitrateStart, bitrateEnd) +
      "\nthis.estimateHlsVariantSize = estimateHlsVariantSize;";
    const bitrateContext = {URL};
    vm.runInNewContext(bitrateCode, bitrateContext);
    assert.deepEqual(
      JSON.parse(JSON.stringify(bitrateContext.estimateHlsVariantSize({
        url:playlistUrl, text:["#EXTM3U","#EXTINF:60,","a.ts","#EXTINF:40,","b.ts"].join("\n")
      }, 1200000))),
      {size:12000000,duration:100,estimated:true}
    );
    assert.deepEqual(
      JSON.parse(JSON.stringify(bitrateContext.estimateHlsVariantSize({
        url:playlistUrl, text:["#EXTM3U","#EXTINF:197,","a.ts"].join("\n")
      }, 1000000))),
      {size:19700000,duration:197,estimated:true},
      "peak bitrate fallback uses a conservative average-rate estimate"
    );
    assert.deepEqual(
      JSON.parse(JSON.stringify(bitrateContext.estimateHlsVariantSize({
        url:playlistUrl, text:["#EXTM3U","#EXTINF:100,","a.ts"].join("\n")
      }, 2000000, 1200000))),
      {size:15000000,duration:100,estimated:true},
      "AVERAGE-BANDWIDTH must not receive the peak-bandwidth discount"
    );
  });

  test(browserName + ": bounds HLS inspection and reuses the public-host probe guard", () => {
    const start = source.indexOf("function isSafeProbeUrl(");
    const end = source.indexOf("\nfunction formatBytes(", start);
    const code = source.slice(start, end) + "\nthis.isSafeProbeUrl = isSafeProbeUrl;";
    const context = {URL};
    vm.runInNewContext(code, context);
    assert.equal(context.isSafeProbeUrl("https://cdn.example.net/master.m3u8"), true);
    assert.equal(context.isSafeProbeUrl("http://127.0.0.1/master.m3u8"), false);
    assert.equal(context.isSafeProbeUrl("http://localhost/master.m3u8"), false);
    assert.equal(context.isSafeProbeUrl("http://[::1]/master.m3u8"), false);
    assert.match(source, /credentials: "omit"/);
    assert.doesNotMatch(source, /probeResourceSize|sizeProbePromise/);
    assert.match(source, /setTimeout\(\(\) => controller\.abort\(\), 6000\)/);
    assert.match(source, /total > 1024 \* 1024/);
    assert.match(source, /async function expandHlsVariantTree\(/);
    assert.match(source, /state\.remaining <= 0 \|\| depth >= 4/);
    assert.match(source, /hideHlsChildUrl\(variant\.url, state\.hiddenChildren\)/);
    assert.match(source, /for \(const childUrl of state\.hiddenChildren\) hiddenHlsChildren\.add\(childUrl\)/);
    assert.match(source, /audio_url: activeAudioUrl/);
    assert.match(source, /audio_url: item\.audioUrl/);
    assert.match(source, /removeObservedCandidate\(tabId, observedUrl\)/);
    assert.match(source, /removeObservedCandidate\(handoffTabId, item\.observedUrl \|\| item\.url\)/);
  });

  test(browserName + ": resolves audio groups regardless of tag order and safely fetches HLS playlists", async () => {
    const start = source.indexOf("async function expandHlsManifest(");
    const end = source.indexOf("\nasync function expandDashManifest(", start);
    const parserStart = source.indexOf("function parseHlsAttributes(");
    const parserEnd = source.indexOf("\nasync function expandHlsManifest(", parserStart);
    const code = source.slice(parserStart, parserEnd) + "\n" +
      source.slice(start, end) + "\nthis.expandHlsManifest = expandHlsManifest;";
    const masterUrl = "https://media.example.org/movie/master.m3u8";
    const playlist = [
      "#EXTM3U",
      '#EXT-X-STREAM-INF:BANDWIDTH=2400000,RESOLUTION=1280x720,AUDIO="aud",SUBTITLES="subs"',
      "hls-720p.m3u8",
      '#EXT-X-STREAM-INF:BANDWIDTH=900000,RESOLUTION=640x360,AUDIO="aud",SUBTITLES="subs"',
      "hls-360p.m3u8",
      '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="English",LANGUAGE="en",DEFAULT=YES,URI="../audio/en.m3u8"',
      '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="Português",LANGUAGE="pt",URI="../audio/pt.m3u8"',
      '#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="English CC",LANGUAGE="en",URI="../subs/en.vtt"',
      '#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="Portuguese CC",LANGUAGE="pt",URI="../subs/pt.srt"',
      '#EXT-X-STREAM-INF:BANDWIDTH=128000,CODECS="mp4a.40.2"',
      "audio-only.m3u8",
      ""
    ].join("\n");
    const context = {URL, pageMeta: {videoUrl: "", duration: 0, thumbnail: ""},
      candidateDedupKey: value => value};
    vm.runInNewContext(code, context);
    const rows = await context.expandHlsManifest(masterUrl, {observed: false}, {url: masterUrl, text: playlist});
    const group = rows.find(item => item.variants);
    assert.ok(group);
    assert.equal(group.variants[0].audioUrl, "https://media.example.org/audio/en.m3u8");
    assert.equal(group.variants[1].audioUrl, "https://media.example.org/audio/en.m3u8");
    assert.deepEqual(Array.from(group.variants[0].audioChoices, item => item.language), ["en", "pt"]);
    assert.deepEqual(Array.from(group.variants[1].audioChoices, item => item.language), ["en", "pt"]);
    const subtitleRows = rows.filter(item => item.kind === "Subtitle file");
    assert.deepEqual(Array.from(subtitleRows, item => item.format).sort(), ["srt", "vtt"]);
    const audioOnlyVariant = rows.find(item => item.audioOnly === true);
    assert.ok(audioOnlyVariant, "audio-codec-only variants must be exposed as separate audio downloads");
    assert.equal(audioOnlyVariant.kind, "Audio file");
    assert.equal(audioOnlyVariant.format, "m4a");
    assert.equal(audioOnlyVariant.mediaKind, "hls");
    assert.equal(audioOnlyVariant.url, "https://media.example.org/movie/audio-only.m3u8");

    const safeStart = source.indexOf("function isSafeProbeUrl(");
    const safeEnd = source.indexOf("\nfunction formatBytes(", safeStart);
    const referrerStart = source.indexOf("function safeHlsReferrer(");
    const referrerEnd = source.indexOf("\nasync function fetchHlsManifestText(", referrerStart);
    const fetchStart = source.indexOf("async function fetchHlsManifestText(");
    const fetchEnd = source.indexOf("\nfunction parseHlsAttributes(", fetchStart);
    const fetchCode = source.slice(safeStart, safeEnd) + "\n" +
      source.slice(referrerStart, referrerEnd) + "\n" +
      source.slice(fetchStart, fetchEnd) + "\nthis.fetchHlsManifestText = fetchHlsManifestText;";
    const calls = [];
    const response = {ok: true, url: "https://cdn.example.net/master.m3u8",
      headers: {get: () => null}, body: null, text: async () => "#EXTM3U"};
    const fetchContext = {URL, AbortController, setTimeout, clearTimeout, TextEncoder, TextDecoder,
      Uint8Array, pageMeta: {pageUrl: "https://watch.example.org/watch/episode-12?session=secret#section"},
      fetch: async (url, options) => { calls.push({url, options}); return response; }};
    vm.runInNewContext(fetchCode, fetchContext);
    await fetchContext.fetchHlsManifestText("https://cdn.example.net/master.m3u8");
    assert.equal(calls[0].options.credentials, "omit");
    assert.equal(calls[0].options.redirect, "error");
    assert.equal(calls[0].options.referrer, "https://watch.example.org/watch/episode-12");
    assert.equal(calls[0].options.referrerPolicy, "unsafe-url");
    await fetchContext.fetchHlsManifestText(
      "https://cdn.example.net/master.m3u8",
      "https://player.example.org/embed/episode-12?token=private#video"
    );
    assert.equal(calls[1].options.referrer, "https://player.example.org/embed/episode-12",
      "embedded-player media must use the iframe page, not the top-level watch page");
    fetchContext.pageMeta.pageUrl = "https://cdn.example.net/master.m3u8?sig=private#fragment";
    await fetchContext.fetchHlsManifestText("https://cdn.example.net/master.m3u8?sig=another");
    assert.equal(calls[2].options.referrer, "no-referrer", "a playlist must not refer to itself with its signed URL");
    assert.equal(calls[2].options.referrerPolicy, "no-referrer");
    await assert.rejects(fetchContext.fetchHlsManifestText("http://127.0.0.1/master.m3u8"));
    assert.equal(calls.length, 3, "unsafe hosts are rejected before any request");
  });

}
