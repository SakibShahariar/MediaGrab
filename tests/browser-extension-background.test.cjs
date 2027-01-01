const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const ROOT = path.resolve(__dirname, "..");
const STORAGE_KEY = "mediagrabDetectedCandidates";
const SEGMENT_STORAGE_KEY = "mediagrabObservedSegments";

function makeEvent() {
  const listeners = [];
  return {
    listeners,
    addListener(listener) { listeners.push(listener); },
    fire(...args) { return listeners.map((listener) => listener(...args)); }
  };
}

function loadBackground(browserName, fetchImpl = undefined) {
  const session = {};
  let storageWrites = 0;
  const menus = [];
  const sentMessages = [];
  const errors = [];
  const webRequestEvent = makeEvent();
  const webRequestLifecycle = {
    beforeRequest: makeEvent(), beforeRedirect: makeEvent(),
    completed: makeEvent(), errorOccurred: makeEvent()
  };
  const tabsUpdated = makeEvent();
  const tabsRemoved = makeEvent();
  const permissionRemoved = makeEvent();
  const installed = makeEvent();
  const startup = makeEvent();
  const runtimeMessage = makeEvent();
  const menuClicked = makeEvent();
  let webRequestRegistration = null;

  const api = {
    storage: {session: {
      async get(key) { return {[key]: session[key]}; },
      async set(values) { storageWrites++; Object.assign(session, values); },
      async remove(key) { delete session[key]; }
    }},
    webRequest: {
      onBeforeRequest: {addListener(listener, filter) {
        webRequestLifecycle.beforeRequest.addListener(listener);
      }},
      onBeforeRedirect: {addListener(listener, filter) {
        webRequestLifecycle.beforeRedirect.addListener(listener);
      }},
      onCompleted: {addListener(listener, filter) {
        webRequestLifecycle.completed.addListener(listener);
      }},
      onErrorOccurred: {addListener(listener, filter) {
        webRequestLifecycle.errorOccurred.addListener(listener);
      }},
      onHeadersReceived: {
        addListener(listener, filter, extraInfoSpec) {
          webRequestRegistration = {listener, filter, extraInfoSpec};
          webRequestEvent.addListener(listener);
        }
      }
    },
    tabs: {onUpdated: tabsUpdated, onRemoved: tabsRemoved},
    permissions: {onRemoved: permissionRemoved},
    runtime: {
      onInstalled: installed,
      onStartup: startup,
      onMessage: runtimeMessage,
      lastError: null,
      sendNativeMessage(host, message, callback) {
        sentMessages.push({host, message});
        const response = {version: 1, ok: true};
        if (typeof callback === "function") { callback(response); return undefined; }
        return Promise.resolve(response);
      }
    },
    contextMenus: {
      onClicked: menuClicked,
      create(properties) { menus.push(properties); return menus.length; },
      removeAll(callback) {
        menus.length = 0;
        if (typeof callback === "function") { callback(); return undefined; }
        return Promise.resolve();
      }
    }
  };

  const context = {
    URL, Date, Promise, Number, Array, Object, String, RegExp, Math, TextDecoder,
    setTimeout, clearTimeout, AbortController,
    ...(fetchImpl ? {fetch: fetchImpl} : {}),
    console: {error: (...args) => errors.push(args)}
  };
  if (browserName === "firefox") context.browser = api;
  else context.chrome = api;

  const file = path.join(ROOT, "browser-extension", browserName, "background.js");
  vm.runInNewContext(fs.readFileSync(file, "utf8"), context, {filename: file});
  return {
    session, get storageWrites() { return storageWrites; }, menus, sentMessages, errors, webRequestRegistration,
    webRequestLifecycle, tabsUpdated, tabsRemoved, permissionRemoved, installed, startup, runtimeMessage, menuClicked
  };
}

async function settle() {
  await new Promise((resolve) => setTimeout(resolve, 0));
  await Promise.resolve();
}

for (const browserName of ["firefox", "chromium"]) {
  test(browserName + ": correlates response metadata with bounded request lifecycle context", async () => {
    const h = loadBackground(browserName);
    h.webRequestLifecycle.beforeRequest.fire({
      requestId: "lifecycle-1", url: "https://cdn.example.test/episode.mp4",
      tabId: 61, frameId: 4, parentFrameId: 0,
      initiator: "https://player.example.test", type: "media", timeStamp: 1000
    });
    h.webRequestRegistration.listener({
      requestId: "lifecycle-1", url: "https://cdn.example.test/episode.mp4",
      tabId: 61, frameId: 4, type: "media", statusCode: 200, timeStamp: 1375,
      responseHeaders: [
        {name: "Content-Type", value: "video/mp4"},
        {name: "Content-Length", value: "4096"}
      ]
    });
    await settle();
    const candidate = (h.session[STORAGE_KEY] || []).find(item => item.requestId === "lifecycle-1");
    assert.ok(candidate, "the response is retained as a media candidate");
    assert.equal(candidate.requestDurationMs, 375, "request start and response timing are correlated");
    assert.equal(candidate.mimeType, "video/mp4", "response MIME enriches the provisional request-start candidate");
    assert.equal(candidate.provisional, false, "response headers promote the early candidate to a confirmed response");
    assert.equal(candidate.parentFrameId, 0, "the initiating frame relationship is retained");
    assert.equal(candidate.frameId, 4);
    assert.equal(candidate.initiator, "https://player.example.test");
    assert.ok(!("requestHeaders" in candidate), "request headers and credentials are never copied");
    h.webRequestLifecycle.completed.fire({requestId: "lifecycle-1"});

    h.webRequestLifecycle.beforeRequest.fire({
      requestId: "subtitle-mime", url: "https://cdn.example.test/captions/episode.srt",
      tabId: 61, frameId: 4, parentFrameId: 0, type: "xmlhttprequest", timeStamp: 1500
    });
    h.webRequestRegistration.listener({
      requestId: "subtitle-mime", url: "https://cdn.example.test/captions/episode.srt",
      tabId: 61, frameId: 4, type: "xmlhttprequest", statusCode: 200, timeStamp: 1550,
      responseHeaders: [{name: "Content-Type", value: "text/vtt; charset=utf-8"}]
    });
    await settle();
    const subtitle = (h.session[STORAGE_KEY] || []).find(item => item.requestId === "subtitle-mime");
    assert.equal(subtitle.kind, "Subtitle resource");
    assert.equal(subtitle.mimeType, "text/vtt",
      "the real response MIME is retained even when the URL extension suggests another subtitle format");

    h.webRequestLifecycle.beforeRequest.fire({
      requestId: "lifecycle-failed", url: "https://cdn.example.test/failed.mp4",
      tabId: 62, frameId: 2, parentFrameId: 0, type: "media", timeStamp: 2000
    });
    await settle();
    assert.ok((h.session[STORAGE_KEY] || []).some(item =>
      item.requestId === "lifecycle-failed" && item.provisional === true),
    "recognizable media URLs are visible as provisional candidates at request start");
    h.webRequestLifecycle.errorOccurred.fire({requestId: "lifecycle-failed"});
    await settle();
    assert.ok(!(h.session[STORAGE_KEY] || []).some(item => item.requestId === "lifecycle-failed"),
      "failed requests remove only their unconfirmed provisional candidate");
  });

  test(browserName + ": uses only response-header size metadata and never makes follow-up requests", async () => {
    let requests = 0;
    const h = loadBackground(browserName, async () => { requests++; throw new Error("unexpected fetch"); });
    const observe = h.webRequestRegistration.listener;
    observe({
      url: "https://cdn.example.test/known.mp4", tabId: 28, type: "media", statusCode: 200,
      responseHeaders: [
        {name: "Content-Type", value: "video/mp4"},
        {name: "Content-Length", value: "7340032"}
      ]
    });
    observe({
      url: "https://cdn.example.test/opaque-stream", tabId: 29, type: "media", statusCode: 200,
      responseHeaders: [{name: "Content-Type", value: "video/mp4"}]
    });
    await settle();
    const candidates = h.session[STORAGE_KEY] || [];
    const known = candidates.find((candidate) => candidate.tabId === 28);
    const opaque = candidates.find((candidate) => candidate.tabId === 29);
    assert.ok(known, "media response is retained");
    assert.equal(known.size, 7340032, "size is taken directly from response headers");
    assert.ok(opaque, "opaque media response is retained without a size");
    assert.equal(opaque.size, null, "missing response size remains unknown");
    assert.equal(requests, 0, "the extension never performs a follow-up size request");
  });

  test(browserName + ": observes and deduplicates media responses per tab", async () => {
    const h = loadBackground(browserName);
    assert.ok(h.webRequestRegistration);
    assert.deepEqual(Array.from(h.webRequestRegistration.filter.types), ["media", "xmlhttprequest", "other", "sub_frame", "object"]);
    assert.deepEqual(Array.from(h.webRequestRegistration.extraInfoSpec), ["responseHeaders"]);

    const observe = h.webRequestRegistration.listener;
    const hls = {
      url: "https://cdn.example.test/master.m3u8?sig=secret",
      tabId: 7,
      type: "xmlhttprequest",
      statusCode: 200,
      responseHeaders: [
        {name: "Content-Type", value: "application/vnd.apple.mpegurl; charset=utf-8"},
        {name: "Content-Disposition", value: "attachment; filename*=UTF-8'en'episode%20one.m3u8"},
        {name: "Content-Length", value: "4096"},
        {name: "Content-Language", value: "bn-BD"}
      ],
      requestHeaders: [{name: "Authorization", value: "must-not-be-copied"}]
    };
    observe(hls);
    observe(hls);
    observe({
      url: "https://cdn.example.test/manifest",
      tabId: 7,
      type: "xmlhttprequest",
      statusCode: 200,
      responseHeaders: [{name: "Content-Type", value: "application/dash+xml"}]
    });
    observe({...hls, tabId: 8});
    observe({...hls, url: "https://cdn.example.test/redirect.m3u8", statusCode: 302});
    observe({...hls, url: "https://user:pass@cdn.example.test/private.mp4"});
    observe({...hls, url: "https://cdn.example.test/image.png", responseHeaders: [
      {name: "Content-Type", value: "image/png"}, {name: "Content-Length", value: "204800"}
    ]});
    observe({...hls, url: "https://cdn.example.test/manual.pdf", responseHeaders: [
      {name: "Content-Type", value: "application/pdf"}, {name: "Content-Length", value: "512000"}
    ]});
    observe({...hls, url: "https://cdn.example.test/assets.tar.gz", responseHeaders: [
      {name: "Content-Type", value: "application/gzip"}, {name: "Content-Length", value: "1048576"}
    ]});
    observe({...hls, url: "https://cdn.example.test/site.woff2", responseHeaders: [
      {name: "Content-Type", value: "font/woff2"}, {name: "Content-Length", value: "32768"}
    ]});
    observe({...hls, url: "https://cdn.example.test/export.bin", responseHeaders: [
      {name: "Content-Type", value: "application/octet-stream"},
      {name: "Content-Disposition", value: 'attachment; filename="export.bin"'},
      {name: "Content-Length", value: "4096"}
    ]});
    observe({...hls, url: "https://cdn.example.test/api/data.json", responseHeaders: [
      {name: "Content-Type", value: "application/json"}, {name: "Content-Length", value: "8192"}
    ]});
    observe({...hls, url: "https://cdn.example.test/private-window.mp4", incognito: true});
    await settle();

    const candidates = h.session[STORAGE_KEY];
    assert.equal(candidates.length, 9, "known downloadable file types are observed, while unrelated JSON is ignored");
    for (const [suffix, kind, size] of [
      ["/image.png", "Image file", 204800],
      ["/manual.pdf", "Document file", 512000],
      ["/assets.tar.gz", "Archive file", 1048576],
      ["/site.woff2", "Font file", 32768],
      ["/export.bin", "Downloadable file", 4096]
    ]) {
      const item = candidates.find(candidate => candidate.url.endsWith(suffix));
      assert.ok(item, suffix + " response is retained");
      assert.equal(item.kind, kind);
      assert.equal(item.size, size, suffix + " size comes from Content-Length");
    }
    assert.ok(!candidates.some(item => item.url.endsWith("/api/data.json")),
      "ordinary JSON API responses are not treated as downloads");
    assert.equal(candidates.filter((item) => item.tabId === 7 && item.url === hls.url).length, 1);
    const captured = candidates.find((item) => item.tabId === 7 && item.url === hls.url);
    assert.equal(captured.filename, "episode one.m3u8");
    assert.equal(captured.size, null, "manifest bytes are not the final media file size");
    assert.equal(captured.language, "bn-bd");
    assert.equal(captured.requestId, null);
    assert.equal(captured.frameId, null);
    observe({
      url: "https://cdn.example.test/media/final.mp4",
      tabId: 7,
      type: "media",
      requestId: "request-42",
      frameId: 3,
      initiator: "https://player.example.test",
      statusCode: 200,
      responseHeaders: [
        {name: "Content-Type", value: "video/mp4"},
        {name: "Content-Disposition", value: 'attachment; filename="actual-video.mp4"'},
        {name: "Content-Length", value: "8388608"}
      ]
    });
    await settle();
    const direct = h.session[STORAGE_KEY].find((item) => item.url.endsWith("/final.mp4"));
    assert.equal(direct.filename, "actual-video.mp4");
    assert.equal(direct.size, 8388608);
    assert.equal(direct.requestId, "request-42");
    assert.equal(direct.frameId, 3);
    assert.equal(direct.initiator, "https://player.example.test");
    assert.ok(candidates.some((item) => item.kind === "DASH manifest"));
    assert.ok(candidates.some((item) => item.tabId === 8 && item.url === hls.url));
    assert.ok(candidates.some((item) => item.url === "https://cdn.example.test/private-window.mp4"));
    assert.ok(candidates.every((item) => !("requestHeaders" in item)));

    h.tabsUpdated.fire(7, {status: "loading"}, {});
    await settle();
    assert.equal(h.session[STORAGE_KEY].length, 1);
    assert.equal(h.session[STORAGE_KEY][0].tabId, 8);
    h.tabsRemoved.fire(8);
    await settle();
    assert.equal(h.session[STORAGE_KEY].length, 0);

    observe(hls);
    await settle();
    h.permissionRemoved.fire({origins: ["*://*/*"]});
    await settle();
    assert.equal(h.session[STORAGE_KEY].length, 0);
  });

  test(browserName + ": accepts live media discoveries from dynamically changed player frames", async () => {
    const h = loadBackground(browserName);
    let response = null;
    const handled = h.runtimeMessage.fire({
      type: "mediagrab:page-media",
      pageUrl: "https://watch.example.test/title/42",
      candidates: [
        {url: "https://cdn-a.example.test/master.m3u8?quality=1080", kind: "hls"},
        {url: "https://cdn-b.example.test/audio/en.m4a", kind: "audio", language: "en", label: "English"},
        {url: "https://cdn-b.example.test/captions/en.vtt", kind: "subtitle", language: "en", label: "English captions"},
        {url: "https://cdn-b.example.test/captions/pt.srt", kind: "subtitle", language: "pt"},
        {url: "https://cdn-b.example.test/captions/pt/index.m3u8", kind: "subtitle", language: "pt"},
        {url: "javascript:alert(1)", kind: "video"},
        {url: "https://user:pass@cdn.example.test/private.mp4", kind: "video"}
      ]
    }, {tab: {id: 73}, frameId: 4, url: "https://embed.example.test/player/42"}, value => { response = value; });
    assert.ok(handled.includes(true), "the background keeps the async response channel open");
    await settle();
    assert.equal(JSON.stringify(response), JSON.stringify({ok: true, accepted: 5}));
    h.webRequestRegistration.listener({
      url: "https://cdn-b.example.test/captions/pt/index.m3u8",
      tabId: 73, type: "xmlhttprequest", statusCode: 200,
      responseHeaders: [{name: "Content-Type", value: "application/vnd.apple.mpegurl"}]
    });
    await settle();
    const candidates = h.session[STORAGE_KEY] || [];
    assert.equal(candidates.length, 5);
    const manifest = candidates.find(item => item.url.includes("master.m3u8"));
    const audio = candidates.find(item => item.url.endsWith("/en.m4a"));
    const subtitle = candidates.find(item => item.url.endsWith("/en.vtt"));
    const subtitleSrt = candidates.find(item => item.url.endsWith("/pt.srt"));
    const subtitlePlaylist = candidates.find(item => item.url.endsWith("/pt/index.m3u8"));
    assert.equal(manifest.kind, "HLS playlist");
    assert.equal(audio.kind, "Audio resource");
    assert.equal(audio.language, "en");
    assert.equal(audio.label, "English");
    assert.equal(subtitle.kind, "Subtitle resource");
    assert.equal(subtitle.mimeType, "text/vtt");
    assert.equal(subtitle.language, "en");
    assert.equal(subtitle.label, "English captions");
    assert.equal(subtitleSrt.kind, "Subtitle resource");
    assert.equal(subtitleSrt.mimeType, "application/x-subrip");
    assert.equal(subtitlePlaylist.kind, "Subtitle resource",
      "an HLS subtitle rendition must not be misclassified as a video master playlist");
    assert.equal(subtitlePlaylist.mimeType, "application/vnd.apple.mpegurl");
    assert.equal(subtitlePlaylist.kind, "Subtitle resource",
      "a later network response must not erase the page's explicit subtitle-track role");
    assert.ok(candidates.every(item => item.tabId === 73 && item.frameId === 4));
    assert.ok(candidates.every(item => item.sourcePage === "https://embed.example.test/player/42"));
    assert.ok(candidates.every(item => !("requestHeaders" in item)));
  });

  test(browserName + ": stores HLS segment Content-Length separately for size estimation", async () => {
    const h = loadBackground(browserName);
    const observe = h.webRequestRegistration.listener;
    for (const [name, size] of [["seg-1.ts", 1100], ["seg-2.ts", 2200], ["seg-3.ts", 3300]]) {
      observe({
        url: "https://cdn.example.test/hls/" + name + "?rendition=1080&sig=private",
        tabId: 44, type: "xmlhttprequest", statusCode: 200,
        responseHeaders: [
          {name: "Content-Type", value: "video/mp2t"},
          {name: "Content-Length", value: String(size)}
        ]
      });
    }
    observe({
      url: "https://cdn.example.test/hls/partial.ts?rendition=1080",
      tabId: 44, type: "xmlhttprequest", statusCode: 206,
      responseHeaders: [
        {name: "Content-Type", value: "video/mp2t"},
        {name: "Content-Length", value: "700"},
        {name: "Content-Range", value: "bytes 0-699/9000"}
      ]
    });
    await settle();
    const segments = h.session[SEGMENT_STORAGE_KEY] || [];
    assert.equal(segments.length, 3, "only complete 200 responses are stored as segment samples");
    assert.deepEqual(Array.from(segments, item => item.size).sort((a,b)=>a-b), [1100,2200,3300]);
    assert.ok(segments.every(item => item.tabId === 44));
    assert.ok(segments.every(item => item.url.includes("sig=private")),
      "exact signed segment URLs are retained for playlist matching in session-only storage");
    assert.ok(!(h.session[STORAGE_KEY] || []).some(item => item.kind === "Media segment"),
      "segments never become visible download candidates");

    h.tabsUpdated.fire(44, {status: "loading"}, {});
    await settle();
    assert.equal((h.session[SEGMENT_STORAGE_KEY] || []).length, 0,
      "navigation clears the previous page's segment samples");

    observe({
      url: "https://cdn.example.test/hls/seg-after.ts",
      tabId: 44, type: "xmlhttprequest", statusCode: 200,
      responseHeaders: [{name: "Content-Length", value: "1234"}]
    });
    await settle();
    h.permissionRemoved.fire({origins: ["*://*/*"]});
    await settle();
    assert.equal((h.session[SEGMENT_STORAGE_KEY] || []).length, 0,
      "removing optional host permissions clears segment samples");
  });

  test(browserName + ": classifies extensionless HLS segments by transport MIME", async () => {
    const h = loadBackground(browserName);
    const url = "https://cdn.example.test/chunk?id=opaque-rendition";
    h.webRequestLifecycle.beforeRequest.fire({
      requestId: "opaque-segment", url, tabId: 81, frameId: 5,
      parentFrameId: 0, type: "xmlhttprequest", timeStamp: 3000
    });
    h.webRequestRegistration.listener({
      requestId: "opaque-segment", url, tabId: 81, frameId: 5,
      type: "xmlhttprequest", statusCode: 200, timeStamp: 3010,
      responseHeaders: [
        {name: "Content-Type", value: "video/mp2t"},
        {name: "Content-Length", value: "7777"}
      ]
    });
    await settle();
    const samples = h.session[SEGMENT_STORAGE_KEY] || [];
    assert.equal(samples.length, 1, "extensionless MPEG-TS chunks are retained as segment samples");
    assert.equal(samples[0].url, url);
    assert.equal(samples[0].size, 7777);
    assert.ok(!(h.session[STORAGE_KEY] || []).some(item => item.url === url),
      "transport segments never appear as standalone video candidates");
  });

  test(browserName + ": labels preview resources separately from main video", async () => {
    const h = loadBackground(browserName);
    h.webRequestRegistration.listener({
      url: "https://cdn.example.test/assets/preview.mp4",
      tabId: 15,
      type: "media",
      statusCode: 200,
      responseHeaders: [{name: "Content-Type", value: "video/mp4"}]
    });
    await settle();
    const item = h.session[STORAGE_KEY].find((candidate) => candidate.tabId === 15);
    assert.equal(item.kind, "Preview clip");
  });

  test(browserName + ": preserves explicit context-menu native handoff", async () => {
    const h = loadBackground(browserName);
    h.installed.fire();
    await settle();
    assert.equal(h.menus.length, 2);
    assert.ok(h.menus.some((item) => item.id === "mediagrab-send-link"));
    assert.ok(h.menus.some((item) => item.id === "mediagrab-send-page"));
    h.menuClicked.fire({
      menuItemId: "mediagrab-send-link",
      linkUrl: "https://media.example.test/file.mp4?sig=private",
      pageUrl: "https://page.example.test/"
    });
    await settle();
    h.menuClicked.fire({
      menuItemId: "mediagrab-send-link",
      linkUrl: "https://media.example.test/private.mp4",
      pageUrl: "https://page.example.test/"
    }, {incognito: true});
    await settle();
    assert.equal(h.sentMessages.length, 2, "private-window context-menu handoff is allowed when the browser runs the extension there");
    assert.equal(h.sentMessages[0].host, "io.github.sakibshahariar.mediagrab");
    assert.equal(h.sentMessages[0].message.type, "add-url");
    assert.equal(h.sentMessages[0].message.url, "https://media.example.test/file.mp4?sig=private");
    assert.equal(h.sentMessages[1].message.url, "https://media.example.test/private.mp4");
  });
  test(browserName + ": observes manifests without handing them to desktop", async () => {
    const h = loadBackground(browserName);
    const observe = h.webRequestRegistration.listener;
    observe({
      url: "https://cdn.example.test/master.m3u8?token=private",
      tabId: 31,
      type: "xmlhttprequest",
      statusCode: 200,
      responseHeaders: [{name: "Content-Type", value: "application/vnd.apple.mpegurl"}]
    });
    await settle();
    assert.equal(h.sentMessages.length, 0);
    assert.ok(h.session[STORAGE_KEY].some((item) => item.kind === "HLS playlist"));
  });

}
