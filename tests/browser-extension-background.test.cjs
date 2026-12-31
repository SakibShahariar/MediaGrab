const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const ROOT = path.resolve(__dirname, "..");
const STORAGE_KEY = "mediagrabDetectedCandidates";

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
    webRequest: {onHeadersReceived: {
      addListener(listener, filter, extraInfoSpec) {
        webRequestRegistration = {listener, filter, extraInfoSpec};
        webRequestEvent.addListener(listener);
      }
    }},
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
    tabsUpdated, tabsRemoved, permissionRemoved, installed, startup, runtimeMessage, menuClicked
  };
}

async function settle() {
  await new Promise((resolve) => setTimeout(resolve, 0));
  await Promise.resolve();
}

for (const browserName of ["firefox", "chromium"]) {
  test(browserName + ": metadata probes omit credentials and reject local targets", async () => {
    const requests = [];
    const fetchImpl = async (url, options) => {
      requests.push({url, options});
      return {
        ok: true,
        status: 200,
        url,
        headers: {get(name) { return name.toLowerCase() === "content-length" ? "1234" : null; }},
        body: {cancel() {}}
      };
    };
    const h = loadBackground(browserName, fetchImpl);
    const observe = h.webRequestRegistration.listener;
    const videoResponse = {
      url: "https://cdn.example.test/video.mp4",
      tabId: 4,
      type: "media",
      statusCode: 200,
      responseHeaders: [{name: "Content-Type", value: "video/mp4"}]
    };
    observe(videoResponse);
    observe(videoResponse);
    await settle();
    await settle();
    assert.equal(requests.length, 1, "duplicate response events share one in-flight size probe");
    observe(videoResponse);
    await settle();
    await settle();
    assert.equal(requests.length, 1, "a successful size probe is not repeated for a known-size candidate");
    const writesAfterInitialDetection = h.storageWrites;
    observe(videoResponse);
    await settle();
    await settle();
    assert.equal(h.storageWrites, writesAfterInitialDetection,
      "repeated responses for a fully recorded resource must not rewrite session storage");
    assert.equal(requests[0].options.method, "HEAD");
    assert.equal(requests[0].options.credentials, "omit");
    assert.equal(requests[0].options.redirect, "error");

    observe({
      url: "http://127.0.0.1/private.mp4",
      tabId: 4,
      type: "media",
      statusCode: 200,
      responseHeaders: [{name: "Content-Type", value: "video/mp4"}]
    });
    observe({
      url: "http://printer.local/firmware.mp4",
      tabId: 4,
      type: "media",
      statusCode: 200,
      responseHeaders: [{name: "Content-Type", value: "video/mp4"}]
    });
    await settle();
    await settle();
    assert.equal(requests.length, 1, "local hosts and IP literals are never probed");
  });

  test(browserName + ": late size probes cannot restore candidates after tab removal", async () => {
    let resolveFetch;
    const fetchImpl = () => new Promise((resolve) => { resolveFetch = resolve; });
    const h = loadBackground(browserName, fetchImpl);
    h.webRequestRegistration.listener({
      url: "https://cdn.example.test/late.mp4",
      tabId: 17,
      type: "media",
      statusCode: 200,
      responseHeaders: [{name: "Content-Type", value: "video/mp4"}]
    });
    await settle();
    await settle();
    assert.equal(typeof resolveFetch, "function", "the metadata probe has started");
    assert.equal(h.session[STORAGE_KEY].length, 1);

    h.tabsRemoved.fire(17);
    await settle();
    assert.equal(h.session[STORAGE_KEY].length, 0);

    resolveFetch({
      ok: true,
      status: 200,
      url: "https://cdn.example.test/late.mp4",
      headers: {get(name) { return name.toLowerCase() === "content-length" ? "1234" : null; }},
      body: {cancel() {}}
    });
    await settle();
    await settle();
    await settle();
    assert.equal(h.session[STORAGE_KEY].length, 0, "a late probe must not recreate a removed tab candidate");
  });

  test(browserName + ": observes and deduplicates media responses per tab", async () => {
    const h = loadBackground(browserName);
    assert.ok(h.webRequestRegistration);
    assert.deepEqual(Array.from(h.webRequestRegistration.filter.types), ["media", "xmlhttprequest", "other"]);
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
    observe({...hls, url: "https://cdn.example.test/image.png", responseHeaders: [{name: "Content-Type", value: "image/png"}]});
    observe({...hls, url: "https://cdn.example.test/private-window.mp4", incognito: true});
    await settle();

    const candidates = h.session[STORAGE_KEY];
    assert.equal(candidates.length, 4, "private-window responses are observed when the browser runs the extension there");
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

  test(browserName + ": retains opaque browser media responses as size-probeable video candidates", async () => {
    const requests = [];
    const h = loadBackground(browserName, async (url, options) => {
      requests.push({url, options});
      return {ok: true, status: 200, url,
        headers: {get(name) { return name.toLowerCase() === "content-length" ? "7340032" : null; }},
        body: {cancel() {}}};
    });
    h.webRequestRegistration.listener({
      url: "https://mp4-cdn.example.test/opaque-stream?id=123",
      tabId: 28, type: "media", statusCode: 200, responseHeaders: []
    });
    await new Promise((resolve) => setTimeout(resolve, 10));
    const item = h.session[STORAGE_KEY].find((candidate) => candidate.tabId === 28);
    assert.ok(item, "opaque media URL must not be discarded");
    assert.equal(item.kind, "Video resource");
    assert.equal(item.size, 7340032, "opaque media response must run the background size probe");
    assert.equal(requests[0].options.method, "HEAD");
  });

  test(browserName + ": accepts full Content-Length when the CDN ignores Range", async () => {
    const requests = [];
    const h = loadBackground(browserName, async (url, options) => {
      requests.push({method: options.method, credentials: options.credentials});
      if (options.method === "HEAD") {
        return {ok: true, status: 200, url, headers: {get: () => null}, body: {cancel() {}}};
      }
      return {ok: true, status: 200, url,
        headers: {get(name) { return name.toLowerCase() === "content-length" ? "87654321" : null; }},
        body: {cancel() {}}};
    });
    h.webRequestRegistration.listener({
      url: "https://cdn.example.test/opaque-range-video",
      tabId: 29, type: "media", statusCode: 200, responseHeaders: []
    });
    await new Promise((resolve) => setTimeout(resolve, 15));
    const item = h.session[STORAGE_KEY].find((candidate) => candidate.tabId === 29);
    assert.equal(item.size, 87654321);
    assert.deepEqual(requests.map((request) => request.method), ["HEAD", "HEAD", "GET"],
      "the background probe retries session metadata before falling back to Range");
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

  test(browserName + ": probes missing direct-media size in browser context", async () => {
    const h = loadBackground(browserName, async (_url, options) => ({
      ok: options.method === "HEAD",
      status: 200,
      url: _url,
      headers: {get(name) { return name.toLowerCase() === "content-length" ? "4096" : null; }},
      body: {cancel() {}}
    }));
    h.webRequestRegistration.listener({
      url: "https://cdn.example.test/episode.mp4",
      tabId: 12,
      type: "media",
      statusCode: 200,
      responseHeaders: [{name: "Content-Type", value: "video/mp4"}]
    });
    await new Promise((resolve) => setTimeout(resolve, 10));
    const item = h.session[STORAGE_KEY].find((candidate) => candidate.tabId === 12);
    assert.equal(item.size, 4096);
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
