/* Automatic, non-blocking media response observation for the active browser session. */
const api = chrome;
const HOST_NAME = "io.github.sakibshahariar.mediagrab";
const MENU_LINK = "mediagrab-send-link";
const MENU_PAGE = "mediagrab-send-page";

function removeMenus() {
  return new Promise((resolve, reject) => {
    chrome.contextMenus.removeAll(() => {
      const error = chrome.runtime.lastError;
      if (error) reject(new Error(error.message));
      else resolve();
    });
  });
}

async function createMenus() {
  await removeMenus();
  api.contextMenus.create({id: MENU_LINK, title: "Send link to MediaGrab", contexts: ["link"]});
  api.contextMenus.create({id: MENU_PAGE, title: "Send page to MediaGrab", contexts: ["page"]});
}

function sendUrl(url) {
  let parsed;
  try { parsed = new URL(url); } catch {
    return Promise.reject(new Error("Only HTTP(S) links can be sent to MediaGrab."));
  }
  if (
    (parsed.protocol !== "http:" && parsed.protocol !== "https:") ||
    parsed.username ||
    parsed.password
  ) {
    return Promise.reject(new Error("Only credential-free HTTP(S) links can be sent to MediaGrab."));
  }
  return new Promise((resolve, reject) => {
    chrome.runtime.sendNativeMessage(HOST_NAME, {version: 1, type: "add-url", url}, (response) => {
      const error = chrome.runtime.lastError;
      if (error) return reject(new Error(error.message));
      if (!response || response.ok !== true) {
        return reject(new Error((response && response.error) || "MediaGrab did not accept the link."));
      }
      resolve(response);
    });
  });
}

const STORAGE_KEY = "mediagrabDetectedCandidates";
const MAX_CANDIDATES = 100;
const CANDIDATE_TTL_MS = 30 * 60 * 1000;
const OPTIONAL_ORIGIN = "*://*/*";
let writeQueue = Promise.resolve();

function responseContentType(details) {
  const header = (details.responseHeaders || []).find(
    (item) => item && typeof item.name === "string" && item.name.toLowerCase() === "content-type"
  );
  return header && typeof header.value === "string"
    ? header.value.split(";", 1)[0].trim().toLowerCase()
    : "";
}

function responseMetadata(details) {
  const headers = details.responseHeaders || [];
  const get = (name) => {
    const header = headers.find((item) => item && typeof item.name === "string" && item.name.toLowerCase() === name);
    return header && typeof header.value === "string" ? header.value : "";
  };
  const disposition = get("content-disposition");
  let filename = "";
  const encoded = disposition.match(/filename\*\s*=\s*(?:UTF-8'[^']*')?([^;]+)/i);
  const plain = disposition.match(/filename\s*=\s*(?:"([^"]*)"|([^;]*))/i);
  try {
    if (encoded) filename = decodeURIComponent(encoded[1].trim().replace(/^"|"$/g, ""));
    else if (plain) filename = (plain[1] || plain[2] || "").trim();
  } catch { filename = ""; }
  filename = filename.replace(/[\x00-\x1f\x7f/\\]/g, "").trim().replace(/^\.+|\.+$/g, "").slice(0, 180);
  let rawLength = get("content-length");
  if (details.statusCode === 206) {
    const range = get("content-range").match(/^bytes\s+\d+-\d+\/(\d+)$/i);
    rawLength = range ? range[1] : "";
  }
  const size = /^\d+$/.test(rawLength) ? Number(rawLength) : null;
  const language = get("content-language").split(",")[0].trim().toLowerCase() || null;
  return {filename: filename || null, size: Number.isSafeInteger(size) && size >= 0 ? size : null, language};
}

function classifyResponse(details) {
  let parsed;
  try { parsed = new URL(details.url); } catch { return null; }
  if (!/^https?:$/.test(parsed.protocol) || parsed.username || parsed.password) return null;
  const path = parsed.pathname.toLowerCase();
  const mime = responseContentType(details);
  if (path.endsWith(".m3u8") || /mpegurl/.test(mime)) return "HLS playlist";
  if (path.endsWith(".mpd") || mime.includes("dash+xml")) return "DASH manifest";
  if (/\.(vtt|srt|ass|ssa|ttml|dfxp)$/.test(path) || mime.includes("text/vtt")) return "Subtitle resource";
  if (/\.(mp4|m4v|mkv|webm|mov|ogv|avi|mpeg|mpg)$/.test(path) || mime.startsWith("video/")) {
    if (/(^|[._/-])(preview|trailer|teaser|sample|thumb)([._/-]|$)/i.test(path)) return "Preview clip";
    return "Video resource";
  }
  if (/\.(mp3|m4a|aac|ogg|opus|wav|flac|weba)$/.test(path) || mime.startsWith("audio/")) return "Audio resource";
  if (/\.(ts|m4s|cmfv|cmfa|mp4v)$/.test(path)) return "Media segment";
  if (details.type === "media") return "Media response";
  return null;
}

function mutateCandidates(mutator) {
  writeQueue = writeQueue.then(async () => {
    const stored = await api.storage.session.get(STORAGE_KEY);
    const current = Array.isArray(stored[STORAGE_KEY]) ? stored[STORAGE_KEY] : [];
    const now = Date.now();
    const fresh = current.filter((item) =>
      item && typeof item.url === "string" && Number.isInteger(item.tabId) &&
      Number.isFinite(item.lastSeenAt) && now - item.lastSeenAt >= 0 &&
      now - item.lastSeenAt < CANDIDATE_TTL_MS
    );
    const next = mutator(fresh, now).sort((a, b) => a.lastSeenAt - b.lastSeenAt);
    await api.storage.session.set({[STORAGE_KEY]: next.slice(-MAX_CANDIDATES)});
  }).catch((error) => {
    console.error("MediaGrab candidate storage failed:", error.message);
  });
  return writeQueue;
}

async function probeResourceSize(url) {
  let parsed;
  try { parsed = new URL(url); } catch { return null; }
  if (!/^https?:$/.test(parsed.protocol) || parsed.username || parsed.password) return null;
  for (const options of [
    {method: "HEAD", credentials: "include", redirect: "follow"},
    {method: "GET", credentials: "include", redirect: "follow", headers: {Range: "bytes=0-0"}}
  ]) {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 3000);
    try {
      const response = await fetch(url, {...options, signal: controller.signal});
      const finalUrl = new URL(response.url || url);
      if (!/^https?:$/.test(finalUrl.protocol) || finalUrl.username || finalUrl.password) {
        response.body?.cancel();
        return null;
      }
      if (options.method === "HEAD") {
        const length = response.headers.get("Content-Length") || "";
        response.body?.cancel();
        if (response.ok && /^\d+$/.test(length)) return Number(length);
        continue;
      }
      const range = response.headers.get("Content-Range") || "";
      const match = response.status === 206 && range.match(/^bytes\s+0-0\/(\d+)$/i);
      response.body?.cancel();
      if (match) {
        const size = Number(match[1]);
        if (Number.isSafeInteger(size) && size >= 0) return size;
      }
    } catch {
      // Some servers reject HEAD or Range; try the next bounded probe.
    } finally {
      clearTimeout(timeoutId);
    }
  }
  return null;
}

function probeCandidateSize(tabId, url) {
  if (typeof fetch !== "function") return;
  probeResourceSize(url).then((size) => {
    if (size === null || !Number.isSafeInteger(size)) return;
    return mutateCandidates((current) => {
      const item = current.find((candidate) =>
        candidate.tabId === tabId && candidate.url === url
      );
      if (item && item.size === null) item.size = size;
      return current;
    });
  }).catch((error) => {
    console.debug?.("MediaGrab size probe unavailable:", error.message);
  });
}

function handoffDetectedManifest(url, kind) {
  const mediaKind = kind === "HLS playlist" ? "hls" : kind === "DASH manifest" ? "dash" : null;
  if (!mediaKind) return;
  const message = {version: 1, type: "add-candidate", url, media_kind: mediaKind};
  if (typeof browser !== "undefined") {
    browser.runtime.sendNativeMessage(HOST_NAME, message).catch((error) => {
      console.debug("MediaGrab manifest detection handoff unavailable:", error.message);
    });
    return;
  }
  chrome.runtime.sendNativeMessage(HOST_NAME, message, (response) => {
    const error = chrome.runtime.lastError;
    if (error || !response || response.ok !== true) {
      console.debug("MediaGrab manifest detection handoff unavailable:", error?.message || response?.error || "No response");
    }
  });
}

async function isRootManifest(url, kind) {
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), 3500);
  try {
    const response = await fetch(url, {
      method: "GET", credentials: "include", redirect: "follow",
      headers: {Range: "bytes=0-1048575"}, signal: controller.signal
    });
    if (!response.ok) return false;
    const reader = response.body?.getReader();
    if (!reader) return false;
    const chunks = [];
    let received = 0;
    while (received < 1024 * 1024) {
      const {done, value} = await reader.read();
      if (done) break;
      chunks.push(value);
      received += value.byteLength;
    }
    await reader.cancel().catch(() => {});
    const bytes = new Uint8Array(Math.min(received, 1024 * 1024));
    let offset = 0;
    for (const chunk of chunks) {
      const length = Math.min(chunk.byteLength, bytes.length - offset);
      if (length <= 0) break;
      bytes.set(chunk.subarray(0, length), offset);
      offset += length;
    }
    const text = new TextDecoder().decode(bytes);
    if (kind === "HLS playlist") {
      return text.includes("#EXT-X-STREAM-INF") || text.includes("#EXT-X-MEDIA:");
    }
    return /<MPD[\s>]/i.test(text);
  } catch {
    return false;
  } finally {
    clearTimeout(timeoutId);
  }
}

function rememberCandidate(details) {
  if (!details) return;
  if (!Number.isInteger(details.tabId) || details.tabId < 0) return;
  if (typeof details.url !== "string") return;
  if (Number.isInteger(details.statusCode) && (details.statusCode < 200 || details.statusCode >= 300)) return;
  const kind = classifyResponse(details);
  if (!kind) return;
  const metadata = responseMetadata(details);
  // A manifest or segment is only one component of a stream, not the final file.
  if (kind === "HLS playlist" || kind === "DASH manifest" || kind === "Media segment") {
    metadata.size = null;
  }
  let newlyObserved = false;
  const update = mutateCandidates((current, now) => {
    const existing = current.find((item) => item.tabId === details.tabId && item.url === details.url);
    if (existing) {
      existing.kind = kind;
      if (metadata.filename) existing.filename = metadata.filename;
      if (metadata.language) existing.language = metadata.language;
      if (typeof details.requestId === "string") existing.requestId = details.requestId;
      if (Number.isInteger(details.frameId)) existing.frameId = details.frameId;
      if (typeof details.initiator === "string") existing.initiator = details.initiator;
      if (metadata.size !== null) existing.size = metadata.size;
      existing.lastSeenAt = now;
      return current;
    }
    newlyObserved = true;
    current.push({
      url: details.url, kind, ...metadata, tabId: details.tabId,
      requestId: typeof details.requestId === "string" ? details.requestId : null,
      frameId: Number.isInteger(details.frameId) ? details.frameId : null,
      initiator: typeof details.initiator === "string" ? details.initiator : null,
      firstSeenAt: now, lastSeenAt: now
    });
    return current;
  });
  if (kind === "HLS playlist" || kind === "DASH manifest") {
    update.then(async () => {
      if (newlyObserved && await isRootManifest(details.url, kind)) {
        handoffDetectedManifest(details.url, kind);
      }
    });
  }
  if (metadata.size === null && (
    kind === "Video resource" || kind === "Preview clip" || kind === "Audio resource" || kind === "Subtitle resource"
  )) {
    update.then(() => probeCandidateSize(details.tabId, details.url));
  }
  return update;
}

function removeTabCandidates(tabId) {
  return mutateCandidates((current) => current.filter((item) => item.tabId !== tabId));
}

function clearCandidates() {
  return mutateCandidates(() => []);
}

api.webRequest.onHeadersReceived.addListener(
  (details) => { rememberCandidate(details); },
  {urls: [OPTIONAL_ORIGIN], types: ["media", "xmlhttprequest", "other"]},
  ["responseHeaders"]
);
api.tabs.onUpdated.addListener((tabId, changeInfo) => {
  if (changeInfo.status === "loading") removeTabCandidates(tabId);
});
api.tabs.onRemoved.addListener((tabId) => removeTabCandidates(tabId));
api.permissions.onRemoved.addListener((removed) => {
  if (Array.isArray(removed.origins) && removed.origins.includes(OPTIONAL_ORIGIN)) clearCandidates();
});

api.runtime.onInstalled.addListener(() => {
  createMenus().catch((error) => console.error("MediaGrab menu setup failed:", error.message));
});
api.runtime.onStartup.addListener(() => {
  createMenus().catch((error) => console.error("MediaGrab menu setup failed:", error.message));
});
api.contextMenus.onClicked.addListener((info, tab) => {
  const url = info.menuItemId === MENU_LINK ? info.linkUrl : info.pageUrl;
  sendUrl(url).catch((error) => {
    // Never log the URL: signed media links may contain private tokens.
    console.error("MediaGrab handoff failed:", error.message);
  });
});
