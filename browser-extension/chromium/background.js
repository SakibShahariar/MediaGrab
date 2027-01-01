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
const SEGMENT_STORAGE_KEY = "mediagrabObservedSegments";
const MAX_CANDIDATES = 100;
const MAX_OBSERVED_SEGMENTS = 512;
const CANDIDATE_TTL_MS = 30 * 60 * 1000;
const CANDIDATE_ACTIVITY_REFRESH_MS = 5 * 60 * 1000;

function sizeDebugUrl(rawUrl) {
  try {
    const url = new URL(rawUrl);
    return {host: url.host, path: url.pathname};
  } catch { return {host: "", path: ""}; }
}
const OPTIONAL_ORIGIN = "*://*/*";
const MAX_REQUEST_LIFECYCLE = 2048;
const REQUEST_LIFECYCLE_TTL_MS = 2 * 60 * 1000;
const requestLifecycle = new Map();
let writeQueue = Promise.resolve();

function rememberRequestStart(details) {
  if (!details || typeof details.requestId !== "string" ||
      !Number.isInteger(details.tabId) || details.tabId < 0 ||
      typeof details.url !== "string") return;
  const now = Number.isFinite(details.timeStamp) ? details.timeStamp : Date.now();
  for (const [requestId, entry] of requestLifecycle) {
    if (now - entry.startedAt > REQUEST_LIFECYCLE_TTL_MS) requestLifecycle.delete(requestId);
  }
  if (requestLifecycle.size >= MAX_REQUEST_LIFECYCLE) {
    requestLifecycle.delete(requestLifecycle.keys().next().value);
  }
  requestLifecycle.set(details.requestId, {
    url: details.url, tabId: details.tabId,
    frameId: Number.isInteger(details.frameId) ? details.frameId : null,
    parentFrameId: Number.isInteger(details.parentFrameId) ? details.parentFrameId : null,
    initiator: typeof details.initiator === "string" ? details.initiator : null,
    startedAt: now
  });
  // Record recognizable media/download URLs at request start, then enrich
  // them with response MIME, filename, and size when headers arrive.
  rememberCandidate({...details, provisional: true});
}

function withRequestLifecycle(details) {
  if (!details || typeof details.requestId !== "string") return details;
  const start = requestLifecycle.get(details.requestId);
  if (!start || start.tabId !== details.tabId || start.url !== details.url) return details;
  const endedAt = Number.isFinite(details.timeStamp) ? details.timeStamp : Date.now();
  return {
    ...start, ...details,
    frameId: Number.isInteger(details.frameId) ? details.frameId : start.frameId,
    parentFrameId: Number.isInteger(details.parentFrameId) ? details.parentFrameId : start.parentFrameId,
    initiator: typeof details.initiator === "string" ? details.initiator : start.initiator,
    requestStartedAt: start.startedAt,
    requestDurationMs: Math.max(0, Math.round(endedAt - start.startedAt))
  };
}

function finishRequest(details, outcome = "complete") {
  if (!details || typeof details.requestId !== "string") return;
  const started = requestLifecycle.get(details.requestId);
  requestLifecycle.delete(details.requestId);
  if (!started) return;
  if (outcome === "error" || outcome === "redirect") {
    return mutateCandidates(current => current.filter(item =>
      !(item.tabId === started.tabId && item.url === started.url &&
        item.requestId === details.requestId && item.provisional === true)));
  }
  return mutateCandidates(current => {
    for (const item of current) {
      if (item.tabId === started.tabId && item.url === started.url &&
          item.requestId === details.requestId && item.provisional === true) {
        item.provisional = false;
      }
    }
    return current;
  });
}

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
  const mimeType = get("content-type").split(";", 1)[0].trim().toLowerCase() || null;
  return {
    filename: filename || null,
    size: Number.isSafeInteger(size) && size >= 0 ? size : null,
    sizeSource: size !== null ? (details.statusCode === 206 ? "content-range" : "content-length") : null,
    language, mimeType
  };
}

function classifyResponse(details) {
  let parsed;
  try { parsed = new URL(details.url); } catch { return null; }
  if (!/^https?:$/.test(parsed.protocol) || parsed.username || parsed.password) return null;
  const explicitKind = ({
    hls: "HLS playlist", dash: "DASH manifest", subtitle: "Subtitle resource",
    audio: "Audio resource", video: "Video resource"
  })[details.candidateKind];
  if (explicitKind) return explicitKind;
  const path = parsed.pathname.toLowerCase();
  const mime = responseContentType(details);
  const headers = details.responseHeaders || [];
  const disposition = headers.find(item =>
    item && typeof item.name === "string" && item.name.toLowerCase() === "content-disposition"
  )?.value || "";
  const attachment = /^\s*attachment(?:\s*;|\s*$)/i.test(disposition);

  if (path.endsWith(".m3u8") || /mpegurl/.test(mime)) return "HLS playlist";
  if (path.endsWith(".mpd") || mime.includes("dash+xml")) return "DASH manifest";
  if (/\.(vtt|srt|ass|ssa|ttml|dfxp)$/.test(path) || mime.includes("text/vtt")) return "Subtitle resource";
  if (/\.(ts|m4s|cmfv|cmfa|mp4v)$/.test(path) ||
      /^(?:video\/mp2t|video\/vnd\.dlna\.mpeg-tts|video\/iso\.segment|audio\/iso\.segment)$/.test(mime)) {
    return "Media segment";
  }
  if (/\.(mp4|m4v|mkv|webm|mov|ogv|avi|mpeg|mpg)$/.test(path) || mime.startsWith("video/")) {
    if (/(^|[._/-])(preview|trailer|teaser|sample|thumb)([._/-]|$)/i.test(path)) return "Preview clip";
    return "Video resource";
  }
  if (/\.(mp3|m4a|aac|ogg|opus|wav|flac|weba)$/.test(path) || mime.startsWith("audio/")) return "Audio resource";

  if (/\.(?:jpe?g|png|gif|webp|avif|bmp|svg|ico|tiff?)$/.test(path) || mime.startsWith("image/")) return "Image file";
  if (/\.(?:pdf|epub|mobi|azw3?|docx?|xlsx?|pptx?|odt|ods|odp|rtf|txt|csv)$/.test(path) ||
      /^(?:application\/(?:pdf|epub\+zip|msword|vnd\.ms-|vnd\.openxmlformats-|vnd\.oasis\.opendocument\.|rtf)|text\/(?:plain|csv))$/.test(mime)) {
    return "Document file";
  }
  if (/\.(?:zip|7z|rar|tar|gz|bz2|xz|zst|tgz)$/.test(path) ||
      /^(?:application\/(?:zip|x-7z-compressed|x-rar-compressed|gzip|x-tar|zstd|x-bzip2|x-xz))$/.test(mime)) {
    return "Archive file";
  }
  if (/\.(?:woff2?|ttf|otf|eot)$/.test(path) || mime.startsWith("font/") ||
      /^(?:application\/(?:font-woff|vnd\.ms-fontobject|x-font-ttf|x-font-otf))$/.test(mime)) {
    return "Font file";
  }
  if (attachment) return "Downloadable file";

  // Browser media requests are authoritative evidence of playable media even when
  // a CDN uses an opaque URL and omits Content-Type. Treat them as video
  // candidates so response-header metadata is retained.
  if (details.type === "media") return "Video resource";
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


let segmentWriteQueue = Promise.resolve();

function rememberObservedSegment(details, metadata) {
  if (details.statusCode !== 200 || !metadata ||
      !Number.isSafeInteger(metadata.size) || metadata.size <= 0 ||
      metadata.sizeSource !== "content-length") return;
  segmentWriteQueue = segmentWriteQueue.then(async () => {
    const stored = await api.storage.session.get(SEGMENT_STORAGE_KEY);
    const current = Array.isArray(stored[SEGMENT_STORAGE_KEY]) ? stored[SEGMENT_STORAGE_KEY] : [];
    const now = Date.now();
    const fresh = current.filter(item =>
      item && typeof item.url === "string" && Number.isInteger(item.tabId) &&
      Number.isFinite(item.lastSeenAt) && now - item.lastSeenAt >= 0 &&
      now - item.lastSeenAt < CANDIDATE_TTL_MS
    );
    const existing = fresh.find(item => item.tabId === details.tabId && item.url === details.url);
    if (existing) {
      existing.size = metadata.size;
      existing.lastSeenAt = now;
    } else {
      fresh.push({tabId:details.tabId, url:details.url, size:metadata.size, lastSeenAt:now});
    }
    fresh.sort((a,b) => a.lastSeenAt - b.lastSeenAt);
    await api.storage.session.set({[SEGMENT_STORAGE_KEY]:fresh.slice(-MAX_OBSERVED_SEGMENTS)});
  }).catch(error => {
    console.error("MediaGrab segment observation storage failed:", error.message);
  });
  return segmentWriteQueue;
}

async function removeTabObservedSegments(tabId) {
  await segmentWriteQueue;
  const stored = await api.storage.session.get(SEGMENT_STORAGE_KEY);
  const items = Array.isArray(stored[SEGMENT_STORAGE_KEY]) ? stored[SEGMENT_STORAGE_KEY] : [];
  await api.storage.session.set({[SEGMENT_STORAGE_KEY]:items.filter(item => item.tabId !== tabId)});
}

async function clearObservedSegments() {
  await segmentWriteQueue;
  await api.storage.session.set({[SEGMENT_STORAGE_KEY]:[]});
}

function rememberCandidate(details) {
  if (!details) return;
  if (!Number.isInteger(details.tabId) || details.tabId < 0) return;
  if (typeof details.url !== "string") return;
  if (Number.isInteger(details.statusCode) && (details.statusCode < 200 || details.statusCode >= 300)) return;
  const kind = classifyResponse(details);
  const metadata = responseMetadata(details);
  if (!metadata.language && typeof details.candidateLanguage === "string" && details.candidateLanguage.trim()) {
    metadata.language = details.candidateLanguage.trim().slice(0, 24).toLowerCase();
  }
  if (typeof details.candidateLabel === "string" && details.candidateLabel.trim()) {
    metadata.label = details.candidateLabel.trim().slice(0, 100);
  }
  if (kind === "Media segment") {
    rememberObservedSegment(details, metadata);
    return;
  }
  if (kind && metadata.size !== null) {
    if (typeof console.info === "function") console.info("[MediaGrab size-debug] background response", {
      ...sizeDebugUrl(details.url), tabId: details.tabId, requestType: details.type,
      status: details.statusCode, mimeType: metadata.mimeType,
      contentLength: (details.responseHeaders || []).find(h => h && h.name && h.name.toLowerCase() === "content-length")?.value || null,
      contentRange: (details.responseHeaders || []).find(h => h && h.name && h.name.toLowerCase() === "content-range")?.value || null,
      classifiedAs: kind, parsedSize: metadata.size, sizeSource: metadata.sizeSource
    });
  }
  if (!kind) return;
  // A manifest or segment is only one component of a stream, not the final file.
  if (kind === "HLS playlist" || kind === "DASH manifest") {
    metadata.size = null;
  }
  const update = mutateCandidates((current, now) => {
    const existing = current.find((item) => item.tabId === details.tabId && item.url === details.url);
    if (existing) {
      if (existing.kind !== kind) {
      const preserveTrackRole = (existing.kind === "Subtitle resource" || existing.kind === "Audio resource") &&
        kind === "HLS playlist";
      if (!preserveTrackRole) existing.kind = kind;
    }
      if (!existing.filename && metadata.filename) existing.filename = metadata.filename;
      if (!existing.label && metadata.label) existing.label = metadata.label;
      if (!existing.language && metadata.language) existing.language = metadata.language;
      if (metadata.mimeType) existing.mimeType = metadata.mimeType;
      if (!existing.sizeSource && metadata.sizeSource) existing.sizeSource = metadata.sizeSource;
      if (!existing.sourcePage && (details.documentUrl || details.originUrl)) {
        existing.sourcePage = details.documentUrl || details.originUrl;
      }
      if (!existing.requestId && typeof details.requestId === "string") existing.requestId = details.requestId;
      if (details.provisional !== true) existing.provisional = false;
      if (!Number.isInteger(existing.frameId) && Number.isInteger(details.frameId)) existing.frameId = details.frameId;
      if (!Number.isInteger(existing.parentFrameId) && Number.isInteger(details.parentFrameId)) existing.parentFrameId = details.parentFrameId;
      if (!existing.initiator && typeof details.initiator === "string") existing.initiator = details.initiator;
      if (!Number.isSafeInteger(existing.requestDurationMs) && Number.isSafeInteger(details.requestDurationMs)) {
        existing.requestDurationMs = details.requestDurationMs;
      }
      // A later response must not replace an already-known size with weaker data.
      if (existing.size === null && metadata.size !== null) {
        existing.size = metadata.size;
        existing.sizeSource = metadata.sizeSource;
      }
      // Keep active resources alive without writing session storage for every segment/request.
      if (now - existing.lastSeenAt >= CANDIDATE_ACTIVITY_REFRESH_MS) existing.lastSeenAt = now;
      return current;
    }
    current.push({
      url: details.url, kind, ...metadata, tabId: details.tabId,
      requestId: typeof details.requestId === "string" ? details.requestId : null,
      frameId: Number.isInteger(details.frameId) ? details.frameId : null,
      parentFrameId: Number.isInteger(details.parentFrameId) ? details.parentFrameId : null,
      initiator: typeof details.initiator === "string" ? details.initiator : null,
      requestDurationMs: Number.isSafeInteger(details.requestDurationMs) ? details.requestDurationMs : null,
      provisional: details.provisional === true,
      sourcePage: typeof details.documentUrl === "string" ? details.documentUrl :
        typeof details.originUrl === "string" ? details.originUrl : null,
      firstSeenAt: now, lastSeenAt: now
    });
    return current;
  });
return update;
}

function removeTabCandidates(tabId) {
  removeTabObservedSegments(tabId).catch(error => console.error("MediaGrab segment cleanup failed:", error.message));
  return mutateCandidates((current) => current.filter((item) => item.tabId !== tabId));
}

function clearCandidates() {
  clearObservedSegments().catch(error => console.error("MediaGrab segment cleanup failed:", error.message));
  return mutateCandidates(() => []);
}

const mediaRequestFilter = {
  urls: [OPTIONAL_ORIGIN],
  types: ["media", "xmlhttprequest", "other", "sub_frame", "object"]
};
api.webRequest.onBeforeRequest.addListener(rememberRequestStart, mediaRequestFilter);
api.webRequest.onHeadersReceived.addListener(
  (details) => { rememberCandidate(withRequestLifecycle(details)); },
  mediaRequestFilter,
  ["responseHeaders"]
);
api.webRequest.onBeforeRedirect.addListener(
  (details) => { finishRequest(details, "redirect"); }, mediaRequestFilter
);
api.webRequest.onCompleted.addListener(
  (details) => { finishRequest(details, "complete"); }, mediaRequestFilter
);
api.webRequest.onErrorOccurred.addListener(
  (details) => { finishRequest(details, "error"); }, mediaRequestFilter
);
api.tabs.onUpdated.addListener((tabId, changeInfo) => {
  if (changeInfo.status === "loading") removeTabCandidates(tabId);
});
api.tabs.onRemoved.addListener((tabId) => removeTabCandidates(tabId));
api.permissions.onRemoved.addListener((removed) => {
  if (Array.isArray(removed.origins) && removed.origins.includes(OPTIONAL_ORIGIN)) clearCandidates();
});


function pageCandidateMimeType(parsed, kind) {
  const path = parsed.pathname.toLowerCase();
  const extension = path.match(/\.([a-z0-9]+)$/)?.[1] || "";
  const byExtension = {
    m3u8: "application/vnd.apple.mpegurl", mpd: "application/dash+xml",
    vtt: "text/vtt", webvtt: "text/vtt", srt: "application/x-subrip",
    ass: "text/x-ssa", ssa: "text/x-ssa", ttml: "application/ttml+xml", dfxp: "application/ttaf+xml",
    mp3: "audio/mpeg", m4a: "audio/mp4", aac: "audio/aac", ogg: "audio/ogg",
    oga: "audio/ogg", opus: "audio/ogg", wav: "audio/wav", flac: "audio/flac",
    mp4: "video/mp4", m4v: "video/mp4", webm: "video/webm", mkv: "video/x-matroska",
    mov: "video/quicktime", ogv: "video/ogg", avi: "video/x-msvideo"
  };
  if (byExtension[extension]) return byExtension[extension];
  return ({
    hls: "application/vnd.apple.mpegurl", dash: "application/dash+xml",
    subtitle: "text/vtt", audio: "audio/mpeg", video: "video/mp4"
  })[kind] || "";
}

const SHARED_SCAN_LEASES_KEY = "mediagrabSharedScanLeases";
let sharedScanLeaseQueue = Promise.resolve();
const PAGE_CHANGE_KEY = "mediagrabPageChangeSignal";
api.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (message && message.type === "mediagrab:page-change") {
    const tabId = sender && sender.tab && sender.tab.id;
    if (!Number.isInteger(tabId) || tabId < 0) {
      sendResponse({ok: false});
      return false;
    }
    api.storage.session.set({[PAGE_CHANGE_KEY]: {
      tabId, frameId: Number.isInteger(sender.frameId) ? sender.frameId : null,
      pageUrl: typeof sender.url === "string" ? sender.url :
        typeof message.pageUrl === "string" ? message.pageUrl : "",
      at: Date.now()
    }}).then(() => sendResponse({ok: true})).catch(() => sendResponse({ok: false}));
    return true;
  }
  if (message && message.type === "mediagrab:page-media") {
    const tabId = sender && sender.tab && sender.tab.id;
    if (!Number.isInteger(tabId) || tabId < 0 || !Array.isArray(message.candidates)) {
      sendResponse({ok: false});
      return false;
    }
    const pageUrl = typeof sender.url === "string" ? sender.url :
      typeof message.pageUrl === "string" ? message.pageUrl : "";
    const accepted = message.candidates.slice(0, 120);
    const writes = [];
    for (const candidate of accepted) {
      if (!candidate || typeof candidate.url !== "string" || candidate.url.length > 4096) continue;
      let parsed;
      try { parsed = new URL(candidate.url); } catch { continue; }
      if (!/^https?:$/.test(parsed.protocol) || parsed.username || parsed.password) continue;
      const kind = String(candidate.kind || "").toLowerCase();
      const mime = pageCandidateMimeType(parsed, kind);
      writes.push(rememberCandidate({
        url: parsed.href, candidateKind: kind,
        candidateLabel: typeof candidate.label === "string" ? candidate.label : null,
        candidateLanguage: typeof candidate.language === "string" ? candidate.language : null,
        tabId, frameId: Number.isInteger(sender.frameId) ? sender.frameId : null,
        documentUrl: pageUrl, type: kind === "video" || kind === "audio" ? "media" : "other",
        statusCode: 200, responseHeaders: mime ? [{name: "Content-Type", value: mime}] : []
      }));
    }
    Promise.all(writes).then(() => sendResponse({ok: true, accepted: writes.length}))
      .catch(() => sendResponse({ok: false}));
    return true;
  }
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
