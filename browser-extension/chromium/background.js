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
const CANDIDATE_ACTIVITY_REFRESH_MS = 5 * 60 * 1000;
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
  // Browser media requests are authoritative evidence of playable media even when\n  // a CDN uses an opaque URL and omits Content-Type. Treat them as video\n  // candidates so the response metadata (and background size probe) is retained.\n  if (details.type === "media") return "Video resource";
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
    const before = JSON.stringify(fresh);
    const next = mutator(fresh, now).sort((a, b) => a.lastSeenAt - b.lastSeenAt);
    if (JSON.stringify(next) === before) return;
    await api.storage.session.set({[STORAGE_KEY]: next.slice(-MAX_CANDIDATES)});
  }).catch((error) => {
    console.error("MediaGrab candidate storage failed:", error.message);
  });
  return writeQueue;
}

function isSafeProbeUrl(url) {
  let parsed;
  try { parsed = new URL(url); } catch { return false; }
  const host = parsed.hostname.toLowerCase();
  // Size discovery is optional. Never probe local names or IP literals from
  // the extension's privileged background context.
  if (
    !/^https?:$/.test(parsed.protocol) || parsed.username || parsed.password ||
    host === "localhost" || host.endsWith(".localhost") ||
    host.endsWith(".local") || host.endsWith(".internal") ||
    host.endsWith(".lan") || host.startsWith("[") ||
    /^\d{1,3}(?:\.\d{1,3}){3}$/.test(host)
  ) return false;
  return true;
}

async function probeResourceSize(url) {
  if (!isSafeProbeUrl(url)) return null;
  // Try anonymous requests first for CDNs that reject credentialed CORS requests.
  // A 200 response without a size is not success: retry with the browser's
  // cookie context because some media hosts only expose metadata to logged-in playback.
  const attempts = [
    {method: "HEAD", credentials: "omit", redirect: "error"},
    {method: "HEAD", credentials: "include", redirect: "error"},
    {method: "GET", credentials: "omit", redirect: "error", headers: {Range: "bytes=0-0"}},
    {method: "GET", credentials: "include", redirect: "error", headers: {Range: "bytes=0-0"}}
  ];
  for (const options of attempts) {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 4000);
    try {
      const response = await fetch(url, {...options, signal: controller.signal});
      const finalUrl = new URL(response.url || url);
      if (!/^https?:$/.test(finalUrl.protocol) || finalUrl.username || finalUrl.password) {
        response.body?.cancel();
        return null;
      }
      const length = response.headers.get("Content-Length") || "";
      if (options.method === "HEAD") {
        response.body?.cancel();
        if (response.ok && /^\\d+$/.test(length)) {
          const size = Number(length);
          if (Number.isSafeInteger(size) && size >= 0) return size;
        }
        continue;
      }
      const range = response.headers.get("Content-Range") || "";
      const match = response.status === 206 && range.match(/^bytes\\s+0-0\\/(\\d+)$/i);
      response.body?.cancel();
      if (match) {
        const size = Number(match[1]);
        if (Number.isSafeInteger(size) && size >= 0) return size;
      }
      // Some servers ignore Range and answer 200 with the full representation
      // length. The body is cancelled immediately, so no media is downloaded.
      if (response.status === 200 && /^\\d+$/.test(length)) {
        const size = Number(length);
        if (Number.isSafeInteger(size) && size >= 0) return size;
      }
    } catch {
      // Continue to the next bounded anonymous/authenticated probe.
    } finally {
      clearTimeout(timeoutId);
    }
  }
  return null;
}

const pendingSizeProbes = new Set();

function probeCandidateSize(tabId, url) {
  if (typeof fetch !== "function") return;
  const probeKey = JSON.stringify([tabId, url]);
  if (pendingSizeProbes.has(probeKey)) return;
  pendingSizeProbes.add(probeKey);
  api.storage.session.get(STORAGE_KEY).then((stored) => {
    const candidates = Array.isArray(stored[STORAGE_KEY]) ? stored[STORAGE_KEY] : [];
    const candidate = candidates.find((item) => item.tabId === tabId && item.url === url);
    if (!candidate || candidate.size !== null) return null;
    return probeResourceSize(url);
  }).then((size) => {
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
  }).finally(() => {
    pendingSizeProbes.delete(probeKey);
  });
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
      if (existing.kind !== kind) existing.kind = kind;
      if (!existing.filename && metadata.filename) existing.filename = metadata.filename;
      if (!existing.language && metadata.language) existing.language = metadata.language;
      if (!existing.requestId && typeof details.requestId === "string") existing.requestId = details.requestId;
      if (!Number.isInteger(existing.frameId) && Number.isInteger(details.frameId)) existing.frameId = details.frameId;
      if (!existing.initiator && typeof details.initiator === "string") existing.initiator = details.initiator;
      // A later response must not replace an already-known size with weaker data.
      if (existing.size === null && metadata.size !== null) existing.size = metadata.size;
      // Keep active resources alive without writing session storage for every segment/request.
      if (now - existing.lastSeenAt >= CANDIDATE_ACTIVITY_REFRESH_MS) existing.lastSeenAt = now;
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


const SHARED_SCAN_LEASES_KEY = "mediagrabSharedScanLeases";
let sharedScanLeaseQueue = Promise.resolve();
api.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message || message.type !== "mediagrab:shared-scan") return false;
  const operation = sharedScanLeaseQueue.then(async () => {
    const stored = await api.storage.session.get(SHARED_SCAN_LEASES_KEY);
    const leases = stored[SHARED_SCAN_LEASES_KEY] || {};
    if (message.action === "acquire" && Number.isInteger(message.tabId)) {
      const key = String(message.tabId);
      const existing = leases[key];
      if (existing && Number.isFinite(existing.expiresAt) && existing.expiresAt > Date.now()) {
        sendResponse({acquired: false});
        return;
      }
      const owner = Date.now().toString(36) + "-" + Math.random().toString(36).slice(2);
      leases[key] = {owner, expiresAt: Date.now() + 120000};
      await api.storage.session.set({[SHARED_SCAN_LEASES_KEY]: leases});
      sendResponse({acquired: true, owner});
      return;
    }
    if (message.action === "release" && typeof message.owner === "string") {
      let changed = false;
      for (const [key, lease] of Object.entries(leases)) {
        if (lease && lease.owner === message.owner) {
          delete leases[key];
          changed = true;
        }
      }
      if (changed) await api.storage.session.set({[SHARED_SCAN_LEASES_KEY]: leases});
      sendResponse({released: true});
    }
  });
  sharedScanLeaseQueue = operation.catch((error) => {
    console.error("MediaGrab shared scan coordination failed:", error.message);
    sendResponse({error: "Shared scan coordination unavailable."});
  });
  return true;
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
