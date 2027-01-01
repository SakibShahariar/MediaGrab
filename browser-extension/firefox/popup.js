/* Page scan + automatic per-session media response detection. */
const api = typeof browser !== "undefined" ? browser : chrome;
const extensionVersion = api.runtime.getManifest().version;
const extensionVersionNode = document.getElementById("extension-version");
if (extensionVersionNode) {
  extensionVersionNode.textContent = "v" + extensionVersion;
  extensionVersionNode.title = "Browser extension version " + extensionVersion;
}
const HOST_NAME = "io.github.sakibshahariar.mediagrab";
const STORAGE_KEY = "mediagrabDetectedCandidates";

const statusNode = document.getElementById("status");
const list = document.getElementById("candidates");
const filterInput = document.getElementById("candidate-filter");
const queueStatus = document.getElementById("queue-status");
const connectionDot = document.querySelector(".status-dot");
const recheckButton = document.getElementById("recheck");
const crawlStartButton = document.getElementById("crawl-start");
const crawlCancelButton = document.getElementById("crawl-cancel");
const crawlDepthSelect = document.getElementById("crawl-depth");
const crawlPagesSelect = document.getElementById("crawl-pages");
const crawlStatusNode = document.getElementById("crawl-status");
let crawlController = null;
let currentTabForCrawl = null;
const renderedCandidateUrls = new Set();
const pinToggleButton = document.getElementById("pin-toggle");
const isSidebarPage = location.pathname.endsWith("/sidebar.html");
if (isSidebarPage) document.body.classList.add("sidebar-page");
const MAX_CANDIDATES = 100;
let pageMeta = {title: "", thumbnail: "", videoUrl: "", pageUrl: "", duration: 0, width: 0, height: 0};

let capturedThumbnailUrl = "";
let capturedThumbnailPromise = null;

async function capturePageThumbnail(thumbnailUrl = "") {
  if (!thumbnailUrl || typeof OffscreenCanvas === "undefined" ||
      typeof createImageBitmap !== "function") return null;
  if (capturedThumbnailUrl === thumbnailUrl && capturedThumbnailPromise) {
    return capturedThumbnailPromise;
  }
  capturedThumbnailUrl = thumbnailUrl;
  capturedThumbnailPromise = (async () => {
    const posterUrl = new URL(thumbnailUrl);
    const posterHost = posterUrl.hostname.toLowerCase();
    if (posterUrl.protocol !== "https:" || posterUrl.username || posterUrl.password ||
        posterHost === "localhost" || posterHost.endsWith(".localhost") ||
        posterHost.endsWith(".local") || posterHost.endsWith(".internal") ||
        /^\\d/.test(posterHost) || posterHost.startsWith("[")) return null;
    const response = await fetch(posterUrl.href, {
      credentials: "omit",
      referrerPolicy: "no-referrer",
      signal: AbortSignal.timeout(5000)
    });
    if (!response.ok) return null;
    const blob = await response.blob();
    if (!blob.type.startsWith("image/") || blob.size > 8 * 1024 * 1024) return null;
    const bitmap = await createImageBitmap(blob);
    try {
      if (!bitmap.width || !bitmap.height) return null;
      const scale = Math.min(320 / bitmap.width, 180 / bitmap.height, 1);
      const width = Math.max(1, Math.round(bitmap.width * scale));
      const height = Math.max(1, Math.round(bitmap.height * scale));
      const canvas = new OffscreenCanvas(width, height);
      const context = canvas.getContext("2d");
      if (!context) return null;
      context.drawImage(bitmap, 0, 0, width, height);
      const jpeg = await canvas.convertToBlob({type: "image/jpeg", quality: 0.68});
      if (jpeg.size > 96 * 1024) return null;
      const bytes = new Uint8Array(await jpeg.arrayBuffer());
      let binary = "";
      for (let offset = 0; offset < bytes.length; offset += 0x8000) {
        binary += String.fromCharCode(...bytes.subarray(offset, offset + 0x8000));
      }
      return "data:image/jpeg;base64," + btoa(binary);
    } finally {
      bitmap.close();
    }
  })().catch((error) => {
    console.debug("MediaGrab poster capture unavailable:", error.message);
    return null;
  });
  return capturedThumbnailPromise;
}

function classify(url, hint = "", mime = "") {
  let parsed;
  try { parsed = new URL(url); } catch { return null; }
  if (!/^https?:$/.test(parsed.protocol) || parsed.username || parsed.password) return null;
  const path = parsed.pathname.toLowerCase();
  const contentType = mime.split(";", 1)[0].trim().toLowerCase();
  if (path.endsWith(".m3u8") || /mpegurl/.test(contentType)) return "HLS playlist";
  if (path.endsWith(".mpd") || contentType.includes("dash+xml")) return "DASH manifest";
  if (/\.(vtt|srt|ass|ssa|ttml|dfxp)$/.test(path) || contentType.includes("text/vtt")) return "Subtitle file";
  if (/\.(mp4|m4v|mkv|webm|mov|ogv|avi|mpeg|mpg)$/.test(path) || contentType.startsWith("video/")) {
    if (/(^|[._/-])(preview|trailer|teaser|sample|thumb)([._/-]|$)/i.test(path)) return "Preview clip";
    return "Video file";
  }
  if (/\.(mp3|m4a|aac|ogg|opus|wav|flac|weba)$/.test(path) || contentType.startsWith("audio/")) return "Audio file";
  if (/\.(ts|m4s|cmfv|cmfa|mp4v)$/.test(path)) return "Media segment";
  if (hint === "video") return "Video element source";
  if (hint === "audio") return "Audio element source";
  if (hint === "subtitle") return "Subtitle track";
  const extension = path.match(/\.([a-z0-9]{1,12})$/i)?.[1] || "";
  if (/^(?:jpe?g|png|gif|webp|avif|bmp|svg|ico|tiff?)$/.test(extension) || hint === "image") return "Image file";
  if (/^(?:pdf|epub|mobi|azw3?|docx?|xlsx?|pptx?|odt|ods|odp|rtf|txt|csv)$/.test(extension) || hint === "document") return "Document file";
  if (/^(?:zip|7z|rar|tar|gz|bz2|xz|zst|tgz)$/.test(extension) || hint === "archive") return "Archive file";
  if (/^(?:woff2?|ttf|otf|eot)$/.test(extension) || hint === "font") return "Font file";
  if (hint === "download") return "Downloadable file";
  if (hint === "frame") return "Web page";
  return null;
}

function priorityFor(kind) {
  if (kind === "HLS playlist" || kind === "DASH manifest") return 0;
  if (kind.includes("Subtitle")) return 1;
  if (kind.includes("Video")) return 2;
  if (kind.includes("Audio")) return 3;
  return 4;
}

function sendNativeMessage(message) {
  if (typeof browser !== "undefined") return browser.runtime.sendNativeMessage(HOST_NAME, message);
  return new Promise((resolve, reject) => {
    chrome.runtime.sendNativeMessage(HOST_NAME, message, (response) => {
      const error = chrome.runtime.lastError;
      if (error) reject(new Error(error.message)); else resolve(response);
    });
  });
}

function safeSourcePageUrl(value) {
  if (typeof value !== "string" || !value.trim()) return null;
  try {
    const parsed = new URL(value);
    if (!/^https?:$/.test(parsed.protocol) || parsed.username || parsed.password) return null;
    parsed.search = "";
    parsed.hash = "";
    return parsed.href;
  } catch { return null; }
}

function sendNative(url, type = "add-candidate", extra = {}) {
  const expectedSize = Number.isSafeInteger(extra.size) && extra.size >= 0
    && !extra.estimatedSize && !extra.audio_url
    && extra.kind !== "HLS playlist" && extra.kind !== "DASH manifest"
    ? extra.size : undefined;
  const estimatedSize = Number.isSafeInteger(extra.size) && extra.size > 0
    && (extra.estimatedSize || extra.audio_url)
    && extra.kind !== "HLS playlist" && extra.kind !== "DASH manifest"
    ? extra.size : undefined;
  // Deliberately log only numeric size metadata; never log media URLs or filenames.
  console.info("[MediaGrab size-debug] extension outgoing", {
    type, rawSize: extra.size ?? null, estimatedFlag: Boolean(extra.estimatedSize),
    hasAudioTrack: Boolean(extra.audio_url), expected_size: expectedSize ?? null,
    estimated_size: estimatedSize ?? null
  });
  return sendNativeMessage({
    version: 1, type, url,
    source_page_url: safeSourcePageUrl(extra.sourcePage) ||
      safeSourcePageUrl(pageMeta.pageUrl) || undefined,
    title: safeFilenamePart(extra.filename || extra.title || pageMeta.title) || undefined,
    format: extra.format || undefined,
    media_kind: extra.media_kind || (extra.kind === "HLS playlist" ? "hls" : extra.kind === "DASH manifest" ? "dash" : undefined),
    audio_url: extra.audio_url || undefined,
    audio_only: extra.audioOnly === true || (extra.kind === "Audio file" && extra.media_kind === "hls"),
    thumbnail_data: extra.thumbnailData || undefined,
    duration_seconds: extra.duration || undefined,
    width: extra.width || undefined,
    height: extra.height || undefined,
    expected_size: expectedSize,
    estimated_size: estimatedSize
  });
}

async function refreshQueueStatus() {
  try {
    const response = await sendNativeMessage({version: 1, type: "get-status"});
    const counts = response && response.status;
    if (!response || response.ok !== true || !counts) throw new Error("status unavailable");
    const parts = [];
    if (counts.active) parts.push(counts.active + " active");
    if (counts.queued) parts.push(counts.queued + " queued");
    if (counts.completed) parts.push(counts.completed + " done");
    queueStatus.textContent = parts.length ? parts.join(" · ") : "Idle";
    connectionDot.classList.add("connected");
    connectionDot.classList.remove("offline");

  } catch (error) {
    queueStatus.textContent = "Offline";
    connectionDot.classList.remove("connected");
    connectionDot.classList.add("offline");
  }
}

function formatChip(url, kind) {
  const path = new URL(url).pathname.toLowerCase();
  const match = path.match(/\.([a-z0-9]+)$/);
  if (match) return match[1].toUpperCase();
  if (kind.includes("HLS")) return "M3U8";
  if (kind.includes("DASH")) return "MPD";
  if (kind.includes("Subtitle")) return "VTT";
  return kind.split(" ")[0].toUpperCase();
}

function languageLabel(code) {
  const names = {en: "English", es: "Spanish", fr: "French", de: "German", it: "Italian",
    pt: "Portuguese", ja: "Japanese", ko: "Korean", zh: "Chinese", ru: "Russian", ar: "Arabic",
    bn: "Bengali", hi: "Hindi", id: "Indonesian", ms: "Malay", th: "Thai", tr: "Turkish",
    ur: "Urdu", vi: "Vietnamese", fa: "Persian"};
  return names[code.toLowerCase()] || code.toUpperCase();
}

function cleanPageTitle(value) {
  return String(value || "")
    .replace(/[|]/g, " ")
    .replace(/[()]/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

function candidateTitle(url, kind, language = "") {
  const pageTitle = cleanPageTitle(pageMeta.title);
  const parsed = new URL(url);
  const encodedLeaf = parsed.pathname.split("/").filter(Boolean).pop() || parsed.host;
  let leaf = encodedLeaf;
  try { leaf = decodeURIComponent(encodedLeaf); } catch { /* Keep malformed escapes readable. */ }
  if (kind.includes("Subtitle")) {
    const match = leaf.match(/\.([a-z]{2,3})(?:[-_][a-z0-9]+)?\.(?:srt|vtt|ass|ssa)$/i);
    const code = language || (match && match[1]) || "";
    const label = code ? languageLabel(code) + " subtitles" : "Subtitles";
    return pageTitle ? label + " · " + pageTitle : label;
  }
  if (/^(?:Image|Document|Archive|Font|Downloadable) file$/.test(kind) || kind === "Web page") return leaf;
  if (pageTitle) return pageTitle;
  const stem = leaf
    .replace(/\.[a-z0-9]+$/i, "")
    .replace(/\.v\d+(?:_index\d*)?/i, "")
    .replace(/_(?:index|master|playlist|video)\d*$/i, "")
    .replace(/[_-]+/g, " ")
    .trim();
  if (stem && stem.length < 80 && !/^[0-9a-f]{16,}$/i.test(stem)) return stem;
  if (kind.includes("HLS")) return "HLS stream";
  if (kind.includes("DASH")) return "DASH stream";
  return parsed.host;
}

function readPageMeta(tabId) {
  return api.scripting.executeScript({
    target: {tabId},
    func: () => {
      const videos = [...document.querySelectorAll("video")];
      const video = videos.find((entry) => entry.currentSrc || entry.src || entry.poster) || videos[0] || null;
      const metaThumbnail = document.querySelector(
        'meta[property="og:image"], meta[property="og:image:url"], meta[name="twitter:image"], meta[property="twitter:image"], meta[itemprop="thumbnailUrl"]'
      )?.content || document.querySelector('link[rel="image_src"]')?.href || "";
      const rawThumbnail = videos.map((entry) => entry.poster).find(Boolean) || metaThumbnail;
      let thumbnail = "";
      let videoUrl = "";
      try {
        const candidate = rawThumbnail ? new URL(rawThumbnail, document.baseURI) : null;
        if (candidate && /^https?:$/.test(candidate.protocol)) thumbnail = candidate.href;
        const rawVideoUrl = video && (video.currentSrc || video.src);
        videoUrl = rawVideoUrl ? new URL(rawVideoUrl, document.baseURI).href : "";
      } catch {}
      // JSON-LD video objects often carry a poster even when the player does not.
      if (!thumbnail) {
        for (const script of document.querySelectorAll('script[type="application/ld+json"]')) {
          try {
            const parsed = JSON.parse(script.textContent || "null");
            const queue = Array.isArray(parsed) ? [...parsed] : [parsed];
            while (queue.length && !thumbnail) {
              const entry = queue.shift();
              if (!entry || typeof entry !== "object") continue;
              if (Array.isArray(entry)) { queue.push(...entry); continue; }
              const image = entry.thumbnailUrl || entry.thumbnailURL ||
                (typeof entry.thumbnail === "string" ? entry.thumbnail : "") ||
                (entry.thumbnail && (entry.thumbnail.url || entry.thumbnail.contentUrl)) || "";
              if (image) {
                try {
                  const candidate = new URL(Array.isArray(image) ? image[0] : image, document.baseURI);
                  if (/^https?:$/.test(candidate.protocol)) thumbnail = candidate.href;
                } catch {}
              }
              for (const value of Object.values(entry)) {
                if (value && typeof value === "object") queue.push(value);
              }
            }
          } catch {}
          if (thumbnail) break;
        }
      }
      let pageUrl = "";
      try {
        const currentPage = new URL(location.href);
        if (/^https?:$/.test(currentPage.protocol) && !currentPage.username && !currentPage.password) {
          currentPage.search = "";
          currentPage.hash = "";
          pageUrl = currentPage.href;
        }
      } catch {}
      return {
        title: document.title || "",
        thumbnail,
        videoUrl,
        pageUrl,
        duration: video && Number.isFinite(video.duration) ? video.duration : 0,
        width: video ? video.videoWidth : 0,
        height: video ? video.videoHeight : 0
      };
    }
  }).then((results) => (results && results[0] && results[0].result) ||
    {title: "", thumbnail: "", videoUrl: "", pageUrl: "", duration: 0, width: 0, height: 0});
}

function isSafeProbeUrl(rawUrl) {
  let url;
  try { url = new URL(rawUrl); } catch { return false; }
  if (!/^https?:$/.test(url.protocol) || url.username || url.password) return false;
  const host = url.hostname.toLowerCase();
  return Boolean(host && host !== "localhost" && !host.endsWith(".localhost") &&
    !host.endsWith(".local") && !host.endsWith(".internal") &&
    !host.endsWith(".test") && !host.endsWith(".invalid") &&
    !host.endsWith(".example") && !host.startsWith("[") &&
    !/^\d{1,3}(?:\.\d{1,3}){3}$/.test(host));
}


function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return "Size unknown";
  if (bytes === 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const index = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  return (bytes / (1024 ** index)).toFixed(index === 0 ? 0 : 1) + " " + units[index];
}

function formatDuration(seconds) {
  if (!Number.isFinite(seconds) || seconds <= 0) return "";
  const total = Math.floor(seconds);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  return hours
    ? `${hours}:${String(minutes).padStart(2, "0")}:${String(secs).padStart(2, "0")}`
    : `${minutes}:${String(secs).padStart(2, "0")}`;
}

function resolutionLabel(height) {
  return Number.isFinite(height) && height > 0 ? String(Math.round(height)) + "p" : "";
}

function candidateHeight(item) {
  return Number(item && item.height) ||
    Number(String(item && item.label || "").match(/(?:^|\D)(\d{2,4})p(?:\D|$)/i)?.[1]) || 0;
}

function safeFilenamePart(value) {
  return cleanPageTitle(value)
    .replace(/[<>:"/\\|?*\x00-\x1f\x7f]/g, " ")
    .replace(/\s+/g, " ")
    .replace(/[. ]+$/g, "")
    .slice(0, 150);
}

function downloadFilename(url, item, titleText, outputFormat) {
  const extension = String(outputFormat || item.format ||
    (new URL(url).pathname.match(/\.([a-z0-9]{1,12})$/i) || [])[1] ||
    (item.kind.includes("Video") || item.kind.includes("HLS") || item.kind.includes("DASH") ? "mp4"
      : item.kind.includes("Audio") ? "m4a" : item.kind.includes("Subtitle") ? "vtt" : "")).toLowerCase();
  const serverName = typeof item.filename === "string" ? item.filename.trim() : "";
  if (serverName) {
    const leaf = serverName.replace(/\\/g, "/").split("/").pop();
    const safe = safeFilenamePart(leaf);
    if (safe) {
      const stem = safe.replace(/\.[a-z0-9]{1,8}$/i, "");
      return extension ? stem + "." + extension : stem;
    }
  }

  const isGenericResource = /^(?:Image|Document|Archive|Font|Downloadable) file$/.test(item.kind) || item.kind === "Web page";
  const resourceTitle = safeFilenamePart(candidateTitle(url, item.kind, item.language || ""));
  const pageTitle = isGenericResource ? resourceTitle :
    (safeFilenamePart(pageMeta.title) || resourceTitle);
  let descriptor = "";
  if (item.kind.includes("Subtitle")) {
    const language = item.language || item.label || "Subtitles";
    descriptor = safeFilenamePart(languageLabel(String(language).split(/[-_]/, 1)[0])) + " subtitles";
  } else if (item.kind.includes("Audio")) {
    const language = item.language || item.label || "Audio";
    descriptor = "Audio " + safeFilenamePart(languageLabel(String(language).split(/[-_]/, 1)[0]));
  } else if (item.height) {
    descriptor = resolutionLabel(item.height);
  } else if (item.label && item.label !== "Video") {
    descriptor = safeFilenamePart(item.label);
  }

  const stem = [pageTitle, descriptor].filter(Boolean).join(" - ") || safeFilenamePart(titleText) || "Media";
  return extension ? stem + "." + extension : stem;
}

function displayTitle(url, kind, serverFilename = "", language = "") {
  const readableLanguage = kind.includes("Subtitle") && language
    ? (language.length <= 3 || /^[a-z]{2,3}[-_]/i.test(language)
      ? languageLabel(language.split(/[-_]/, 1)[0]) : language) : "";
  if (typeof serverFilename === "string" && serverFilename.trim()) {
    const safe = serverFilename.replace(/[\x00-\x1f\x7f/\\]/g, "").trim().replace(/^\.+|\.+$/g, "").slice(0, 180);
    if (safe) return readableLanguage && !safe.toLowerCase().includes(readableLanguage.toLowerCase())
      ? readableLanguage + " · " + safe : safe;
  }
  const base = candidateTitle(url, kind, language).replace(/\.[a-z0-9]+$/i, "");
  const extension = kind.includes("HLS") ? "m3u8"
    : kind.includes("DASH") ? "mpd"
    : kind.includes("Subtitle") ? "vtt"
    : kind.includes("Audio") ? "mp3"
    : (new URL(url).pathname.match(/\.([a-z0-9]{1,12})$/i) || [])[1] ||
      (/^(?:Image|Document|Archive|Font|Downloadable) file$/.test(kind) || kind === "Web page" ? "" : "mp4");
  return extension ? `${base}.${extension}` : candidateTitle(url, kind, serverFilename, language);
}

function scanTab(tabId) {
  const target = {tabId, allFrames: true};
  const pageScan = api.scripting.executeScript({
    target,
    func: () => {
      const sourcePage = (() => { try { const page = new URL(location.href); page.search = ""; page.hash = ""; return page.href; } catch { return ""; } })();
      const resources = performance.getEntriesByType("resource").slice(-1000).map((entry) => ({url: entry.name, hint: "", sourcePage}));
      const candidates = [];
      const subtitleTracks = [];
      const seen = new Map();
      const ignoredImageUrls = new Set();
      const rememberIgnoredImage = (raw) => {
        if (!raw) return;
        try {
          const url = new URL(String(raw).trim(), document.baseURI);
          if (/^https?:$/.test(url.protocol) && !url.username && !url.password) ignoredImageUrls.add(url.href);
        } catch {}
      };
      const isTinyImageElement = (element) => {
        const naturalWidth = Number(element.naturalWidth) || 0;
        const naturalHeight = Number(element.naturalHeight) || 0;
        const declaredWidth = Number.parseInt(element.getAttribute("width"), 10) || 0;
        const declaredHeight = Number.parseInt(element.getAttribute("height"), 10) || 0;
        const width = naturalWidth || declaredWidth;
        const height = naturalHeight || declaredHeight;
        if ((declaredWidth > 0 && declaredWidth < 8) || (declaredHeight > 0 && declaredHeight < 8)) return true;
        return width > 0 && height > 0 &&
          (width * height < 8192 || Math.max(width, height) < 80);
      };
      const isKnownTrackingImage = (raw) => {
        try {
          const path = new URL(raw, document.baseURI).pathname.toLowerCase();
          return /(?:^|[/_.-])(?:pixel|tracking[-_]?pixel|beacon|spacer|blank|transparent|1x1)(?:[._-](?:gif|png|jpe?g|webp))?$/i.test(path);
        } catch { return false; }
      };
      const add = (raw, hint = "", extra = {}) => {
        if (!raw || candidates.length >= 1000) return;
        let url;
        try { url = new URL(String(raw).trim(), document.baseURI); } catch { return; }
        if (!/^https?:$/.test(url.protocol) || url.username || url.password) return;
        const value = url.href;
        const key = hint + "|" + value;
        if (seen.has(key)) {
          const existing = candidates[seen.get(key)];
          for (const [name, metadata] of Object.entries(extra)) {
            if (metadata !== null && metadata !== undefined && metadata !== "" &&
                (existing[name] === null || existing[name] === undefined || existing[name] === "")) {
              existing[name] = metadata;
            }
          }
          return;
        }
        seen.set(key, candidates.length);
        candidates.push({url: value, hint, ...extra, sourcePage});
      };
      const addSrcset = (value, hint) => {
        if (!value || typeof value !== "string") return;
        const matches = [...value.matchAll(/(?:^|,)\s*([^\s,]+)(?:\s+([0-9.]+)(w|x))?/g)];
        if (!matches.length) return;
        let best = matches[matches.length - 1];
        let bestScore = -1;
        for (const match of matches) {
          const descriptor = Number(match[2]) || 0;
          const score = match[3] === "x" ? descriptor * 100000 : descriptor || matches.indexOf(match);
          if (score > bestScore) { best = match; bestScore = score; }
        }
        // A responsive image is one resource; keep the best declared variant,
        // not every thumbnail/retina rendition as a separate download result.
        add(best[1], hint);
      };
      const ABS_MEDIA_URL = /https?:\/\/[^\s"'<>()[\]{}|^\\]+?\.(?:mp4|m4v|webm|mkv|mov|ogv|avi|mpeg|mpg|mp3|m4a|aac|ogg|opus|wav|flac|weba|m3u8|mpd|vtt|srt|ass|ssa|ttml|dfxp)(?:[?#][^\s"'<>\\]*)?/gi;
      const QUOTED_MEDIA_URL = /["']((?:\.{0,2}\/)?[^\s"'<>()[\]{}|^\\:]{1,2048}?\.(?:mp4|m4v|webm|mkv|mov|ogv|avi|mpeg|mpg|mp3|m4a|aac|ogg|opus|wav|flac|weba|m3u8|mpd|vtt|srt|ass|ssa|ttml|dfxp)(?:\?[^\s"'<>\\]*)?)["']/gi;
      const DATA_SELECTOR = "[data-setup],[data-config],[data-video],[data-videos],[data-sources],[data-src],[data-file],[data-url],[data-hls],[data-mp4],[data-stream],[data-source],[data-video-src],[data-video-url],[data-media],[data-mp4-url],[data-hls-url],[data-dash],[flashvars]";
      const MAX_INLINE_SCRIPT_CHARS = 4 * 1024 * 1024;
      const normalizeEmbeddedText = (value) => String(value || "")
        .replace(/\\u002[fF]/g, "/").replace(/\\u0026/g, "&")
        .replace(/\\u003[dD]/g, "=").replace(/\\\//g, "/").replace(/&amp;/g, "&");
      const scanEmbeddedText = (value, label = "", language = "") => {
        if (!value || typeof value !== "string" || value.indexOf(".") < 0) return;
        const text = normalizeEmbeddedText(value);
        ABS_MEDIA_URL.lastIndex = 0;
        for (const match of text.matchAll(ABS_MEDIA_URL)) add(match[0], "", {label, language});
        QUOTED_MEDIA_URL.lastIndex = 0;
        for (const match of text.matchAll(QUOTED_MEDIA_URL)) {
          if (match[1].includes("/")) add(match[1], "", {label, language});
        }
      };
      const labelOf = (element) => {
        for (const name of ["label", "data-label", "title", "res", "data-res", "size", "data-size", "data-quality", "quality", "data-title"]) {
          const value = element.getAttribute?.(name);
          if (value) return String(value).slice(0, 80);
        }
        return "";
      };
      const scanDataAttributes = (root) => {
        for (const element of Array.from(root.querySelectorAll(DATA_SELECTOR)).slice(0, 500)) {
          const attrs = element.attributes || [];
          for (const attribute of attrs) {
            if (!attribute.name?.startsWith("data-") && attribute.name !== "flashvars") continue;
            const value = attribute.value;
            if (typeof value !== "string" || !value || value.length > 200000) continue;
            scanEmbeddedText(value, labelOf(element));
            if (value.length < 4096 && !/\s/.test(value)) add(value, "", {label: labelOf(element)});
          }
        }
      };
      let inlineScriptBudget = MAX_INLINE_SCRIPT_CHARS;
      const scanInlineScripts = (root) => {
        for (const script of root.querySelectorAll("script:not([src])")) {
          if (inlineScriptBudget <= 0) break;
          const type = (script.getAttribute("type") || "").toLowerCase();
          if (type && !type.includes("javascript") && !type.includes("json") && type !== "module" && !type.startsWith("text/x-")) continue;
          let text = script.textContent || "";
          if (!text) continue;
          if (text.length > inlineScriptBudget) text = text.slice(0, inlineScriptBudget);
          inlineScriptBudget -= text.length;
          scanEmbeddedText(text);
        }
      };
      const readPlayerProp = (object, name) => {
        try { return object ? object[name] : undefined; } catch { return undefined; }
      };
      const scannedPlayerLists = new WeakSet();
      const scanPlayerList = (list) => {
        if (!list || (typeof list !== "object" && typeof list !== "function") || scannedPlayerLists.has(list)) return;
        scannedPlayerLists.add(list);
        const length = Math.min(Number(readPlayerProp(list, "length")) || 0, 50);
        for (let index = 0; index < length; index++) {
          const item = readPlayerProp(list, index);
          if (!item) continue;
          const file = readPlayerProp(item, "file") || readPlayerProp(item, "src") || readPlayerProp(item, "url");
          if (typeof file === "string") {
            const label = readPlayerProp(item, "label") || readPlayerProp(item, "res") ||
              readPlayerProp(item, "size") || readPlayerProp(item, "quality") || "";
            const type = String(readPlayerProp(item, "type") || "").toLowerCase();
            add(file, type.startsWith("audio/") ? "audio" : "video", {label: String(label).slice(0, 80)});
          }
          const sources = readPlayerProp(item, "sources");
          if (sources && sources !== list) scanPlayerList(sources);
          const tracks = readPlayerProp(item, "tracks");
          const trackCount = Math.min(Number(readPlayerProp(tracks, "length")) || 0, 50);
          for (let index = 0; index < trackCount; index++) {
            const track = readPlayerProp(tracks, index);
            if (!track) continue;
            const kind = String(readPlayerProp(track, "kind") || "captions").toLowerCase();
            if (kind !== "captions" && kind !== "subtitles") continue;
            const file = readPlayerProp(track, "file") || readPlayerProp(track, "src");
            if (typeof file === "string") add(file, "subtitle", {
              label: String(readPlayerProp(track, "label") || "").slice(0, 80),
              language: String(readPlayerProp(track, "language") || readPlayerProp(track, "srclang") || "").slice(0, 16)
            });
          }
        }
      };
      const scanPlayerApis = () => {
        try {
          const pageWindow = window.wrappedJSObject || window;
          const jw = pageWindow.jwplayer;
          if (typeof jw === "function") {
            for (let index = 0; index < 10; index++) {
              let player;
              try { player = jw(index); } catch { break; }
              if (!player || typeof player.getPlaylist !== "function") break;
              scanPlayerList(player.getPlaylist());
            }
          }
        } catch {}
        try {
          const pageWindow = window.wrappedJSObject || window;
          const videojs = pageWindow.videojs;
          const players = videojs && typeof videojs.getPlayers === "function" ? videojs.getPlayers() : null;
          if (players) {
            for (const key of Object.keys(players).slice(0, 10)) {
              const player = players[key];
              if (!player) continue;
              if (typeof player.currentSources === "function") scanPlayerList(player.currentSources());
              const options = readPlayerProp(player, "options_");
              if (options) scanPlayerList(readPlayerProp(options, "sources"));
            }
          }
        } catch {}
        try {
          const pageWindow = window.wrappedJSObject || window;
          const player = readPlayerProp(pageWindow, "player");
          const source = player ? readPlayerProp(player, "source") : null;
          if (source && typeof source === "object") scanPlayerList(readPlayerProp(source, "sources"));
        } catch {}
      };
        // hls.js keeps alternate levels and external tracks in its live
        // controller rather than the DOM. Inspect only explicitly exposed
        // instances; never monkey-patch page APIs or collect request headers.
        try {
          const pageWindow = window.wrappedJSObject || window;
          const instances = new Set();
          const rememberInstance = (value) => {
            if (value && (typeof value === "object" || typeof value === "function")) instances.add(value);
          };
          for (const name of ["hls", "_hls", "hlsInstance", "hlsPlayer"]) {
            rememberInstance(readPlayerProp(pageWindow, name));
          }
          const globalNames = Object.keys(pageWindow).filter((name) => /hls/i.test(name)).slice(0, 40);
          for (const name of globalNames) rememberInstance(readPlayerProp(pageWindow, name));
          const player = readPlayerProp(pageWindow, "player");
          if (player) {
            rememberInstance(readPlayerProp(player, "hls"));
            rememberInstance(readPlayerProp(player, "_hls"));
          }
          const groupValue = value => Array.isArray(value)
            ? value.filter(item => typeof item === "string").slice(0, 8).join(",")
            : typeof value === "string" ? value.slice(0, 128) : "";
          for (const instance of instances) {
            // Subscribe to public hls.js events. The isolated observer turns
            // these notifications into a fresh MAIN-world player inspection.
            try {
              const on = readPlayerProp(instance, "on");
              const constructor = readPlayerProp(instance, "constructor");
              const eventMap = readPlayerProp(constructor, "Events") ||
                readPlayerProp(readPlayerProp(pageWindow, "Hls"), "Events");
              let subscriptions = readPlayerProp(pageWindow, "__mediagrabHlsEventSubscriptions");
              if (!subscriptions || typeof subscriptions.has !== "function") {
                subscriptions = new WeakSet();
                try { pageWindow.__mediagrabHlsEventSubscriptions = subscriptions; } catch {}
              }
              if (typeof on === "function" && subscriptions && !subscriptions.has(instance)) {
                subscriptions.add(instance);
                const eventFallbacks = {
                  MANIFEST_PARSED: "hlsManifestParsed",
                  LEVELS_UPDATED: "hlsLevelsUpdated",
                  LEVEL_UPDATED: "hlsLevelUpdated",
                  LEVEL_LOADED: "hlsLevelLoaded",
                  LEVEL_SWITCHED: "hlsLevelSwitched",
                  AUDIO_TRACKS_UPDATED: "hlsAudioTracksUpdated",
                  AUDIO_TRACK_SWITCHING: "hlsAudioTrackSwitching",
                  AUDIO_TRACK_SWITCHED: "hlsAudioTrackSwitched",
                  SUBTITLE_TRACKS_UPDATED: "hlsSubtitleTracksUpdated",
                  SUBTITLE_TRACKS_CLEARED: "hlsSubtitleTracksCleared",
                  SUBTITLE_TRACK_SWITCH: "hlsSubtitleTrackSwitch",
                  SUBTITLE_TRACK_SWITCHED: "hlsSubtitleTrackSwitched"
                };
                for (const [key, fallbackName] of Object.entries(eventFallbacks)) {
                  const eventName = readPlayerProp(eventMap, key) || fallbackName;
                  try {
                    on.call(instance, eventName, () => {
                      try { document.dispatchEvent(new Event("mediagrab:hls-state-change")); } catch {}
                    });
                  } catch {}
                }
              }
            } catch {}
            const levels = readPlayerProp(instance, "levels");
            const levelCount = Math.min(Number(readPlayerProp(levels, "length")) || 0, 64);
            const playerLevels = [];
            const playerTracks = {audio: [], subtitles: []};
            const instanceUrl = readPlayerProp(instance, "url");
            let groupAnchor = typeof instanceUrl === "string" ? instanceUrl : "";
            for (let index = 0; index < levelCount; index++) {
              const level = readPlayerProp(levels, index);
              if (!level) continue;
              const rawUrls = readPlayerProp(level, "url");
              const urls = (Array.isArray(rawUrls) ? rawUrls : [rawUrls])
                .filter(url => typeof url === "string").slice(0, 4);
              const height = Number(readPlayerProp(level, "height")) || null;
              const width = Number(readPlayerProp(level, "width")) || null;
              const bandwidth = Number(readPlayerProp(level, "bitrate") || readPlayerProp(level, "maxBitrate")) || null;
              const averageBandwidth = Number(readPlayerProp(level, "averageBitrate")) || null;
              const attrs = readPlayerProp(level, "attrs");
              const audioGroupId = groupValue(readPlayerProp(level, "audioGroupIds")) ||
                String(readPlayerProp(attrs, "AUDIO") || "").slice(0, 128);
              const subtitleGroupId = groupValue(readPlayerProp(level, "subtitleGroupIds")) ||
                String(readPlayerProp(attrs, "SUBTITLES") || "").slice(0, 128);
              const codecs = String(readPlayerProp(level, "codecs") ||
                [readPlayerProp(level, "videoCodec"), readPlayerProp(level, "audioCodec")].filter(Boolean).join(",") || "").slice(0, 160);
              const frameRate = Number(readPlayerProp(level, "frameRate")) || null;
              const representationId = String(readPlayerProp(level, "id") ?? readPlayerProp(level, "urlId") ?? "").slice(0, 80);
              playerLevels.push({urls, height, width, bandwidth, averageBandwidth, audioGroupId, subtitleGroupId,
                codecs, frameRate, representationId});
              if (!groupAnchor && urls.length) groupAnchor = urls[0];
              for (const url of urls) add(url, "", {
                label: height ? height + "p" : "", width, height, bandwidth, averageBandwidth,
                audioGroupId, subtitleGroupId, codecs, frameRate, representationId
              });
            }
            for (const [trackType, hint, limit, target] of [
              ["audioTracks", "audio", 32, playerTracks.audio],
              ["subtitleTracks", "subtitle", 32, playerTracks.subtitles]
            ]) {
              const tracks = readPlayerProp(instance, trackType);
              const count = Math.min(Number(readPlayerProp(tracks, "length")) || 0, limit);
              for (let index = 0; index < count; index++) {
                const track = readPlayerProp(tracks, index);
                if (!track) continue;
                const rawUrl = readPlayerProp(track, "url");
                let normalizedTrackUrl = "";
                if (typeof rawUrl === "string" && rawUrl) {
                  try {
                    const parsedTrackUrl = new URL(rawUrl, document.baseURI);
                    if (!/^https?:$/.test(parsedTrackUrl.protocol) || parsedTrackUrl.username || parsedTrackUrl.password) continue;
                    normalizedTrackUrl = parsedTrackUrl.href;
                  } catch { continue; }
                } else if (hint !== "audio") continue;
                const metadata = {
                  url: normalizedTrackUrl, inBand: hint === "audio" && !normalizedTrackUrl,
                  language: String(readPlayerProp(track, "lang") || readPlayerProp(track, "language") || "").slice(0, 16),
                  label: String(readPlayerProp(track, "name") || readPlayerProp(track, "label") || "").slice(0, 80),
                  groupId: String(readPlayerProp(track, "groupId") || "").slice(0, 128),
                  assocLanguage: String(readPlayerProp(track, "assocLang") || "").slice(0, 16),
                  channels: String(readPlayerProp(track, "channels") || "").slice(0, 32),
                  codec: String(readPlayerProp(track, "audioCodec") || readPlayerProp(track, "textCodec") || "").slice(0, 80),
                  isDefault: readPlayerProp(track, "default") === true,
                  autoSelect: readPlayerProp(track, "autoselect") === true
                };
                target.push(metadata);
                if (normalizedTrackUrl) {
                  const candidateMetadata = {...metadata};
                  delete candidateMetadata.url;
                  add(normalizedTrackUrl, hint, candidateMetadata);
                }
              }
            }
            if (groupAnchor && playerLevels.length) {
              try {
                const normalized = new URL(groupAnchor, document.baseURI);
                if (/^https?:$/.test(normalized.protocol) && !normalized.username && !normalized.password) {
                  add(normalized.href, "hls-player-group", {
                    playerGroup: {levels: playerLevels, audio: playerTracks.audio, subtitles: playerTracks.subtitles}
                  });
                }
              } catch {}
            }
          }
        } catch {}
      const scanRoots = [document];
      const shadowHosts = document.querySelectorAll("*");
      for (let index = 0; index < shadowHosts.length && index < 5000; index++) {
        if (scanRoots.length >= 200) break;
        const host = shadowHosts[index];
        try { if (host.shadowRoot) scanRoots.push(host.shadowRoot); } catch {}
      }
      for (const root of scanRoots) {
        scanDataAttributes(root);
        scanInlineScripts(root);
      }
      const nodes = [];
      const seenNodes = new Set();
      for (const root of scanRoots) {
        for (const element of root.querySelectorAll("a[href], area[href], img, video, audio, source, track[src], iframe[src], frame[src], embed[src], object[data], link[href], meta[content], [style*='url(']")) {
          if (!seenNodes.has(element)) { seenNodes.add(element); nodes.push(element); }
        }
      }
      for (const element of nodes) {
        const tag = element.tagName.toLowerCase();
        if (tag === "a" || tag === "area") {
          const href = element.getAttribute("href");
          if (element.hasAttribute("download")) add(href, "download");
          else if (href && /\.(?:m3u8|mpd|vtt|srt|ass|ssa|ttml|dfxp|mp4|m4v|mkv|webm|mov|ogv|avi|mpeg|mpg|mp3|m4a|aac|ogg|opus|wav|flac|weba|jpe?g|png|gif|webp|avif|bmp|svg|ico|tiff?|pdf|epub|mobi|azw3?|docx?|xlsx?|pptx?|odt|ods|odp|rtf|txt|csv|zip|7z|rar|tar|gz|bz2|xz|zst|woff2?|ttf|otf|eot)(?:$|[?#])/i.test(href)) add(href);
        } else if (tag === "img") {
          const imageSources = [
            element.currentSrc, element.getAttribute("src"),
            ...["data-src", "data-original", "data-lazy-src", "data-original-src"].map((attr) => element.getAttribute(attr))
          ].filter(Boolean);
          if (isTinyImageElement(element) || imageSources.some(isKnownTrackingImage)) {
            imageSources.forEach(rememberIgnoredImage);
            for (const attr of ["srcset", "data-srcset"]) {
              const value = element.getAttribute(attr);
              if (value) for (const match of value.matchAll(/(?:^|,)\s*([^\s,]+)/g)) rememberIgnoredImage(match[1]);
            }
          } else {
            for (const value of imageSources) add(value, "image");
            addSrcset(element.getAttribute("srcset"), "image");
            addSrcset(element.getAttribute("data-srcset"), "image");
          }
        } else if (tag === "video" || tag === "audio") {
          const hint = tag;
          const mediaMetadata = tag === "video" ? {
            width: Number(element.videoWidth) || null,
            height: Number(element.videoHeight) || null,
            duration: Number.isFinite(element.duration) ? element.duration : null
          } : {};
          add(element.currentSrc || element.getAttribute("src"), hint, mediaMetadata);
          // Child source URLs inherit the dimensions of their owning video element.
          // Video posters are presentation thumbnails, not separate downloadable results.
          for (const child of element.querySelectorAll("source")) add(child.getAttribute("src"), hint, mediaMetadata);
        } else if (tag === "source") {
          const type = (element.getAttribute("type") || "").toLowerCase();
          const parent = element.parentElement?.tagName.toLowerCase() || "";
          const hint = type.startsWith("image/") || parent === "picture" ? "image"
            : parent === "video" || type.startsWith("video/") ? "video"
            : parent === "audio" || type.startsWith("audio/") ? "audio" : "";
          add(element.getAttribute("src"), hint);
          addSrcset(element.getAttribute("srcset"), hint);
        } else if (tag === "track") {
          const language = element.srclang || element.track?.language || "";
          const label = element.label || "";
          try {
            const url = new URL(element.getAttribute("src"), document.baseURI);
            if (/^https?:$/.test(url.protocol) && !url.username && !url.password &&
                subtitleTracks.length < 500 && !subtitleTracks.some((item) => item.url === url.href)) {
              subtitleTracks.push({url: url.href, hint: "subtitle", language, label});
            }
          } catch { /* Ignore malformed subtitle URLs without failing the page scan. */ }
        } else if (tag === "iframe" || tag === "frame") {
          add(element.getAttribute("src"), "frame");
        } else if (tag === "embed") {
          add(element.getAttribute("src"), "download");
        } else if (tag === "object") {
          add(element.getAttribute("data"), "download");
        } else if (tag === "link") {
          const rel = (element.getAttribute("rel") || "").toLowerCase();
          const as = (element.getAttribute("as") || "").toLowerCase();
          // Browser/site icons are page chrome, not useful grabber results.
          const hint = /image_src/.test(rel) || as === "image" ? "image"
            : as === "font" ? "font" : as === "document" ? "document" : "";
          if (hint || /preload|attachment/.test(rel)) add(element.getAttribute("href"), hint);
        } else if (tag === "meta") {
          const key = (element.getAttribute("property") || element.getAttribute("name") || "").toLowerCase();
          const value = element.getAttribute("content");
          // Social preview images are page decoration; video posters already supply thumbnails.
          if (/^(og:video|twitter:player:stream)$/.test(key)) add(value, "video");
          else if (/^og:audio$/.test(key)) add(value, "audio");
        }
        const style = element.getAttribute("style");
        if (style && style.includes("url(")) {
          const rect = typeof element.getBoundingClientRect === "function" ? element.getBoundingClientRect() : null;
          // Tiny decorative backgrounds (icons, badges, UI chrome) create noise.
          if (!rect || (rect.width >= 96 && rect.height >= 64)) {
            for (const match of style.matchAll(/url\(\s*['"]?([^'")]+)['"]?\s*\)/g)) add(match[1], "image");
          }
        }
      }
      // Read common player APIs that keep alternate qualities and tracks out
      // of the live DOM until a user opens the player's quality menu.
      scanPlayerApis();
      // Inspect same-origin child frames where the browser exposes their documents.
      for (const frame of document.querySelectorAll("iframe, frame")) {
        try {
          if (frame.contentDocument) {
            for (const element of frame.contentDocument.querySelectorAll("img[src], video[src], audio[src], a[download]")) {
              const tag = element.tagName.toLowerCase();
              add(element.currentSrc || element.getAttribute("src") || element.getAttribute("href"),
                tag === "img" ? "image" : tag === "video" || tag === "audio" ? tag : "download");
            }
          }
        } catch { /* Cross-origin frames are intentionally not inspected. */ }
      }
      // Alternate servers are frequently stored on tabs/buttons as embed URLs,
      // not as media sources. Preserve those page URLs for a bounded follow-up
      // crawl so selecting a different server exposes its own player resources.
      const serverPages = [];
      const serverControls = document.querySelectorAll(
        'a[href], area[href], button, [role="button"], [role="tab"], [data-server], [data-server-id], [data-server-url], [data-embed], [data-embed-url], [data-iframe-url], [data-player-url]'
      );
      for (const element of Array.from(serverControls).slice(0, 300)) {
        const marker = [
          element.id, element.className, element.getAttribute("name"),
          element.getAttribute("title"), element.getAttribute("aria-label"),
          element.getAttribute("data-server"), element.getAttribute("data-server-id"),
          element.textContent
        ].filter(value => typeof value === "string").join(" ").slice(0, 1200);
        if (!/(?:server|mirror|embed|player|source|host|stream)/i.test(marker)) continue;
        const values = [];
        for (const name of [
          "data-server-url", "data-embed-url", "data-iframe-url",
          "data-player-url", "data-url", "data-src", "data-link", "href"
        ]) {
          const value = element.getAttribute(name);
          if (value) values.push(value);
        }
        const handler = element.getAttribute("onclick") || "";
        for (const match of handler.matchAll(/["']([^"']{1,2048})["']/g)) {
          const value = match[1]?.trim();
          if (value && (/^(?:https?:)?\/\//i.test(value) || value.startsWith("/"))) values.push(value);
        }
        for (const raw of values) {
          try {
            const url = new URL(raw, document.baseURI);
            if (!/^https?:$/.test(url.protocol) || url.username || url.password) continue;
            const value = url.href;
            if (/\.(?:m3u8|mpd|mp4|m4v|webm|mkv|mov|mp3|m4a|aac|ogg|opus|wav|vtt|srt|ass|ssa|ttml|dfxp)(?:$|[?#])/i.test(value)) {
              add(value);
            } else if (serverPages.length < 30 && !serverPages.some(item => item.url === value)) {
              serverPages.push({url:value, hint:"server-page", sourcePage});
            }
          } catch {}
        }
      }
      const usefulResources = resources.filter((item) => !ignoredImageUrls.has(item.url) && !isKnownTrackingImage(item.url));
      return [...usefulResources, ...candidates, ...subtitleTracks, ...serverPages];
    }
  });
  const mainWorldPlayerScan = typeof api.runtime?.getBrowserInfo === "function"
    ? Promise.resolve([])
    : api.scripting.executeScript({
      target,
      world: "MAIN",
      func: () => {
        if (typeof window === "undefined") return [];
        const found = [];
        const seen = new Set();
        const sourcePage = (() => { try { const page = new URL(location.href); page.search = ""; page.hash = ""; return page.href; } catch { return ""; } })();
        const read = (object, name) => {
          try { return object ? object[name] : undefined; } catch { return undefined; }
        };
        const add = (raw, hint, extra = {}) => {
          if (typeof raw !== "string" || !raw.trim() || found.length >= 300) return;
          try {
            const url = new URL(raw.trim(), document.baseURI);
            if (!/^https?:$/.test(url.protocol) || url.username || url.password) return;
            url.hash = "";
            const value = url.href;
            const key = hint + "|" + value;
            if (seen.has(key)) return;
            seen.add(key);
            found.push({url: value, hint, ...extra, sourcePage});
          } catch {}
        };
        const scanned = new WeakSet();
        const scanList = (list) => {
          if (!list || (typeof list !== "object" && typeof list !== "function") || scanned.has(list)) return;
          scanned.add(list);
          const count = Math.min(Number(read(list, "length")) || 0, 50);
          for (let index = 0; index < count; index++) {
            const item = read(list, index);
            if (!item) continue;
            const file = read(item, "file") || read(item, "src") || read(item, "url");
            if (typeof file === "string") {
              const type = String(read(item, "type") || "").toLowerCase();
              const label = read(item, "label") || read(item, "res") || read(item, "size") || read(item, "quality") || "";
              add(file, type.startsWith("audio/") ? "audio" : "video", {label: String(label).slice(0, 80)});
            }
            const sources = read(item, "sources");
            if (sources && sources !== list) scanList(sources);
            const tracks = read(item, "tracks");
            const trackCount = Math.min(Number(read(tracks, "length")) || 0, 50);
            for (let index = 0; index < trackCount; index++) {
              const track = read(tracks, index);
              if (!track) continue;
              const kind = String(read(track, "kind") || "captions").toLowerCase();
              if (kind !== "captions" && kind !== "subtitles") continue;
              const trackUrl = read(track, "file") || read(track, "src");
              if (typeof trackUrl === "string") add(trackUrl, "subtitle", {
                label: String(read(track, "label") || "").slice(0, 80),
                language: String(read(track, "language") || read(track, "srclang") || "").slice(0, 16)
              });
            }
          }
        };
        try {
          const jw = window.jwplayer;
          if (typeof jw === "function") {
            for (let index = 0; index < 10; index++) {
              let player;
              try { player = jw(index); } catch { break; }
              if (!player || typeof player.getPlaylist !== "function") break;
              scanList(player.getPlaylist());
            }
          }
        } catch {}
        try {
          const videojs = window.videojs;
          const players = videojs && typeof videojs.getPlayers === "function" ? videojs.getPlayers() : null;
          if (players) {
            for (const key of Object.keys(players).slice(0, 10)) {
              const player = players[key];
              if (!player) continue;
              if (typeof player.currentSources === "function") scanList(player.currentSources());
              const options = read(player, "options_");
              if (options) scanList(read(options, "sources"));
            }
          }
        } catch {}
        try {
          const player = read(window, "player");
          const playerSource = player ? read(player, "source") : null;
          if (playerSource && typeof playerSource === "object") scanList(read(playerSource, "sources"));
        } catch {}
        // Chromium's isolated-world scan cannot see page-owned hls.js objects.
        // Inspect exposed instances in MAIN world, preserving rendition/track
        // relationships without patching Hls.prototype or observing credentials.
        try {
          const instances = new Set();
          const remember = value => {
            if (value && (typeof value === "object" || typeof value === "function")) instances.add(value);
          };
          for (const name of ["hls", "_hls", "hlsInstance", "hlsPlayer"]) remember(read(window, name));
          for (const name of Object.keys(window).filter(name => /hls/i.test(name)).slice(0, 40)) {
            remember(read(window, name));
          }
          const player = read(window, "player");
          if (player) {
            remember(read(player, "hls"));
            remember(read(player, "_hls"));
          }
          const groupValue = value => {
            if (Array.isArray(value)) return value.filter(item => typeof item === "string").slice(0, 8).join(",");
            return typeof value === "string" ? value.slice(0, 128) : "";
          };
          for (const instance of instances) {
            const levels = read(instance, "levels");
            const levelCount = Math.min(Number(read(levels, "length")) || 0, 64);
            for (let index = 0; index < levelCount; index++) {
              const level = read(levels, index);
              if (!level) continue;
              const rawUrls = read(level, "url");
              const urls = Array.isArray(rawUrls) ? rawUrls.slice(0, 4) : [rawUrls];
              const height = Number(read(level, "height")) || null;
              const width = Number(read(level, "width")) || null;
              const bandwidth = Number(read(level, "bitrate") || read(level, "maxBitrate")) || null;
              const attrs = read(level, "attrs");
              const audioGroupId = groupValue(read(level, "audioGroupIds")) ||
                String(read(attrs, "AUDIO") || "").slice(0, 128);
              const subtitleGroupId = groupValue(read(level, "subtitleGroupIds")) ||
                String(read(attrs, "SUBTITLES") || "").slice(0, 128);
              const codecs = String(read(level, "codecs") ||
                [read(level, "videoCodec"), read(level, "audioCodec")].filter(Boolean).join(",") || "").slice(0, 160);
              const frameRate = Number(read(level, "frameRate")) || null;
              const representationId = String(read(level, "id") ?? read(level, "urlId") ?? "").slice(0, 80);
              for (const url of urls) if (typeof url === "string") add(url, "video", {
                label: height ? height + "p" : "", width, height, bandwidth,
                audioGroupId, subtitleGroupId, codecs, frameRate, representationId
              });
            }
            for (const [trackType, hint, limit] of [
              ["audioTracks", "audio", 32], ["subtitleTracks", "subtitle", 32]
            ]) {
              const tracks = read(instance, trackType);
              const count = Math.min(Number(read(tracks, "length")) || 0, limit);
              for (let index = 0; index < count; index++) {
                const track = read(tracks, index);
                if (!track) continue;
                const url = read(track, "url");
                if (typeof url !== "string") continue;
                add(url, hint, {
                  language: String(read(track, "lang") || read(track, "language") || "").slice(0, 16),
                  label: String(read(track, "name") || read(track, "label") || "").slice(0, 80),
                  groupId: String(read(track, "groupId") || "").slice(0, 128),
                  assocLanguage: String(read(track, "assocLang") || "").slice(0, 16),
                  channels: String(read(track, "channels") || "").slice(0, 32),
                  codec: String(read(track, "audioCodec") || read(track, "textCodec") || "").slice(0, 80),
                  isDefault: read(track, "default") === true,
                  autoSelect: read(track, "autoselect") === true
                });
              }
            }
          }
        } catch {}
        return found;
      }
    }).then((results) => Array.isArray(results)
      ? results.flatMap((item) => Array.isArray(item?.result) ? item.result : [])
      : []).catch(() => []);
  const flatten = (results) => Array.isArray(results)
    ? results.flatMap((item) => Array.isArray(item?.result) ? item.result : [])
    : [];
  return Promise.all([pageScan, mainWorldPlayerScan]).then(([pageResults, playerResults]) => [
    ...flatten(pageResults),
    ...playerResults
  ]);
}

async function getObservedCandidates(tabId) {
  const [stored, segmentStored] = await Promise.all([
    api.storage.session.get(STORAGE_KEY),
    api.storage.session.get("mediagrabObservedSegments")
  ]);
  const now = Date.now();
  const isFreshForTab = item => item && item.tabId === tabId &&
    typeof item.url === "string" && Number.isFinite(item.lastSeenAt) &&
    now - item.lastSeenAt >= 0 && now - item.lastSeenAt < 30 * 60 * 1000;
  const items = (Array.isArray(stored[STORAGE_KEY]) ? stored[STORAGE_KEY] : [])
    .filter(isFreshForTab);
  const segments = (Array.isArray(segmentStored.mediagrabObservedSegments)
    ? segmentStored.mediagrabObservedSegments : [])
    .filter(item => isFreshForTab(item) && Number.isSafeInteger(item.size) && item.size > 0)
    .map(item => ({...item, kind:"Media segment", sizeSource:"content-length"}));
  items.push(...segments);
  console.info("[MediaGrab size-debug] popup received observed candidates", items.map(item => {
    let parsed;
    try { parsed = new URL(item.url); } catch { parsed = null; }
    return {
      host: parsed ? parsed.host : "", path: parsed ? parsed.pathname : "",
      kind: item.kind, size: item.size ?? null, sizeSource: item.sizeSource || null,
      mimeType: item.mimeType || null
    };
  }));
  return items;
}

async function removeObservedCandidate(tabId, url) {
  const stored = await api.storage.session.get(STORAGE_KEY);
  const candidates = Array.isArray(stored[STORAGE_KEY]) ? stored[STORAGE_KEY] : [];
  await api.storage.session.set({[STORAGE_KEY]: candidates.filter((item) => item.tabId !== tabId || item.url !== url)});
}


const selectedCandidates = new Map();
const candidateGroups = new Map();
const candidateMetadataCache = new Map();
const CANDIDATE_METADATA_CACHE_KEY = "mediagrabCandidateMetadataCache";
let candidateMetadataCacheTabId = null;

async function hydrateCandidateMetadataCache() {
  if (!api.storage || !api.storage.session) return;
  try {
    const stored = await api.storage.session.get(CANDIDATE_METADATA_CACHE_KEY);
    const entries = stored && stored[CANDIDATE_METADATA_CACHE_KEY];
    if (!Array.isArray(entries)) return;
    for (const entry of entries) {
      if (!entry || typeof entry.key !== "string" || !entry.item ||
          !Number.isInteger(entry.tabId) || typeof entry.item.url !== "string") continue;
      candidateMetadataCache.set(entry.key, entry.item);
    }
  } catch (error) {
    console.debug("MediaGrab metadata cache restore unavailable:", error.message);
  }
}

async function persistCandidateMetadataCache() {
  if (!api.storage || !api.storage.session) return;
  try {
    const entries = [...candidateMetadataCache.entries()].slice(-500).map(([key, item]) => {
      // Probe promises are transient runtime state and cannot be structured-cloned.
      const persistedItem = {...item};
      return {key, tabId: Number(String(key).split("|", 1)[0]), item: persistedItem};
    });
    await api.storage.session.set({[CANDIDATE_METADATA_CACHE_KEY]: entries});
  } catch (error) {
    console.debug("MediaGrab metadata cache persistence unavailable:", error.message);
  }
}
const typeFilter = document.getElementById("type-filter");
const minimumSizeFilter = document.getElementById("minimum-size-filter");
const selectVisibleButton = document.getElementById("select-visible");
const clearSelectionButton = document.getElementById("clear-selection");
const invertSelectionButton = document.getElementById("invert-selection");
const bulkDownloadButton = document.getElementById("bulk-download");
const selectionSummary = document.getElementById("selection-summary");
const sortSelect = document.getElementById("sort-candidates");
const hideAddedCheckbox = document.getElementById("hide-added");
let candidateFoundSequence = 0;
let activeScanSequence = 0;
let activeScanInProgress = false;
let pendingSidebarTabSwitch = false;
let autoRefreshQueued = false;

const SHARED_SCAN_SNAPSHOT_KEY = "mediagrabSharedScanSnapshots";
const SHARED_SCAN_MAX_AGE_MS = 120000;
let activeSharedScanLease = null;

function settleWithin(task, timeoutMs, fallback) {
  return new Promise(resolve => {
    let settled = false;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      resolve(value);
    };
    const timer = setTimeout(() => finish(fallback), timeoutMs);
    Promise.resolve().then(() => typeof task === "function" ? task() : task)
      .then(finish, () => finish(fallback));
  });
}

function readSharedScanSnapshot(tabId, pageUrl, minScannedAt = Date.now() - SHARED_SCAN_MAX_AGE_MS) {
  return settleWithin(
    () => api.storage.session.get(SHARED_SCAN_SNAPSHOT_KEY),
    500,
    null
  ).then((stored) => {
    if (!stored) return null;
    const snapshots = stored[SHARED_SCAN_SNAPSHOT_KEY] || {};
    const snapshot = snapshots[String(tabId)];
    return snapshot && snapshot.pageUrl === pageUrl &&
      Number.isFinite(snapshot.scannedAt) && snapshot.scannedAt >= minScannedAt
      ? snapshot : null;
  });
}

async function acquireSharedScan(tab, force) {
  const requestedAt = Date.now();
  const minScannedAt = force ? requestedAt : requestedAt - SHARED_SCAN_MAX_AGE_MS;
  if (!force) {
    const cached = await readSharedScanSnapshot(tab.id, tab.url, minScannedAt);
    if (cached) return {snapshot: cached, owner: null};
  }

  // A popup can be destroyed immediately after opening the sidebar, before
  // its asynchronous release message reaches the background worker. Never
  // leave the persistent sidebar waiting on that abandoned lease indefinitely.
  const waitDeadline = Date.now() + 5000;
  for (let attempt = 0; attempt < 16 && Date.now() < waitDeadline; attempt += 1) {
    let response;
    try {
      response = await settleWithin(
        () => api.runtime.sendMessage({
          type: "mediagrab:shared-scan",
          action: "acquire",
          tabId: tab.id
        }),
        750,
        null
      );
      if (!response) {
        console.debug("MediaGrab shared scan lock did not respond; scanning independently.");
        return {snapshot: null, owner: null};
      }
    } catch (error) {
      console.debug("MediaGrab shared scan lock unavailable; scanning independently:", error.message);
      return {snapshot: null, owner: null};
    }

    if (response && response.error) {
      console.debug("MediaGrab shared scan lock failed; scanning independently:", response.error);
      return {snapshot: null, owner: null};
    }
    if (response && response.acquired && typeof response.owner === "string") {
      if (!force) {
        const cached = await readSharedScanSnapshot(tab.id, tab.url, minScannedAt);
        if (cached) {
          await releaseSharedScan(response.owner);
          return {snapshot: cached, owner: null};
        }
      }
      return {snapshot: null, owner: response.owner};
    }

    const cached = await readSharedScanSnapshot(tab.id, tab.url, minScannedAt);
    if (cached) return {snapshot: cached, owner: null};
    await new Promise(resolve => setTimeout(resolve, 150));
  }

  // The other view may have vanished without releasing its lock. Reuse any
  // same-page snapshot, even if it is just outside the normal freshness window;
  // otherwise fail open and perform this view's scan rather than spin forever.
  const staleSnapshot = force ? null : await readSharedScanSnapshot(tab.id, tab.url, 0);
  return {snapshot: staleSnapshot, owner: null};
}

async function releaseSharedScan(owner) {
  if (!owner) return;
  try {
    await settleWithin(
      () => api.runtime.sendMessage({type: "mediagrab:shared-scan", action: "release", owner}),
      300,
      null
    );
  } catch {}
  if (activeSharedScanLease === owner) activeSharedScanLease = null;
}

async function invalidateSharedScanSnapshot(tabId) {
  try {
    const stored = await settleWithin(
      () => api.storage.session.get(SHARED_SCAN_SNAPSHOT_KEY),
      1200,
      null
    );
    if (!stored) return;
    const snapshots = stored[SHARED_SCAN_SNAPSHOT_KEY] || {};
    if (!Object.prototype.hasOwnProperty.call(snapshots, String(tabId))) return;
    delete snapshots[String(tabId)];
    await settleWithin(
      () => api.storage.session.set({[SHARED_SCAN_SNAPSHOT_KEY]: snapshots}),
      1200,
      null
    );
  } catch (error) {
    console.debug("MediaGrab shared scan cache invalidation unavailable:", error.message);
  }
}

async function publishSharedScanSnapshot(tab, candidates, metadata) {
  const stored = await settleWithin(
    () => api.storage.session.get(SHARED_SCAN_SNAPSHOT_KEY),
    500,
    null
  );
  if (!stored) return;
  const snapshots = stored[SHARED_SCAN_SNAPSHOT_KEY] || {};
  snapshots[String(tab.id)] = {
    pageUrl: tab.url,
    scannedAt: Date.now(),
    pageMeta: metadata,
    candidates
  };
  await settleWithin(
    () => api.storage.session.set({[SHARED_SCAN_SNAPSHOT_KEY]: snapshots}),
    500,
    null
  );
}

function resetCandidateListForReplacement() {
  list.replaceChildren();
  candidateGroups.clear();
  selectedCandidates.clear();
  updateSelectionSummary();
  renderedCandidateUrls.clear();
}

function renderSharedScanSnapshot(snapshot, tab) {
  resetCandidateListForReplacement();
  pageMeta = snapshot.pageMeta || {title: "", thumbnail: "", videoUrl: "", duration: 0, width: 0, height: 0};
  for (const item of snapshot.candidates || []) {
    if (item && typeof item.url === "string") addCandidate(item.url, item, tab.id, tab.url);
  }
  applyCandidateFilter();
  statusNode.textContent = (snapshot.candidates || []).length
    ? "" : "No downloadable resources found on this page yet.";
  if (crawlStartButton) crawlStartButton.disabled = !isSafeCrawlPageUrl(tab.url, tab.url);
}

window.addEventListener("pagehide", () => {
  if (activeSharedScanLease) {
    api.runtime.sendMessage({
      type: "mediagrab:shared-scan",
      action: "release",
      owner: activeSharedScanLease
    }).catch(() => {});
    activeSharedScanLease = null;
  }
});

function candidateGroupForKind(kind) {
  if (/HLS|DASH|stream|manifest/i.test(kind)) return "Streams";
  if (/Video|Preview/i.test(kind)) return "Video";
  if (/Audio/i.test(kind)) return "Audio";
  if (/Subtitle/i.test(kind)) return "Subtitles";
  if (/Image/i.test(kind)) return "Images";
  if (/Document|Web page/i.test(kind)) return "Documents";
  if (/Archive/i.test(kind)) return "Archives";
  return "Other files";
}

function candidateIsBulkDownloadable(item) {
  return item && item.kind !== "HLS playlist" && item.kind !== "DASH manifest" &&
    item.kind !== "Media segment" && /^https?:$/.test((() => {
      try { return new URL(item.url).protocol; } catch { return ""; }
    })());
}

function updateSelectionSummary() {
  const items = [...selectedCandidates.values()];
  const known = items.filter(item => Number.isSafeInteger(item.size) && item.size >= 0);
  const total = known.reduce((sum, item) => sum + item.size, 0);
  const unknown = items.length - known.length;
  const estimated = known.some(item => item.estimatedSize);
  const sizeText = known.length ? (estimated ? "~" : "") + formatBytes(total) : "size unknown";
  selectionSummary.textContent = items.length
    ? items.length + " selected · " + sizeText + (unknown ? " · " + unknown + " unknown" : "")
    : "Nothing selected";
  bulkDownloadButton.disabled = items.length === 0;
  bulkDownloadButton.textContent = items.length ? "Add selected (" + items.length + ")" : "Add selected";
}

function candidatePassesSizeFilter(item, minimumBytes) {
  return !item || !Number.isSafeInteger(item.size) || item.size < 0 || item.size >= minimumBytes;
}

function sortCandidateGroup(group) {
  const groupList = group.querySelector(".group-items");
  if (!groupList) return;
  const mode = sortSelect ? sortSelect.value : "found";
  const nodes = [...groupList.children];
  nodes.sort((a, b) => {
    if (mode === "name") return (a.dataset.title || "").localeCompare(b.dataset.title || "", undefined, {numeric: true, sensitivity: "base"}) || Number(a.dataset.foundOrder) - Number(b.dataset.foundOrder);
    if (mode === "size") {
      const left = a._mediagrabItem && Number.isSafeInteger(a._mediagrabItem.size) ? a._mediagrabItem.size : null;
      const right = b._mediagrabItem && Number.isSafeInteger(b._mediagrabItem.size) ? b._mediagrabItem.size : null;
      if (left === null && right !== null) return 1;
      if (right === null && left !== null) return -1;
      if (left !== null && right !== null && left !== right) return right - left;
    }
    return Number(a.dataset.foundOrder) - Number(b.dataset.foundOrder);
  });
  for (const node of nodes) groupList.append(node);
}

function sortAllCandidateGroups() {
  for (const group of candidateGroups.values()) sortCandidateGroup(group);
}

const HIDDEN_FILE_TYPES_KEY = "mediagrabHiddenFileTypes";
const DEFAULT_HIDDEN_FILE_TYPES = ["documents"];
let hiddenFileTypes = new Set(DEFAULT_HIDDEN_FILE_TYPES);

async function loadHiddenFileTypes() {
  try {
    const stored = await api.storage.local.get(HIDDEN_FILE_TYPES_KEY);
    const values = stored && stored[HIDDEN_FILE_TYPES_KEY];
    if (Array.isArray(values)) {
      const allowed = new Set(["documents", "images", "archives", "fonts", "other"]);
      hiddenFileTypes = new Set(values.map(value => value === "other_images" ? "images" : value).filter(value => allowed.has(value)));
    }
  } catch (error) {
    console.debug("MediaGrab hidden-file preferences unavailable:", error.message);
  }
}

function candidateIsHiddenByPreference(item) {
  if (!item) return false;
  const path = (() => { try { return new URL(item.url).pathname.toLowerCase(); } catch { return ""; } })();
  const filename = String(item.filename || "").toLowerCase().replace(/\\/g, "/").split("/").pop() || "";
  // URL.pathname excludes query strings, so signed URLs remain classifiable.
  const extension = (filename.match(/\.([a-z0-9]{1,12})$/) ||
    path.match(/\.([a-z0-9]{1,12})$/) || [])[1] || "";
  const mime = String(item.mimeType || "").split(";", 1)[0].trim().toLowerCase();
  if (hiddenFileTypes.has("documents") &&
      (item.kind === "Document file" || /^(?:pdf|epub|mobi|azw3?|docx?|xlsx?|pptx?|odt|ods|odp|rtf|txt|csv)$/.test(extension) ||
       /^(?:application\/(?:pdf|msword|vnd\.|epub)|text\/(?:plain|csv))/.test(mime))) return true;
  if (hiddenFileTypes.has("images") &&
      (item.kind === "Image file" || /^(?:png|jpe?g|gif|webp|avif|bmp|svg|ico|tiff?)$/.test(extension) || mime.startsWith("image/"))) return true;
  if (hiddenFileTypes.has("archives") &&
      (item.kind === "Archive file" || /^(?:zip|7z|rar|tar|gz|bz2|xz|zst|tgz)$/.test(extension) ||
       /^(?:application\/(?:zip|x-7z-compressed|x-rar-compressed|x-tar|gzip|x-bzip2|x-xz))$/.test(mime))) return true;
  if (hiddenFileTypes.has("fonts") &&
      (item.kind === "Font file" || /^(?:woff2?|ttf|otf|eot)$/.test(extension) ||
       /^(?:font\/|application\/(?:font|x-font|vnd\.ms-fontobject))/.test(mime))) return true;
  if (hiddenFileTypes.has("other") &&
      (item.kind === "Downloadable file" || item.kind === "Web page")) return true;
  return false;
}

function applyCandidateFilter() {
  const query = filterInput.value.trim().toLowerCase();
  const category = typeFilter ? typeFilter.value : "all";
  const minimumBytes = minimumSizeFilter ? Number(minimumSizeFilter.value) || 0 : 0;
  for (const node of list.querySelectorAll(".candidate")) {
    const matchesText = !query || node.dataset.search.includes(query);
    const matchesType = category === "all" || node.dataset.group === category;
    const matchesSize = candidatePassesSizeFilter(node._mediagrabItem, minimumBytes);
    const matchesAdded = !(hideAddedCheckbox && hideAddedCheckbox.checked && node.dataset.added === "true");
    const matchesPreference = !candidateIsHiddenByPreference(node._mediagrabItem);
    node.hidden = !matchesText || !matchesType || !matchesSize || !matchesAdded || !matchesPreference;
    if (!matchesPreference && selectedCandidates.has(node.dataset.url)) {
      selectedCandidates.delete(node.dataset.url);
      const checkbox = node.querySelector(".candidate-select");
      if (checkbox) checkbox.checked = false;
      node.classList.remove("selected");
    }
  }
  updateSelectionSummary();
  for (const group of list.querySelectorAll(".resource-group")) {
    const visible = group.querySelectorAll(".candidate:not([hidden])").length;
    group.hidden = visible === 0;
    const count = group.querySelector(".group-count");
    if (count) count.textContent = String(visible);
  }
}

function setCandidateSelected(node, checked) {
  const item = node._mediagrabItem;
  if (!item || !candidateIsBulkDownloadable(item)) return;
  if (checked) selectedCandidates.set(item.url, item);
  else selectedCandidates.delete(item.url);
  node.classList.toggle("selected", checked);
  updateSelectionSummary();
}

async function addSelectedCandidates() {
  const items = [...selectedCandidates.values()];
  if (!items.length || bulkDownloadButton.disabled) return;
  // A rescan can replace currentTabForCrawl while a native handoff is pending.
  // Keep cleanup scoped to the tab whose candidates were selected.
  const handoffTabId = currentTabForCrawl && typeof currentTabForCrawl.id === "number"
    ? currentTabForCrawl.id : null;
  bulkDownloadButton.disabled = true;
  bulkDownloadButton.textContent = "Adding…";
  const individualButtons = [...list.querySelectorAll("button.download")];
  for (const button of individualButtons) button.disabled = true;
  let added = 0;
  const failed = [];
  for (let index = 0; index < items.length; index++) {
    const item = items[index];
    // Selection may change while native handoff is awaiting a response.
    // Skip entries already handed off individually or deselected in the meantime.
    if (!selectedCandidates.has(item.url)) continue;
    try {
      const filename = downloadFilename(item.url, item, displayTitle(item.url, item.kind, item.filename, item.language || ""), item.format || null);
      const response = await sendNative(item.url, "add-url", {
        filename, format: item.format || null, kind: item.kind, media_kind: item.mediaKind,
        audio_url: item.audioUrl, audioOnly: item.audioOnly === true ||
          (item.kind === "Audio file" && item.mediaKind === "hls"),
        duration: item.duration, width: item.width, height: item.height,
        size: item.size, estimatedSize: item.estimatedSize, sourcePage: item.sourcePage
      });
      if (!response || response.ok !== true) throw new Error((response && response.error) || "Rejected");
      added++;
      if (item.observed && handoffTabId !== null) {
        removeObservedCandidate(handoffTabId, item.observedUrl || item.url).catch((error) => {
          console.error("MediaGrab candidate cleanup failed:", error.message);
        });
      }
      selectedCandidates.delete(item.url);
      const node = [...list.querySelectorAll(".candidate")].find(entry => entry.dataset.url === item.url);
      if (node) {
        const checkbox = node.querySelector(".candidate-select");
        if (checkbox) {
          checkbox.checked = false;
          if (!reviewOnly) checkbox.disabled = true;
        }
        node.classList.remove("selected");
        const action = node.querySelector("button.download");
        if (action) { action.disabled = true; action.textContent = "Added"; }
        node.dataset.added = "true";
        applyCandidateFilter();
      }
    } catch (error) {
      failed.push({url: item.url, error: error.message || "Unknown error"});
    }
    bulkDownloadButton.textContent = "Adding " + (index + 1) + "/" + items.length + "…";
  }
  updateSelectionSummary();
  if (failed.length) {
    statusNode.textContent = added + " added; " + failed.length + " failed. Failed items remain selected for retry.";
  } else {
    statusNode.textContent = added + " resources added to MediaGrab.";
  }
  for (const button of individualButtons) {
    const node = button.closest(".candidate");
    if (node && node.dataset.added !== "true") button.disabled = false;
  }
  bulkDownloadButton.disabled = selectedCandidates.size === 0;
}

function selectVisibleCandidates(mode) {
  for (const node of list.querySelectorAll(".candidate")) {
    if (node.hidden || !candidateIsBulkDownloadable(node._mediagrabItem)) continue;
    const checkbox = node.querySelector(".candidate-select");
    if (!checkbox) continue;
    const next = mode === "invert" ? !checkbox.checked : mode === "select";
    checkbox.checked = next;
    setCandidateSelected(node, next);
  }
}

filterInput.addEventListener("input", applyCandidateFilter);
typeFilter?.addEventListener("change", applyCandidateFilter);
minimumSizeFilter?.addEventListener("change", applyCandidateFilter);
sortSelect?.addEventListener("change", sortAllCandidateGroups);
hideAddedCheckbox?.addEventListener("change", applyCandidateFilter);
selectVisibleButton?.addEventListener("click", () => selectVisibleCandidates("select"));
clearSelectionButton?.addEventListener("click", () => {
  selectedCandidates.clear();
  for (const node of list.querySelectorAll(".candidate")) {
    const checkbox = node.querySelector(".candidate-select");
    if (checkbox) checkbox.checked = false;
    node.classList.remove("selected");
  }
  updateSelectionSummary();
});
invertSelectionButton?.addEventListener("click", () => selectVisibleCandidates("invert"));
bulkDownloadButton?.addEventListener("click", () => addSelectedCandidates());


function candidateDedupKey(url) {
  const parsed = new URL(url);
  // Most media hosts append request/session/analytics parameters that change
  // on every observation. Retain only parameters that actually distinguish a
  // downloadable quality/representation; treating every unknown query value
  // as identity was allowing the same file to appear several times.
  const identityParameters = new Set([
    "id", "file", "media_id", "asset_id", "resource_id", "video_id",
    "document_id", "v",
    // Keep server/mirror identity when a player reuses one endpoint path.
    "server", "server_id", "serverid", "mirror", "mirror_id",
    "embed_id", "host_id", "player_id", "stream_id"
  ]);
  const variantParameters = new Set([
    "quality", "resolution", "height", "width", "bitrate", "bandwidth",
    "itag", "format", "representation", "representation_id", "variant"
  ]);
  for (const key of [...parsed.searchParams.keys()]) {
    const normalizedKey = key.toLowerCase();
    if (!variantParameters.has(normalizedKey) && !identityParameters.has(normalizedKey)) {
      parsed.searchParams.delete(key);
    }
  }
  parsed.searchParams.sort();
  parsed.hash = "";
  return parsed.href;
}

function candidateVariantFacts(item) {
  const representationId = String(item && item.representationId || "").trim();
  const width = Number(item && item.width) || 0;
  const height = Number(item && item.height) || 0;
  const bandwidth = Number(item && item.bandwidth) || 0;
  return {
    representationId,
    width: Number.isFinite(width) && width > 0 ? Math.round(width) : 0,
    height: Number.isFinite(height) && height > 0 ? Math.round(height) : 0,
    bandwidth: Number.isFinite(bandwidth) && bandwidth > 0 ? Math.round(bandwidth) : 0
  };
}

function candidateUrlHasVariantParameter(rawUrl) {
  const variantParameters = new Set([
    "quality", "resolution", "height", "width", "bitrate", "bandwidth",
    "itag", "format", "representation", "representation_id", "variant"
  ]);
  try {
    const parsed = new URL(rawUrl);
    return [...parsed.searchParams.keys()].some((key) => variantParameters.has(key.toLowerCase()));
  } catch {
    return false;
  }
}

function candidateIdentityKey(item) {
  const resourceKey = candidateDedupKey(item.url);
  // HLS master rows are containers for their quality variants. Their identity
  // is the master playlist URL, not whichever quality happened to be preferred
  // by this scan; the preferred quality can change when a child probe fails.
  if (item && item.mediaKind === "hls" && Array.isArray(item.variants)) return resourceKey;
  // An explicit quality/representation URL parameter is already authoritative.
  // Metadata must not split that URL or let a contradictory probe replace it.
  if (candidateUrlHasVariantParameter(item.url)) return resourceKey;
  const facts = candidateVariantFacts(item);
  if (!facts.representationId && !facts.width && !facts.height && !facts.bandwidth) return resourceKey;
  // Metadata-derived representation facts distinguish streams that reuse one
  // URL. Missing facts are deliberately not part of the identity so a later
  // enrichment can still be matched to its earlier unresolved observation.
  return resourceKey + "|representation:" +
    [facts.representationId, facts.width, facts.height, facts.bandwidth].join(":");
}

function candidateVariantsCompatible(left, right) {
  if (!left || !right) return false;
  const leftHlsGroup = left.mediaKind === "hls" && Array.isArray(left.variants);
  const rightHlsGroup = right.mediaKind === "hls" && Array.isArray(right.variants);
  // A master-playlist group is one stable resource. Its quality options are
  // merged as a collection below, never compared using the selected quality.
  if (leftHlsGroup || rightHlsGroup) {
    const other = leftHlsGroup ? right : left;
    return leftHlsGroup && rightHlsGroup || other.kind === "HLS playlist";
  }
  const a = candidateVariantFacts(left);
  const b = candidateVariantFacts(right);
  if (a.representationId && b.representationId && a.representationId !== b.representationId) return false;
  if (a.width && b.width && a.width !== b.width) return false;
  if (a.height && b.height && a.height !== b.height) return false;
  if (a.bandwidth && b.bandwidth && a.bandwidth !== b.bandwidth) return false;
  return true;
}

function mergeCandidateVariants(existing, incoming) {
  const merged = new Map();
  for (const variant of [...(Array.isArray(existing) ? existing : []),
    ...(Array.isArray(incoming) ? incoming : [])]) {
    if (!variant || typeof variant.url !== "string") continue;
    const key = candidateDedupKey(variant.url);
    const previous = merged.get(key);
    if (!previous) {
      merged.set(key, {...variant});
      continue;
    }
    const next = {...previous, ...variant};
    for (const field of ["height", "bandwidth", "audioUrl", "label"]) {
      if (variant[field] === null || variant[field] === undefined || variant[field] === "") {
        next[field] = previous[field];
      }
    }
    merged.set(key, next);
  }
  return [...merged.values()].sort((a, b) =>
    (Number(b.height) || 0) - (Number(a.height) || 0) ||
    (Number(b.bandwidth) || 0) - (Number(a.bandwidth) || 0));
}function candidateKindsCompatible(left, right) {
  const category = (kind) => {
    const value = String(kind || "");
    if (/subtitle/i.test(value)) return "subtitle";
    if (/audio/i.test(value)) return "audio";
    if (/video|preview clip|hls playlist|dash manifest/i.test(value)) return "video";
    return "generic";
  };
  const a = category(left);
  const b = category(right);
  return a === "generic" || b === "generic" || a === b;
}

function candidateKindScore(kind) {
  const value = String(kind || "");
  if (value === "HLS playlist" || value === "DASH manifest") return 100;
  if (value === "Preview clip" || /Video/.test(value)) return 90;
  if (/Audio|Subtitle/.test(value)) return 80;
  if (/Image|Document|Archive|Font/.test(value)) return 70;
  if (value === "Downloadable file" || value === "Web page") return 10;
  return 40;
}

async function fetchMediaResource(url, options = {}) {
  const request = {...options, redirect: "follow"};
  // Public CDNs commonly return Access-Control-Allow-Origin: *. Such
  // responses cannot be read with credentials: "include", even when the
  // media URL itself carries a valid signed token. Try the public request
  // first, then retry with cookies only when the server requires them.
  try {
    const response = await fetch(url, {...request, credentials: "omit"});
    if (response.status !== 401 && response.status !== 403) return response;
  } catch (error) {
    try {
      return await fetch(url, {...request, credentials: "include"});
    } catch {
      throw error;
    }
  }
  return fetch(url, {...request, credentials: "include"});
}

async function fetchManifestText(url) {
  const response = await fetchMediaResource(url);
  if (!response.ok) throw new Error("Manifest request failed");
  const text = await response.text();
  if (text.length > 1024 * 1024) throw new Error("Manifest is too large");
  return {url: response.url || url, text};
}

function safeHlsReferrer(rawUrl, sourcePageUrl = pageMeta.pageUrl) {
  try {
    const page = new URL(sourcePageUrl);
    const target = new URL(rawUrl);
    if (!/^https?:$/.test(page.protocol) || !/^https?:$/.test(target.protocol) ||
        page.username || page.password || target.username || target.password) return "no-referrer";
    if (page.protocol === "https:" && target.protocol === "http:") return "no-referrer";
    if (page.origin === target.origin && page.pathname === target.pathname) return "no-referrer";
    page.search = "";
    page.hash = "";
    return page.href;
  } catch {
    return "no-referrer";
  }
}

async function fetchHlsManifestText(rawUrl, sourcePageUrl = pageMeta.pageUrl) {
  if (!isSafeProbeUrl(rawUrl)) throw new Error("Unsafe HLS playlist host");
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 6000);
  try {
    const referrer = safeHlsReferrer(rawUrl, sourcePageUrl);
    const response = await fetch(rawUrl, {
      method: "GET", credentials: "omit", redirect: "error", cache: "no-store",
      referrer,
      referrerPolicy: referrer === "no-referrer" ? "no-referrer" : "unsafe-url",
      headers: {Accept: "application/vnd.apple.mpegurl, application/x-mpegURL, text/plain"},
      signal: controller.signal
    });
    const finalUrl = response.url || rawUrl;
    if (!isSafeProbeUrl(finalUrl)) throw new Error("HLS redirect target is not a public host");
    if (!response.ok) throw new Error("HLS playlist request failed");
    const declared = Number(response.headers && response.headers.get("content-length"));
    if (Number.isFinite(declared) && declared > 1024 * 1024) throw new Error("HLS playlist is too large");
    let text = "";
    if (response.body && typeof response.body.getReader === "function") {
      const reader = response.body.getReader();
      const chunks = [];
      let total = 0;
      while (true) {
        const part = await reader.read();
        if (part.done) break;
        total += part.value.byteLength;
        if (total > 1024 * 1024) {
          await reader.cancel();
          throw new Error("HLS playlist is too large");
        }
        chunks.push(part.value);
      }
      const bytes = new Uint8Array(total);
      let offset = 0;
      for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength; }
      text = new TextDecoder("utf-8").decode(bytes);
    } else {
      text = await response.text();
      if (new TextEncoder().encode(text).byteLength > 1024 * 1024) throw new Error("HLS playlist is too large");
    }
    return {url: finalUrl, text};
  } finally {
    clearTimeout(timeout);
  }
}
function parseHlsAttributes(value) {
  const attrs = {};
  for (const match of value.matchAll(/([A-Z0-9-]+)=("(?:[^"\\]|\\.)*"|[^,]*)/g)) attrs[match[1]] = match[2].replace(/^"|"$/g, "");
  return attrs;
}
function inferSubtitleFormat(url, mimeType = "") {
  const mime = String(mimeType || "").split(";", 1)[0].trim().toLowerCase();
  const mimeFormats = {
    "text/vtt": "vtt", "application/webvtt": "vtt",
    "application/x-subrip": "srt", "application/srt": "srt", "text/srt": "srt",
    "text/x-ssa": "ssa", "text/x-ass": "ass", "application/x-ass": "ass",
    "application/ttml+xml": "ttml", "application/ttaf+xml": "dfxp"
  };
  if (mimeFormats[mime]) return mimeFormats[mime];
  try {
    const suffix = new URL(url).pathname.toLowerCase().match(/\.([a-z0-9]+)$/)?.[1] || "";
    if (["vtt", "webvtt", "srt", "ass", "ssa", "ttml", "dfxp"].includes(suffix)) {
      return suffix === "webvtt" ? "vtt" : suffix;
    }
  } catch {}
  return "vtt";
}
function buildPlayerHlsMasterText(playerGroup) {
  if (!playerGroup || !Array.isArray(playerGroup.levels)) return "";
  const quote = value => '"' + String(value || "").replace(/["\\\\]/g, "").slice(0, 256) + '"';
  const lines = ["#EXTM3U", "#EXT-X-VERSION:6"];
  const emitted = new Set();
  const tracks = [
    ...(Array.isArray(playerGroup.audio) ? playerGroup.audio.map(track => ({...track, kind:"audio"})) : []),
    ...(Array.isArray(playerGroup.subtitles) ? playerGroup.subtitles.map(track => ({...track, kind:"subtitles"})) : [])
  ].filter(track => typeof track.url === "string" && track.groupId);
  const emitTrack = track => {
    const key = track.kind + "|" + track.groupId + "|" + track.url;
    if (emitted.has(key)) return;
    emitted.add(key);
    const attrs = ["TYPE=" + (track.kind === "audio" ? "AUDIO" : "SUBTITLES"),
      "GROUP-ID=" + quote(track.groupId),
      "NAME=" + quote(track.label || track.language || (track.kind === "audio" ? "Audio" : "Subtitles")),
      "DEFAULT=" + (track.isDefault ? "YES" : "NO"),
      "AUTOSELECT=" + (track.autoSelect ? "YES" : "NO")];
    if (track.language) attrs.push("LANGUAGE=" + quote(track.language));
    if (track.kind === "audio" && track.channels) attrs.push("CHANNELS=" + quote(track.channels));
    if (track.url) attrs.push("URI=" + quote(track.url));
    lines.push("#EXT-X-MEDIA:" + attrs.join(","));
  };
  for (const level of playerGroup.levels.slice(0, 64)) {
    if (!level || !Array.isArray(level.urls) || !level.urls.length) continue;
    const audioGroups = String(level.audioGroupId || "").split(",").filter(Boolean);
    const subtitleGroups = String(level.subtitleGroupId || "").split(",").filter(Boolean);
    const audio = tracks.filter(track => track.kind === "audio" && audioGroups.includes(track.groupId));
    const subtitles = tracks.filter(track => track.kind === "subtitles" && subtitleGroups.includes(track.groupId));
    audio.forEach(emitTrack);
    subtitles.forEach(emitTrack);
    const attrs = ["BANDWIDTH=" + Math.max(1, Math.round(Number(level.bandwidth) || 1))];
    if (Number(level.averageBandwidth) > 0) attrs.push("AVERAGE-BANDWIDTH=" + Math.max(1, Math.round(Number(level.averageBandwidth))));
    if (level.width > 0 && level.height > 0) attrs.push("RESOLUTION=" + Math.round(level.width) + "x" + Math.round(level.height));
    if (level.codecs) attrs.push("CODECS=" + quote(level.codecs));
    if (level.frameRate > 0) attrs.push("FRAME-RATE=" + Number(level.frameRate).toFixed(3));
    if (audio.length) attrs.push("AUDIO=" + quote(audioGroups.find(group => audio.some(track => track.groupId === group)) || audio[0].groupId));
    if (subtitles.length) attrs.push("SUBTITLES=" + quote(subtitleGroups.find(group => subtitles.some(track => track.groupId === group)) || subtitles[0].groupId));
    lines.push("#EXT-X-STREAM-INF:" + attrs.join(","));
    lines.push(level.urls[0]);
  }
  return lines.length > 2 ? lines.join("\n") + "\n" : "";
}

function isHlsAudioOnlyVariant(attrs) {
  if (typeof attrs?.RESOLUTION === "string" && attrs.RESOLUTION.trim()) return false;
  const codecs = String(attrs?.CODECS || "").toLowerCase();
  if (!codecs) return false;
  const hasVideoCodec = /(?:^|[,\s])(?:avc1|avc3|hvc1|hev1|hev2|dvh1|dvhe|vp0?8|vp0?9|av01|theora)(?:[.\s,]|$)/i.test(codecs);
  const hasAudioCodec = /(?:^|[,\s])(?:mp4a|ac-3|ec-3|ac-4|opus|vorbis|flac|mp3|alac|dts)(?:[.\s,]|$)/i.test(codecs);
  return hasAudioCodec && !hasVideoCodec;
}

async function expandHlsManifest(url, sourceItem, result = null) {
  const playlist = result || await fetchHlsManifestText(url, sourceItem?.sourcePage || pageMeta.pageUrl);
  if (!playlist.text.trimStart().startsWith("#EXTM3U")) return [];
  const variants = [];
  const renditions = [];
  let pending = null;
  for (const line of playlist.text.split(/\r?\n/).map(value => value.trim())) {
    if (line.startsWith("#EXT-X-STREAM-INF:")) {
      pending = parseHlsAttributes(line.slice(line.indexOf(":") + 1));
    } else if (line.startsWith("#EXT-X-MEDIA:")) {
      const attrs = parseHlsAttributes(line.slice(line.indexOf(":") + 1));
      const kind = (attrs.TYPE || "").toLowerCase();
      if (kind === "audio" || kind === "subtitles") {
        const rawUri = String(attrs.URI || "").trim();
        if (kind === "subtitles" && !rawUri) continue;
        renditions.push({
          kind, name: attrs.NAME || "", language: attrs.LANGUAGE || attrs["ASSOC-LANGUAGE"] || "",
          group: attrs["GROUP-ID"] || "", isDefault: attrs.DEFAULT === "YES",
          autoSelect: attrs.AUTOSELECT === "YES", inBand: kind === "audio" && !rawUri,
          url: rawUri ? new URL(rawUri, playlist.url).href : ""
        });
      }
    } else if (line && !line.startsWith("#") && pending) {
      const resolution = (pending.RESOLUTION || "").split("x");
      const width = Number(resolution[0]) || null;
      const height = Number(resolution[1]) || null;
      const audioOnly = isHlsAudioOnlyVariant(pending);
      variants.push({
        url: new URL(line, playlist.url).href, width, height,
        bandwidth: Number(pending.BANDWIDTH || pending["AVERAGE-BANDWIDTH"]) || 0,
        averageBandwidth: Number(pending["AVERAGE-BANDWIDTH"]) || 0,
        audioGroup: pending.AUDIO || "", subtitleGroup: pending.SUBTITLES || "",
        videoGroup: pending.VIDEO || "", frameRate: Number(pending["FRAME-RATE"]) || null,
        audioUrl: null, codecs: String(pending.CODECS || ""), audioOnly,
        label: height ? height + "p" : audioOnly ? "Audio-only stream" : "Variant " + (variants.length + 1)
      });
      pending = null;
    }
  }
  // EXT-X-MEDIA may appear before or after EXT-X-STREAM-INF entries.
  for (const variant of variants) {
    const audioTracks = renditions.filter(track =>
      track.kind === "audio" && track.group === variant.audioGroup);
    variant.audioChoices = audioTracks.map(track => ({
      url: track.url || "",
      label: track.inBand
        ? "Embedded audio · " + (track.name || track.language || "Default")
        : track.name || track.language || "Audio",
      language: track.language || "",
      inBand: track.inBand === true,
      isDefault: track.isDefault === true,
      autoSelect: track.autoSelect === true
    }));
    const audioTrack = audioTracks.find(track => track.isDefault) ||
      audioTracks.find(track => track.autoSelect) || audioTracks[0];
    variant.audioUrl = audioTrack?.url || null;
    variant.audioLabel = audioTrack?.inBand
      ? "Embedded audio · " + (audioTrack.name || audioTrack.language || "Default")
      : audioTrack ? (audioTrack.name || audioTrack.language || "Audio") : "";
  }
  const output = [];
  const videoVariants = variants.filter(variant => variant.audioOnly !== true);
  const audioOnlyVariants = variants.filter(variant => variant.audioOnly === true);
  for (const variant of audioOnlyVariants) {
    const selectedAudio = variant.audioChoices.find(track => track.isDefault) ||
      variant.audioChoices.find(track => track.autoSelect) || variant.audioChoices[0] || null;
    output.push({
      url: variant.url, kind: "Audio file", priority: 3, observed: sourceItem.observed,
      filename: "", size: null, estimatedSize: false, duration: null,
      format: "m4a", mediaKind: "hls", audioOnly: true,
      audioUrl: variant.audioUrl, audioChoices: variant.audioChoices,
      audioLabel: selectedAudio?.inBand
        ? "Embedded audio · " + (selectedAudio.name || selectedAudio.language || "Default")
        : selectedAudio ? (selectedAudio.name || selectedAudio.language || "Audio") : "",
      language: selectedAudio?.language || "",
      bandwidth: variant.bandwidth, codecs: variant.codecs,
      label: "Audio-only HLS" + (selectedAudio?.language ? " · " + selectedAudio.language : "")
    });
  }
  if (videoVariants.length) {
    const preferred = [...videoVariants].sort((left, right) =>
      (Number(right.height) || 0) - (Number(left.height) || 0) ||
      right.bandwidth - left.bandwidth)[0];
    output.push({
      url, kind: "Video file", priority: 2, observed: sourceItem.observed,
      filename: "", format: "mp4", mediaKind: "hls", variants: videoVariants,
      height: preferred.height, bandwidth: preferred.bandwidth, label: preferred.label,
      audioUrl: preferred.audioUrl, audioLabel: preferred.audioLabel || "", duration: pageMeta.videoUrl &&
        candidateDedupKey(pageMeta.videoUrl) === candidateDedupKey(url) ? pageMeta.duration : null,
      thumbnail: pageMeta.videoUrl &&
        candidateDedupKey(pageMeta.videoUrl) === candidateDedupKey(url) ? pageMeta.thumbnail : ""
    });
  } else if (!audioOnlyVariants.length) {
    const duration = playlist.text.split(/\r?\n/).reduce((total, line) => {
      if (!line.startsWith("#EXTINF:")) return total;
      const seconds = Number.parseFloat(line.slice(8).split(",", 1)[0]);
      return total + (Number.isFinite(seconds) && seconds > 0 ? seconds : 0);
    }, 0);
    output.push({
      url, kind: "Video file", priority: 2, observed: sourceItem.observed,
      filename: "", format: "mp4", mediaKind: "hls",
      variants: [{url: playlist.url, height: null, bandwidth: 0, audioUrl: null, label: "Original"}],
      duration: duration || null, label: "HLS stream"
    });
  }
  for (const track of renditions) {
    if (track.kind === "audio" && !track.url) continue;
    const language = track.language || track.name;
    output.push({
      url: track.url, kind: track.kind === "audio" ? "Audio file" : "Subtitle file",
      priority: track.kind === "audio" ? 3 : 1, observed: sourceItem.observed,
      filename: "", size: null, estimatedSize: false, duration: null, language,
      format: track.kind === "audio" ? "m4a" : inferSubtitleFormat(track.url),
      mediaKind: track.kind === "audio" ? "hls" : null,
      label: (track.kind === "audio" ? "Audio · " : "Subtitle · ") + (language || "Unknown language")
    });
  }
  return output;
}

function splitHlsVariantRows(rows) {
  const output = [];
  for (const row of Array.isArray(rows) ? rows : []) {
    if (!row || row.mediaKind !== "hls" || !Array.isArray(row.variants) || !row.variants.length) {
      output.push(row);
      continue;
    }
    for (const variant of row.variants) {
      if (!variant || typeof variant.url !== "string" || !variant.url) continue;
      output.push({
        ...row, url: variant.url, observedUrl: row.observedUrl || row.url,
        variants: undefined, width: Number(variant.width) || row.width || null,
        height: Number(variant.height) || row.height || null,
        bandwidth: Number(variant.bandwidth) || 0,
        averageBandwidth: Number(variant.averageBandwidth) || 0,
        audioUrl: variant.audioUrl || null,
        audioChoices: Array.isArray(variant.audioChoices) ? variant.audioChoices : [],
        audioLabel: variant.audioLabel || row.audioLabel || "",
        label: variant.label || (variant.height ? String(variant.height) + "p" : "HLS stream"),
        representationId: variant.representationId || row.representationId || null
      });
    }
  }
  return output;
}

function markExpandedHlsVariantUrlsAsGrouped(variants, hiddenUrls) {
  for (const variant of Array.isArray(variants) ? variants : []) {
    if (variant && typeof variant.url === "string") hiddenUrls.add(candidateDedupKey(variant.url));
  }
}

function hideHlsChildUrl(url, hiddenUrls) {
  if (typeof url === "string" && url) hiddenUrls.add(candidateDedupKey(url));
}

async function expandHlsVariantTree(variants, sourceItem, state, depth = 0) {
  const flattened = [];
  for (const variant of variants) {
    if (state.remaining <= 0 || depth >= 4 || state.visited.has(variant.url)) {
      flattened.push(variant);
      continue;
    }
    state.visited.add(variant.url);
    state.remaining -= 1;
    let result = state.results.get(variant.url);
    if (!result) {
      try {
        result = await fetchHlsManifestText(variant.url, sourceItem?.sourcePage || pageMeta.pageUrl);
        state.results.set(variant.url, result);
      } catch {
        flattened.push(variant);
        continue;
      }
    }
    if (!result.text.trimStart().startsWith("#EXTM3U")) {
      flattened.push(variant);
      continue;
    }
    if (result.text.includes("#EXT-X-STREAM-INF:")) {
      const nestedRows = await expandHlsManifest(variant.url, sourceItem, result);
      const nestedGroup = nestedRows.find(row =>
        Array.isArray(row.variants) && row.variants.length > 0);
      if (!nestedGroup) {
        const auxiliaryRows = nestedRows.filter(row =>
          row.kind === "Audio file" || row.kind === "Subtitle file");
        if (auxiliaryRows.length) {
          state.renditionRows.push(...auxiliaryRows);
          hideHlsChildUrl(variant.url, state.hiddenChildren);
          hideHlsChildUrl(result.url, state.hiddenChildren);
          continue;
        }
        flattened.push(variant);
        continue;
      }
      const nestedVariants = await expandHlsVariantTree(
        nestedGroup.variants, sourceItem, state, depth + 1);
      if (!nestedVariants.length) {
        flattened.push(variant);
        continue;
      }
      hideHlsChildUrl(variant.url, state.hiddenChildren);
      hideHlsChildUrl(result.url, state.hiddenChildren);
      for (const row of nestedRows) {
        if (row.kind === "Audio file" || row.kind === "Subtitle file") {
          state.renditionRows.push(row);
        }
      }
      for (const child of nestedVariants) {
        const height = Number(child.height) || Number(variant.height) || null;
        flattened.push({
          ...child,
          height,
          bandwidth: Number(child.bandwidth) || Number(variant.bandwidth) || 0,
          averageBandwidth: Number(child.averageBandwidth) || Number(variant.averageBandwidth) || 0,
          audioUrl: child.audioUrl || variant.audioUrl || null,
          audioChoices: Array.isArray(child.audioChoices) && child.audioChoices.length
            ? child.audioChoices : (variant.audioChoices || []),
          audioGroup: child.audioGroup || variant.audioGroup || "",
          subtitleGroup: child.subtitleGroup || variant.subtitleGroup || "",
          videoGroup: child.videoGroup || variant.videoGroup || "",
          codecs: child.codecs || variant.codecs || "",
          frameRate: Number(child.frameRate) || Number(variant.frameRate) || null,
          width: Number(child.width) || Number(variant.width) || null,
          label: height ? height + "p" : (variant.label || child.label || "Variant")
        });
      }
    } else {
      hideHlsChildUrl(variant.url, state.hiddenChildren);
      hideHlsChildUrl(result.url, state.hiddenChildren);
      flattened.push({...variant, url: result.url || variant.url});
    }
  }
  return flattened;
}

async function expandDashManifest(url, sourceItem) {
  const result = await fetchManifestText(url);
  const xml = new DOMParser().parseFromString(result.text, "application/xml");
  if (xml.querySelector("parsererror")) return [];
  const durationText = xml.documentElement.getAttribute("mediaPresentationDuration") || "";
  const match = durationText.match(/^PT(?:(\d+(?:\.\d+)?)H)?(?:(\d+(?:\.\d+)?)M)?(?:(\d+(?:\.\d+)?)S)?$/);
  const duration = match ? Number(match[1] || 0) * 3600 + Number(match[2] || 0) * 60 + Number(match[3] || 0) : null;
  const output = [];
  for (const rep of xml.querySelectorAll("Representation")) {
    const adaptation = rep.parentElement;
    const mime = rep.getAttribute("mimeType") || adaptation?.getAttribute("mimeType") || "";
    const isAudio = mime.startsWith("audio/");
    const isVideo = mime.startsWith("video/");
    const isText = /text|ttml|vtt/i.test(mime);
    if (!isAudio && !isVideo && !isText) continue;
    const base = rep.querySelector(":scope > BaseURL")?.textContent?.trim() || adaptation?.querySelector(":scope > BaseURL")?.textContent?.trim();
    if (!base) continue;
    const bandwidth = Number(rep.getAttribute("bandwidth")) || 0;
    const height = Number(rep.getAttribute("height")) || null;
    const size = duration && bandwidth ? Math.round(duration * bandwidth / 8) : null;
    output.push({url: new URL(base, url).href, kind: isAudio ? "Audio file" : isText ? "Subtitle file" : "Video file",
      priority: isText ? 1 : isVideo ? 2 : 3, observed: sourceItem.observed, filename: "",
      size, estimatedSize: size !== null, duration, height, bandwidth, language: adaptation?.getAttribute("lang") || "",
      format: isAudio ? "m4a" : isText ? "vtt" : "mp4",
      label: isVideo ? (height ? height + "p" : "Video") : (isAudio ? "Audio · " : "Subtitle · ") + (adaptation?.getAttribute("lang") || "Unknown language")});
  }
  return output;
}

function candidateDetailRows(url, item, pageUrl, titleText, outputFormat) {
  const parsed = new URL(url);
  const hasSize = Number.isSafeInteger(item.size) && item.size >= 0;
  const sizeText = !hasSize ? "Unavailable" : (item.estimatedSize ? "~" : "") + formatBytes(item.size);
  const sizeSource = !hasSize ? "The server did not provide a usable length" :
    item.sizeSource === "content-range" ? "Confirmed by HTTP Content-Range" :
    item.estimatedSize ? "Estimated from Content-Length or stream metadata" : "Reported by the resource";
  const rows = [
    ["Resource type", item.kind || "Unknown"],
    ["File name", downloadFilename(url, item, titleText, outputFormat)],
    ["Format", (outputFormat || item.format || parsed.pathname.split(".").pop() || "Unknown").toUpperCase()],
    ["File size", sizeText],
    ["Size information", sizeSource],
    ["Host", parsed.host],
    ["Resource URL", parsed.href],
    ["Page title", cleanPageTitle(item.sourceTitle || pageMeta.title) || "Untitled page"],
    ["Found on", item.sourcePage || pageUrl || "Current page"]
  ];
  const height = candidateHeight(item);
  if (height > 0) rows.push(["Resolution", resolutionLabel(height)]);
  const duration = formatDuration(item.duration || 0);
  if (duration) rows.push(["Duration", duration]);
  const language = item.language || item.label || "";
  if (language && (item.kind || "").includes("Subtitle")) {
    rows.push(["Language", languageLabel(String(language).split(/[-_]/, 1)[0])]);
  }
  if (item.audioLabel) rows.push(["Audio track", item.audioLabel]);
  return rows;
}

function isSafeCrawlPageUrl(raw, rootUrl) {
  let url;
  let root;
  try { url = new URL(raw, rootUrl); root = new URL(rootUrl); } catch { return null; }
  const host = url.hostname.toLowerCase();
  if (!/^https?:$/.test(url.protocol) || url.username || url.password || url.origin !== root.origin ||
      !host || host === "localhost" || host.endsWith(".localhost") || host.endsWith(".local") ||
      host.endsWith(".lan") || host.endsWith(".internal") || host.endsWith(".test") ||
      host.endsWith(".invalid") || host.endsWith(".example") || host.startsWith("[") ||
      /^\d{1,3}(?:\.\d{1,3}){3}$/.test(host)) return null;
  url.hash = "";
  return url.href;
}

async function crawlPages(rootUrl, maxDepth, maxPages, fetchPage, onProgress, signal) {
  const root = isSafeCrawlPageUrl(rootUrl, rootUrl);
  if (!root) throw new Error("Crawling is limited to public HTTP(S) pages and explicitly identified server embeds.");
  const visited = new Set([root]);
  const candidates = new Map();
  let frontier = [{url: root, depth: 0}];
  let pagesScanned = 0;
  let pagesQueued = 1;
  const pageLimit = Math.max(1, Math.min(50, Number(maxPages) || 20));
  const depthLimit = Math.max(0, Math.min(3, Number(maxDepth) || 0));
  const report = () => {
    if (typeof onProgress === "function") onProgress({pagesScanned, pagesQueued, resources: candidates.size});
  };
  report();
  while (frontier.length) {
    if (signal && signal.aborted) throw new DOMException("Crawl cancelled", "AbortError");
    const next = [];
    for (let offset = 0; offset < frontier.length; offset += 3) {
      const batch = frontier.slice(offset, offset + 3);
      const results = await Promise.all(batch.map(async (page) => {
        if (signal && signal.aborted) throw new DOMException("Crawl cancelled", "AbortError");
        try { return {page, result: await fetchPage(page.url, signal)}; }
        catch (error) {
          if (error && error.name === "AbortError") throw error;
          return {page, result: null};
        }
      }));
      for (const {page, result} of results) {
        pagesScanned++;
        if (result) {
          for (const resource of result.resources || []) {
            if (!resource || typeof resource.url !== "string") continue;
            const kind = classify(resource.url, resource.hint || "");
            if (!kind || kind === "Media segment") continue;
            const resourceKey = candidateDedupKey(resource.url);
            if (!candidates.has(resourceKey)) candidates.set(resourceKey, {
              url: resource.url, kind, priority: priorityFor(kind), observed: false,
              sourcePage: page.url, sourceTitle: result.title || ""
            });
          }
          if (page.depth < depthLimit) {
            for (const rawPage of result.pages || []) {
              if (pagesQueued >= pageLimit) break;
              // Ordinary links remain same-origin. Explicit server/embed targets
              // are validated against their own public origin before being queued.
              const serverOption = Boolean(rawPage && typeof rawPage === "object" && rawPage.serverOption === true);
              const pageUrl = serverOption ? rawPage.url : rawPage;
              const target = serverOption
                ? isSafeCrawlPageUrl(pageUrl, pageUrl)
                : isSafeCrawlPageUrl(pageUrl, page.url);
              if (!target || visited.has(target)) continue;
              visited.add(target);
              next.push({url: target, depth: page.depth + 1});
              pagesQueued++;
            }
          }
        }
        report();
      }
    }
    frontier = next;
  }
  return {candidates: [...candidates.values()], pagesScanned, pagesQueued};
}

async function fetchCrawlPage(pageUrl, outerSignal) {
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (outerSignal) {
    if (outerSignal.aborted) controller.abort();
    else outerSignal.addEventListener("abort", abort, {once: true});
  }
  const timeoutId = setTimeout(() => controller.abort(), 8000);
  try {
    const response = await fetch(pageUrl, {
      method: "GET", credentials: "omit", redirect: "error", cache: "no-store",
      headers: {Accept: "text/html,application/xhtml+xml"},
      signal: controller.signal
    });
    const finalUrl = new URL(response.url || pageUrl);
    if (!response.ok || finalUrl.origin !== new URL(pageUrl).origin) return null;
    const type = (response.headers.get("content-type") || "").toLowerCase();
    if (type && !type.includes("text/html") && !type.includes("application/xhtml+xml")) return null;
    const declared = Number(response.headers.get("content-length"));
    if (Number.isFinite(declared) && declared > 2 * 1024 * 1024) return null;
    let html = "";
    if (response.body && typeof response.body.getReader === "function") {
      const reader = response.body.getReader();
      const chunks = [];
      let total = 0;
      while (true) {
        const part = await reader.read();
        if (part.done) break;
        total += part.value.byteLength;
        if (total > 2 * 1024 * 1024) {
          await reader.cancel();
          return null;
        }
        chunks.push(part.value);
      }
      const bytes = new Uint8Array(total);
      let offset = 0;
      for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength; }
      html = new TextDecoder("utf-8").decode(bytes);
    } else {
      html = await response.text();
      if (new TextEncoder().encode(html).byteLength > 2 * 1024 * 1024) return null;
    }
    return parseCrawlHtml(html, finalUrl.href);
  } catch (error) {
    // A per-page timeout should skip that page; only an explicit user abort
    // should cancel the entire crawl.
    if (controller.signal.aborted && !(outerSignal && outerSignal.aborted)) return null;
    throw error;
  } finally {
    clearTimeout(timeoutId);
    if (outerSignal) outerSignal.removeEventListener("abort", abort);
  }
}

function parseCrawlHtml(html, pageUrl) {
  const doc = new DOMParser().parseFromString(html, "text/html");
  const page = new URL(pageUrl);
  let base = page;
  try {
    const rawBase = doc.querySelector("base[href]")?.getAttribute("href");
    if (rawBase) {
      const candidate = new URL(rawBase, page);
      if (candidate.origin === page.origin) base = candidate;
    }
  } catch { /* Ignore invalid or cross-origin base elements. */ }
  const resources = [];
  const pages = [];
  const seenResources = new Set();
  const seenPages = new Set();
  const addResource = (raw, hint = "") => {
    if (!raw || resources.length >= 1000) return;
    try {
      const url = new URL(String(raw).trim(), base);
      const host = url.hostname.toLowerCase();
      if (!/^https?:$/.test(url.protocol) || url.username || url.password ||
          host === "localhost" || host.endsWith(".localhost") || host.endsWith(".local") ||
          host.endsWith(".lan") || host.endsWith(".internal") || host.endsWith(".test") ||
          host.endsWith(".invalid") || host.endsWith(".example") || host.startsWith("[") ||
          /^\d{1,3}(?:\.\d{1,3}){3}$/.test(host) || seenResources.has(url.href)) return;
      seenResources.add(url.href);
      resources.push({url: url.href, hint});
    } catch { /* Ignore malformed resource references. */ }
  };
  const addPage = (raw, serverOption = false) => {
    let target = isSafeCrawlPageUrl(raw, page.href);
    if (!target && serverOption) {
      try {
        const candidate = new URL(raw, page.href);
        // Cross-origin traversal is allowed only for explicit server/embed targets.
        // Follow-up links from that target remain restricted to its own origin.
        target = isSafeCrawlPageUrl(candidate.href, candidate.href);
      } catch { /* Ignore malformed server targets. */ }
    }
    if (target && !seenPages.has(target)) {
      seenPages.add(target);
      pages.push(serverOption ? {url: target, serverOption: true} : target);
    }
  };
  const addSrcset = (raw, hint) => {
    if (raw) for (const part of raw.split(",")) addResource(part.trim().split(/\s+/)[0], hint);
  };
  const nodes = doc.querySelectorAll("a[href], area[href], img, video, audio, source, track[src], iframe[src], frame[src], embed[src], object[data], link[href], meta[content], [style*='url(']");
  for (const element of nodes) {
    const tag = (element.tagName || "").toLowerCase();
    if (tag === "a" || tag === "area") {
      const href = element.getAttribute("href");
      const hint = element.hasAttribute("download") ? "download" : "";
      let kind = null;
      try { if (href) kind = classify(new URL(href, base).href, hint); } catch { /* Ignore malformed links. */ }
      if (kind) addResource(href, hint); else addPage(href);
    } else if (tag === "img") {
      for (const attr of ["src", "data-src", "data-original", "data-lazy-src"]) addResource(element.getAttribute(attr), "image");
      addSrcset(element.getAttribute("srcset"), "image");
      addSrcset(element.getAttribute("data-srcset"), "image");
    } else if (tag === "video" || tag === "audio") {
      addResource(element.getAttribute("src"), tag);
      if (tag === "video") addResource(element.getAttribute("poster"), "image");
    } else if (tag === "source") {
      const mime = (element.getAttribute("type") || "").toLowerCase();
      const hint = mime.startsWith("image/") ? "image" : mime.startsWith("audio/") ? "audio" : mime.startsWith("video/") ? "video" : "";
      addResource(element.getAttribute("src"), hint);
      addSrcset(element.getAttribute("srcset"), hint);
    } else if (tag === "track") addResource(element.getAttribute("src"), "subtitle");
    else if (tag === "iframe" || tag === "frame") {
      const frameSrc = element.getAttribute("src") || "";
      const frameMarker = [
        element.getAttribute("id"), element.getAttribute("class"),
        element.getAttribute("title"), element.getAttribute("name"),
        element.getAttribute("aria-label")
      ].filter(Boolean).join(" ");
      const serverFrame = /(?:server|mirror|embed|player|video|stream)/i.test(frameMarker) ||
        /\/(?:embed|player|video|stream|server|mirror)(?:\/|$)/i.test(frameSrc);
      addPage(frameSrc, serverFrame);
      for (const name of ["data-server-url", "data-embed-url", "data-iframe-url", "data-src", "data-url"]) {
        const value = element.getAttribute(name);
        if (value) addPage(value, true);
      }
    }
    else if (tag === "embed") addResource(element.getAttribute("src"), "download");
    else if (tag === "object") addResource(element.getAttribute("data"), "download");
    else if (tag === "link") {
      const rel = (element.getAttribute("rel") || "").toLowerCase();
      if (/icon|preload|attachment/.test(rel)) addResource(element.getAttribute("href"), /icon/.test(rel) ? "image" : "");
    } else if (tag === "meta") {
      const key = (element.getAttribute("property") || element.getAttribute("name") || "").toLowerCase();
      if (/^(og:image|twitter:image)$/.test(key)) addResource(element.getAttribute("content"), "image");
      else if (/^(og:video|twitter:player:stream)$/.test(key)) addResource(element.getAttribute("content"), "video");
      else if (/^og:audio$/.test(key)) addResource(element.getAttribute("content"), "audio");
    }
    const style = element.getAttribute("style") || "";
    for (const match of style.matchAll(/url\(\s*['"]?([^'")]+)['"]?\s*\)/g)) addResource(match[1], "image");
  }
  // Read server/mirror controls without clicking them. Alternate embed URLs are
  // commonly stored on buttons or tabs instead of ordinary links or iframe src.
  const serverNodes = doc.querySelectorAll(
    'a[href], area[href], button, [role="button"], [role="tab"], [data-server], [data-server-id], [data-server-url], [data-embed], [data-embed-url], [data-iframe-url], [data-player]'
  );
  let inspectedServerNodes = 0;
  for (const element of serverNodes) {
    if (++inspectedServerNodes > 300) break;
    const marker = [
      element.getAttribute("id"), element.getAttribute("class"),
      element.getAttribute("name"), element.getAttribute("title"),
      element.getAttribute("aria-label"), element.getAttribute("data-server"),
      element.getAttribute("data-server-id"), element.getAttribute("data-player"),
      element.textContent
    ].filter(Boolean).join(" ").slice(0, 1200);
    if (!/(?:server|mirror|embed|player|source|host|stream)/i.test(marker)) continue;
    for (const name of [
      "data-server-url", "data-embed-url", "data-iframe-url",
      "data-player-url", "data-url", "data-src", "data-link", "href"
    ]) {
      const value = element.getAttribute(name);
      if (value) addPage(value, true);
    }
    const handler = element.getAttribute("onclick") || "";
    const quotedUrl = /["']([^"']{1,2048})["']/g;
    for (const match of handler.matchAll(quotedUrl)) {
      const value = match[1]?.trim();
      if (value && (/^(?:https?:)?\/\//i.test(value) || value.startsWith("/"))) addPage(value, true);
    }
  }
  // Player configs sometimes keep server URLs only in inline JSON/JavaScript,
  // without a media-file extension. Inspect a bounded amount of script text and
  // admit only URLs near server/player/embed configuration keys.
  let scriptBudget = 1024 * 1024;
  let scriptTargets = 0;
  for (const script of doc.querySelectorAll("script:not([src])")) {
    if (scriptBudget <= 0 || scriptTargets >= 100) break;
    let text = script.textContent || "";
    if (!text) continue;
    if (text.length > scriptBudget) text = text.slice(0, scriptBudget);
    scriptBudget -= text.length;
    text = text.replaceAll("\\/", "/").replaceAll("\\u002f", "/");
    const quotedUrls = /["']([^"']{1,2048})["']/g;
    for (const match of text.matchAll(quotedUrls)) {
      const value = match[1]?.trim();
      if (!value || !(value.startsWith("/") || /^https?:/i.test(value))) continue;
      const before = text.slice(Math.max(0, match.index - 180), match.index);
      if (!/(?:server|mirror|embed|player|iframe|sources?)/i.test(before)) continue;
      addPage(value, true);
      scriptTargets++;
      if (scriptTargets >= 100) break;
    }
  }
  return {title: doc.title || "", resources, pages};
}

function addCandidate(url, item, tabId, pageUrl = "") {
  const resourceKey = candidateIdentityKey({...item, url});
  // Keep one row per stable representation, even after metadata enrichment.
  if (renderedCandidateUrls.has(resourceKey)) return;
  const observedUrl = item.observedUrl || url;
  item.observedUrl = observedUrl;
  const variants = Array.isArray(item.variants) ? item.variants : [];
  let selectedVariant = variants.length
    ? [...variants].sort((left, right) => (Number(right.height) || 0) - (Number(left.height) || 0) ||
      (Number(right.bandwidth) || 0) - (Number(left.bandwidth) || 0))[0] : null;
  let activeUrl = selectedVariant ? selectedVariant.url : url;
  let activeAudioUrl = selectedVariant ? selectedVariant.audioUrl : item.audioUrl || null;
  const audioChoices = selectedVariant && Array.isArray(selectedVariant.audioChoices)
    ? selectedVariant.audioChoices : Array.isArray(item.audioChoices) ? item.audioChoices : [];
  const node = document.createElement("li");
  node.className = "candidate card";
  node.dataset.foundOrder = String(candidateFoundSequence++);
  node.dataset.added = "false";
  const parsed = new URL(url);
  const isManifest = item.kind === "HLS playlist" || item.kind === "DASH manifest";
  const isPreview = item.kind === "Preview clip";
  const isVideoCandidate = isManifest || item.kind.includes("Video") || item.kind.includes("Media segment") || isPreview;
  let titleText = displayTitle(url, item.kind, item.filename, item.language || "");
  if (item.kind.includes("Audio")) titleText = item.label || titleText;
  if (item.kind.includes("Subtitle")) titleText = item.label || titleText;
  if (isPreview && !/preview|trailer|teaser|sample/i.test(titleText)) titleText = "Preview · " + titleText;
  let outputFormat = item.format || (item.kind.includes("Subtitle") ? inferSubtitleFormat(url, item.mimeType) :
    isVideoCandidate ? "mp4" : item.kind.includes("Audio") ? "m4a" : null);
  const chipText = item.kind.includes("Subtitle") ? outputFormat.toUpperCase() :
    item.format ? item.format.toUpperCase() : formatChip(url, item.kind);
  let nameEntry = null;

  const body = document.createElement("div");
  body.className = "candidate-body";
  const title = document.createElement("div");
  title.className = "title";
  title.textContent = titleText;
  title.setAttribute("title", titleText);

  const meta = document.createElement("div");
  meta.className = "meta";
  const chip = document.createElement("span");
  chip.className = "format-chip";
  chip.textContent = chipText;
  meta.append(chip);
  const parsedHeight = candidateHeight(item) || null;
  const qualityText = isVideoCandidate && item.kind !== "HLS playlist" && item.kind !== "DASH manifest"
    ? (parsedHeight ? resolutionLabel(parsedHeight) : (item.label || "")) : "";
  if (qualityText) {
    const quality = document.createElement("span");
    quality.className = "quality-chip";
    quality.textContent = qualityText;
    meta.append(quality);
  }

  const display = document.createElement("div");
  display.className = "url";
  const sizeLabel = Number.isSafeInteger(item.size) && item.size >= 0
    ? (item.estimatedSize ? "~" : "") + formatBytes(item.size)
    : "Unknown size";
  if (item.kind && (item.kind.includes("Video") || item.kind.includes("Audio") || item.kind.includes("HLS"))) {
    console.info("[MediaGrab size-debug] rendered candidate", {
      host: parsed.host, path: parsed.pathname, kind: item.kind, mediaKind: item.mediaKind || null,
      size: item.size ?? null, estimatedSize: Boolean(item.estimatedSize),
      sizeSource: item.sizeSource || null
    });
  }
  const languageText = item.kind.includes("Subtitle")
    ? (item.language ? languageLabel(item.language.split(/[-_]/, 1)[0]) : (item.label || "")) : "";
  const durationLabel = formatDuration(item.duration || 0);
  display.textContent = [languageText, sizeLabel, durationLabel ? "Duration " + durationLabel : ""].filter(Boolean).join(" · ");

  function makeAction(type, label, doneLabel, className) {
    const button = document.createElement("button");
    button.className = className;
    button.textContent = label;
    button.addEventListener("click", async () => {
      button.disabled = true;
      button.textContent = "Sending…";
      try {
        // A row can outlive the scan snapshot that created its click handler.
        // Resolve its latest merged metadata at click time before handoff.
        const metadataKey = String(tabId) + "|" + candidateIdentityKey(item);
        const findLiveItem = () => {
          const exact = candidateMetadataCache.get(metadataKey);
          if (exact) return exact;
          const compatible = [...candidateMetadataCache.entries()].filter(([key, cached]) =>
            key.startsWith(String(tabId) + "|") &&
            candidateDedupKey(cached.url) === candidateDedupKey(item.url) &&
            candidateCanMerge(cached, item));
          return compatible.length === 1 ? compatible[0][1] : item;
        };
        let liveItem = findLiveItem();
        liveItem = findLiveItem();
        const filename = downloadFilename(activeUrl, liveItem, titleText, outputFormat);
        const thumbnailData = isVideoCandidate ? await capturePageThumbnail(liveItem.thumbnail) : null;
        console.info("[MediaGrab size-debug] extension click item", {
          rawSize: liveItem.size ?? null, estimatedFlag: Boolean(liveItem.estimatedSize),
          sizeIsSafeInteger: Number.isSafeInteger(liveItem.size),
          hasAudioTrack: Boolean(activeAudioUrl)
        });
        const response = await sendNative(activeUrl, type, {
          filename, format: outputFormat, kind: liveItem.kind, media_kind: liveItem.mediaKind,
          audio_url: activeAudioUrl, thumbnailData, duration: liveItem.duration,
          width: liveItem.width, height: liveItem.height, size: liveItem.size, estimatedSize: liveItem.estimatedSize,
          sourcePage: liveItem.sourcePage
        });
        if (!response || response.ok !== true) throw new Error((response && response.error) || "MediaGrab rejected the URL");
        const reviewOnly = type === "review-url";
        if (!reviewOnly && item.observed) removeObservedCandidate(tabId, observedUrl).catch((error) => {
          console.error("MediaGrab candidate cleanup failed:", error.message);
        });
        // A successful individual handoff must also leave the bulk-selection
        // set; otherwise Hide added can conceal a still-selected resource.
        selectedCandidates.delete(activeUrl);
        const checkbox = node.querySelector(".candidate-select");
        if (checkbox) {
          checkbox.checked = false;
          checkbox.disabled = true;
        }
        node.classList.remove("selected");
        if (reviewOnly) {
          button.textContent = "Review again";
          button.disabled = false;
          node.dataset.reviewOpened = "true";
          statusNode.textContent = "Download confirmation opened in MediaGrab. Confirm or cancel there.";
        } else {
          button.textContent = doneLabel;
          node.dataset.added = "true";
        }
        updateSelectionSummary();
        applyCandidateFilter();
      } catch (error) {
        button.disabled = false;
        button.textContent = "Retry";
        statusNode.textContent = "Handoff failed. Is MediaGrab running?";
        console.error("MediaGrab handoff failed:", error.message);
      }
    });
    return button;
  }

  const actions = document.createElement("div");
  actions.className = "actions";

  const downloadGroup = document.createElement("div");
  downloadGroup.className = "download-split";
  if (!isManifest) {
    downloadGroup.append(makeAction("review-url", "Download", "Added", "download"));
  }
  actions.append(downloadGroup);
  const detailsToggle = document.createElement("button");
  detailsToggle.type = "button";
  detailsToggle.className = "review details-toggle";
  detailsToggle.textContent = "Details";
  detailsToggle.setAttribute("aria-expanded", "false");
  const detailsPanel = document.createElement("div");
  detailsPanel.className = "candidate-details";
  detailsPanel.hidden = true;
  const updateDetailsPanel = () => {
    detailsPanel.replaceChildren();
    for (const [label, value] of candidateDetailRows(activeUrl, item, pageUrl, titleText, outputFormat)) {
      const row = document.createElement("div");
      row.className = "detail-row";
      const key = document.createElement("span");
      key.className = "detail-label";
      key.textContent = label;
      const textNode = document.createElement("span");
      textNode.className = "detail-value";
      textNode.textContent = value;
      row.append(key, textNode);
      detailsPanel.append(row);
    }
  };
  detailsToggle.addEventListener("click", () => {
    const expanded = detailsToggle.getAttribute("aria-expanded") === "true";
    detailsToggle.setAttribute("aria-expanded", String(!expanded));
    detailsToggle.textContent = expanded ? "Details" : "Hide details";
    detailsPanel.hidden = expanded;
    if (!expanded) updateDetailsPanel();
  });
  actions.append(detailsToggle);

  if ((isVideoCandidate || item.audioOnly === true) && audioChoices.length > 1) {
    const audioLabel = document.createElement("label");
    audioLabel.className = "audio-track-select-wrap";
    audioLabel.textContent = "Audio ";
    const audioSelect = document.createElement("select");
    audioSelect.className = "audio-track-select";
    audioSelect.setAttribute("aria-label", "Audio language");
    for (const choice of audioChoices) {
      if (!choice || typeof choice.url !== "string") continue;
      const option = document.createElement("option");
      option.value = choice.url || "";
      option.textContent = choice.label || choice.language || "Audio";
      option.selected = (choice.url || null) === activeAudioUrl;
      audioSelect.append(option);
    }
    audioSelect.addEventListener("change", () => {
      activeAudioUrl = audioSelect.value || null;
      item.audioUrl = activeAudioUrl;
      if (selectedVariant) selectedVariant.audioUrl = activeAudioUrl;
    });
    audioLabel.append(audioSelect);
    actions.append(audioLabel);
  }

  if (isVideoCandidate || item.kind.includes("Audio") || item.kind.includes("Subtitle")) {
    const thumb = document.createElement("div");
    thumb.className = "thumb";
    if (isVideoCandidate && item.thumbnail) {
      const image = document.createElement("img");
      image.src = item.thumbnail;
      image.alt = "";
      image.loading = "lazy";
      image.referrerPolicy = "no-referrer";
      image.addEventListener("error", () => {
        image.remove();
        thumb.textContent = item.kind.includes("Video") ? "▶" : "♪";
      }, {once: true});
      thumb.append(image);
      const duration = formatDuration(item.duration || pageMeta.duration || 0);
      if (duration) {
        const durationNode = document.createElement("span");
        durationNode.className = "duration";
        durationNode.textContent = duration;
        thumb.append(durationNode);
      }
    } else {
      thumb.textContent = item.kind.includes("Subtitle") ? "CC" : item.kind.includes("Audio") ? "♪" : "▶";
      thumb.setAttribute("aria-hidden", "true");
    }
    node.append(thumb);
  }
  const groupName = candidateGroupForKind(item.kind);
  node.dataset.group = groupName;
  item.url = activeUrl;
  item.audioUrl = activeAudioUrl;
  item.audioChoices = audioChoices;
  node._mediagrabItem = item;
  if (candidateIsBulkDownloadable(node._mediagrabItem)) {
    const selectLabel = document.createElement("label");
    selectLabel.className = "candidate-select-wrap";
    const select = document.createElement("input");
    select.type = "checkbox";
    select.className = "candidate-select";
    select.setAttribute("aria-label", "Select " + titleText);
    select.addEventListener("change", () => setCandidateSelected(node, select.checked));
    selectLabel.append(select);
    actions.prepend(selectLabel);
  }
  body.append(title, meta, display, actions, detailsPanel);
  node.append(body);
  node.dataset.url = activeUrl;
  node.dataset.title = titleText;
  node.dataset.format = outputFormat || "";
  node.dataset.search = (title.textContent + " " + item.kind + " " + parsed.host + " " + parsed.pathname).toLowerCase();
  let group = candidateGroups.get(groupName);
  if (!group) {
    group = document.createElement("li");
    group.className = "resource-group";
    group.dataset.group = groupName;
    const heading = document.createElement("button");
    heading.type = "button";
    heading.className = "group-heading";
    heading.setAttribute("aria-expanded", "true");
    const chevron = document.createElement("span");
    chevron.className = "group-chevron";
    chevron.textContent = "▾";
    const name = document.createElement("span");
    name.className = "group-name";
    name.textContent = groupName;
    const count = document.createElement("span");
    count.className = "group-count";
    count.textContent = "0";
    heading.append(chevron, name, count);
    const groupList = document.createElement("ul");
    groupList.className = "group-items";
    heading.addEventListener("click", () => {
      const expanded = heading.getAttribute("aria-expanded") === "true";
      heading.setAttribute("aria-expanded", String(!expanded));
      groupList.hidden = expanded;
      chevron.textContent = expanded ? "▸" : "▾";
    });
    group.append(heading, groupList);
    candidateGroups.set(groupName, group);
    list.append(group);
  }
  group.querySelector(".group-items").append(node);
  sortCandidateGroup(group);
  renderedCandidateUrls.add(resourceKey);
  applyCandidateFilter();
}

function cssThemeColor(value) {
  if (Array.isArray(value) && (value.length === 3 || value.length === 4)) {
    const channels = value.slice(0, 3).map((channel) => Math.max(0, Math.min(255, Number(channel))));
    if (channels.some((channel) => !Number.isFinite(channel))) return null;
    return value.length === 4
      ? `rgba(${channels.join(", ")}, ${Math.max(0, Math.min(1, Number(value[3])))})`
      : `rgb(${channels.join(", ")})`;
  }
  return typeof value === "string" && value.trim() ? value : null;
}

async function applyBrowserTheme() {
  try {
    // Firefox exposes its active theme palette. Chromium uses native CSS system
    // colors and AccentColor because it has no equivalent theme.getCurrent API.
    if (!api.theme || typeof api.theme.getCurrent !== "function") return;
    const current = await api.theme.getCurrent();
    const colors = current && current.colors;
    const root = document.documentElement;
    const palette = {
      "--browser-frame": colors && colors.frame,
      "--browser-toolbar": colors && colors.toolbar,
      "--browser-toolbar-text": colors && colors.toolbar_text,
      "--browser-popup": colors && colors.popup,
      "--browser-popup-text": colors && colors.popup_text,
      "--browser-popup-border": colors && colors.popup_border,
      "--browser-field": colors && colors.toolbar_field,
      "--browser-field-text": colors && colors.toolbar_field_text,
      // Never derive the accent from the browser frame: that is chrome color,
      // not an accent, and can disappear against the popup surface.
      "--accent": colors && colors.button_background,
      "--accent-text": colors && colors.button_text
    };
    for (const [property, rawValue] of Object.entries(palette)) {
      const value = cssThemeColor(rawValue);
      if (value) root.style.setProperty(property, value);
      else root.style.removeProperty(property);
    }
  } catch (error) {
    console.error("MediaGrab theme lookup failed:", error.message);
  }
}

if (api.theme && api.theme.onUpdated) {
  api.theme.onUpdated.addListener(() => {
    applyBrowserTheme().catch(() => {});
  });
}

let autoScanTimer = null;
let lastAutoScanAt = 0;

function scheduleCandidateRefresh(force = false) {
  if (autoScanTimer !== null) clearTimeout(autoScanTimer);
  if (force) {
    autoScanTimer = setTimeout(() => {
      autoScanTimer = null;
      lastAutoScanAt = Date.now();
      scanActiveTab({automatic: true, force: true});
    }, 350);
    return;
  }
  autoScanTimer = setTimeout(() => {
    const wait = Math.max(0, 8000 - (Date.now() - lastAutoScanAt));
    if (wait > 0) {
      autoScanTimer = setTimeout(() => {
        autoScanTimer = null;
        lastAutoScanAt = Date.now();
        scanActiveTab({automatic: true});
      }, wait);
      return;
    }
    autoScanTimer = null;
    lastAutoScanAt = Date.now();
    scanActiveTab({automatic: true});
  }, 1200);
}

if (api.storage && api.storage.onChanged) {
  api.storage.onChanged.addListener((changes, areaName) => {
    if (areaName === "local" && changes[HIDDEN_FILE_TYPES_KEY]) {
      const values = changes[HIDDEN_FILE_TYPES_KEY].newValue;
      const allowed = new Set(["documents", "images", "archives", "fonts", "other"]);
      hiddenFileTypes = new Set(Array.isArray(values)
        ? values.map(value => value === "other_images" ? "images" : value).filter(value => allowed.has(value))
        : DEFAULT_HIDDEN_FILE_TYPES);
      applyCandidateFilter();
    }
    if (areaName === "session" && changes["mediagrabPageChangeSignal"]) {
      const signal = changes["mediagrabPageChangeSignal"].newValue;
      if (signal && Number.isInteger(signal.tabId) && signal.tabId === candidateMetadataCacheTabId) {
        invalidateSharedScanSnapshot(signal.tabId).finally(() => scheduleCandidateRefresh(true));
      }
    }
    if (areaName === "session" && changes[STORAGE_KEY] &&
        candidateStorageChangeRequiresScan(changes[STORAGE_KEY], candidateMetadataCacheTabId)) {
      invalidateSharedScanSnapshot(candidateMetadataCacheTabId).finally(() => scheduleCandidateRefresh());
    }
  });
}

function candidateCanMerge(existing, incoming) {
  return Boolean(existing && incoming &&
    candidateKindsCompatible(existing.kind, incoming.kind) &&
    candidateVariantsCompatible(existing, incoming));
}

function candidateStorageChangeRequiresScan(change, tabId) {
  if (!change || !Number.isInteger(tabId)) return false;
  const identity = (items) => JSON.stringify([...new Set((Array.isArray(items) ? items : [])
    .filter((item) => item && item.tabId === tabId && typeof item.url === "string" &&
      item.kind !== "Media segment")
    .map((item) => candidateDedupKey(item.url)))].sort());
  // Rotating auth tokens and classification/metadata upgrades do not justify
  // rebuilding the entire popup. Only a genuinely new/removed resource (or
  // a distinct quality URL retained by candidateDedupKey) does.
  return identity(change.oldValue) !== identity(change.newValue);
}

function upsertCandidate(map, item) {
  const resourceKey = candidateDedupKey(item.url);
  const exactKey = candidateIdentityKey(item);
  if (map.has(exactKey)) {
    if (candidateCanMerge(map.get(exactKey), item)) {
      map.set(exactKey, mergeCandidateMetadata(map.get(exactKey), item));
    }
    return exactKey;
  }
  const compatible = [...map.entries()].filter(([, existing]) =>
    candidateDedupKey(existing.url) === resourceKey && candidateCanMerge(existing, item));
  if (compatible.length === 1) {
    const [key, existing] = compatible[0];
    const merged = mergeCandidateMetadata(existing, item);
    const mergedKey = candidateIdentityKey(merged);
    if (mergedKey !== key) map.delete(key);
    map.set(mergedKey, merged);
    return mergedKey;
  }
  const facts = candidateVariantFacts(item);
  const hasVariantFacts = Boolean(facts.representationId || facts.width || facts.height || facts.bandwidth);
  // A metadata-poor observation matching several known variants is ambiguous.
  // Do not manufacture a third generic row or copy one variant's resolution.
  if (!hasVariantFacts && compatible.length > 1) return null;
  map.set(exactKey, {...item});
  return exactKey;
}

function retainCandidateMetadata(cache, tabId, item) {
  const tabPrefix = String(tabId) + "|";
  const resourceKey = candidateDedupKey(item.url);
  const exactKey = tabPrefix + candidateIdentityKey(item);
  if (cache.has(exactKey) && !candidateCanMerge(cache.get(exactKey), item)) {
    return cache.get(exactKey);
  }
  let match = cache.has(exactKey) ? [exactKey, cache.get(exactKey)] : null;
  if (!match) {
    const compatible = [...cache.entries()].filter(([key, cached]) =>
      key.startsWith(tabPrefix) &&
      candidateDedupKey(cached.url) === resourceKey &&
      candidateCanMerge(cached, item));
    if (compatible.length === 1) match = compatible[0];
    else if (compatible.length > 1) {
      const facts = candidateVariantFacts(item);
      if (!facts.representationId && !facts.width && !facts.height && !facts.bandwidth) return null;
    }
  }
  const key = match ? match[0] : exactKey;
  const previous = match && match[1];
  const merged = previous ? mergeCandidateMetadata(previous, item) : {...item};
  const mergedKey = candidateIdentityKey(merged);
  if (match && mergedKey !== key) cache.delete(key);
  cache.set(tabPrefix + mergedKey, merged);
  return merged;
}

function mergeCandidateMetadata(existing, incoming) {
  const merged = {...existing};
  const existingHlsGroup = existing && existing.mediaKind === "hls" && Array.isArray(existing.variants);
  const incomingHlsGroup = incoming && incoming.mediaKind === "hls" && Array.isArray(incoming.variants);
  // An expanded HLS master supersedes its unexpanded playlist placeholder.
  // A later placeholder must never demote an already-expanded master group.
  if (incomingHlsGroup) {
    merged.kind = incoming.kind;
    merged.priority = incoming.priority;
    merged.mediaKind = incoming.mediaKind;
  } else if (!existingHlsGroup &&
      candidateKindScore(incoming && incoming.kind) > candidateKindScore(merged.kind)) {
    merged.kind = incoming.kind;
    merged.priority = incoming.priority;
  }
  for (const key of ["height", "width", "duration", "thumbnail", "label", "language",
    "format", "filename", "sizeSource", "audioUrl", "sourcePage", "sourceTitle",
    "bandwidth", "mimeType", "representationId", "metadataProbeAttemptedAt",
    "audioGroupId", "subtitleGroupId", "codecs", "frameRate", "groupId",
    "assocLanguage", "channels", "codec", "isDefault", "autoSelect"]) {
    const value = incoming && incoming[key];
    const missing = merged[key] === undefined || merged[key] === null || merged[key] === "" || merged[key] === 0;
    // A generic video label is not useful metadata. Allow a later scan or
    // manifest/probe result to replace it with the discovered quality label.
    const genericVideoLabel = key === "label" &&
      ["Video", "Video file", "Video element source"].includes(String(merged[key] || "").trim());
    if ((missing || genericVideoLabel) && value !== undefined && value !== null && value !== "") {
      merged[key] = value;
    }
  }
  const existingWidth = Number(merged.width) || 0;
  const existingHeight = Number(merged.height) || 0;
  const incomingWidth = Number(incoming && incoming.width) || 0;
  const incomingHeight = Number(incoming && incoming.height) || 0;
  if (incomingWidth > 0 && incomingHeight > 0 &&
      incomingWidth * incomingHeight > existingWidth * existingHeight) {
    merged.width = incomingWidth;
    merged.height = incomingHeight;
  }
  const previousProbeAt = Number(existing && existing.metadataProbeAttemptedAt) || 0;
  const incomingProbeAt = Number(incoming && incoming.metadataProbeAttemptedAt) || 0;
  if (incomingProbeAt > previousProbeAt) merged.metadataProbeAttemptedAt = incomingProbeAt;
  const existingHasSize = Number.isSafeInteger(merged.size) && merged.size >= 0;
  const incomingHasSize = Number.isSafeInteger(incoming && incoming.size) && incoming.size >= 0;
  if (incomingHasSize && (!existingHasSize ||
      (merged.estimatedSize === true && incoming.estimatedSize !== true))) {
    merged.size = incoming.size;
    merged.estimatedSize = Boolean(incoming.estimatedSize);
    if (incoming.sizeSource) merged.sizeSource = incoming.sizeSource;
  }
  if (Array.isArray(existing && existing.variants) || Array.isArray(incoming && incoming.variants)) {
    merged.variants = mergeCandidateVariants(existing && existing.variants, incoming && incoming.variants);
    const preferred = merged.variants[0];
    if (preferred) {
      merged.height = preferred.height || merged.height || null;
      merged.bandwidth = preferred.bandwidth || merged.bandwidth || 0;
      merged.label = preferred.label || merged.label || "HLS stream";
      merged.audioUrl = preferred.audioUrl || merged.audioUrl || null;
    }
  }
  // Keep the latest signed URL: an earlier token may have expired after a recheck.
  if (incoming && typeof incoming.url === "string") merged.url = incoming.url;
  if (incoming && incoming.observed) merged.observed = true;
  return merged;
}

async function probeVideoMetadata(tabId, urls) {
  if (!Array.isArray(urls) || !urls.length) return [];
  try {
    const results = await api.scripting.executeScript({
      target: {tabId},
      args: [urls],
      func: async (targets) => {
        const probe = (url) => new Promise((resolve) => {
          const video = document.createElement("video");
          let settled = false;
          const finish = () => {
            if (settled) return;
            settled = true;
            clearTimeout(timeout);
            const result = {
              url,
              width: Number(video.videoWidth) || null,
              height: Number(video.videoHeight) || null,
              duration: Number.isFinite(video.duration) && video.duration > 0 ? video.duration : null
            };
            video.removeAttribute("src");
            video.load();
            resolve(result);
          };
          const timeout = setTimeout(finish, 3500);
          video.preload = "metadata";
          video.muted = true;
          video.addEventListener("loadedmetadata", finish, {once: true});
          video.addEventListener("error", finish, {once: true});
          video.src = url;
          video.load();
        });
        const results = new Array(targets.length);
        let next = 0;
        const worker = async () => {
          while (next < targets.length) {
            const index = next++;
            results[index] = await probe(targets[index]);
          }
        };
        await Promise.all(Array.from({length: Math.min(4, targets.length)}, worker));
        return results;
      }
    });
    return results && results[0] && Array.isArray(results[0].result) ? results[0].result : [];
  } catch (error) {
    console.debug("MediaGrab video metadata probe unavailable:", error.message);
    return [];
  }
}

async function scanActiveTab(options = {}) {
  const automatic = options.automatic === true;
  const forceScan = options.force === true;
  let sharedScanLease = null;
  if (activeScanInProgress) {
    if (automatic) autoRefreshQueued = true;
    return;
  }
  activeScanInProgress = true;
  const scanSequence = ++activeScanSequence;
  if (crawlController) crawlController.abort();
  if (recheckButton) { recheckButton.disabled = true; recheckButton.textContent = "Checking…"; }
  const previousCandidateCount = list.querySelectorAll(".candidate").length;
  currentTabForCrawl = null;
  if (crawlStartButton) crawlStartButton.disabled = true;
  if (crawlStatusNode) crawlStatusNode.textContent = "";
  statusNode.textContent = previousCandidateCount ? "Updating results…" : "Scanning…";
  try {
    const [tab] = await api.tabs.query({active: true, currentWindow: true});
    if (scanSequence !== activeScanSequence) return;
    if (!tab || typeof tab.id !== "number") throw new Error("No active tab");
    currentTabForCrawl = tab;
    const shared = await acquireSharedScan(tab, forceScan);
    if (scanSequence !== activeScanSequence) return;
    if (shared.snapshot) {
      renderSharedScanSnapshot(shared.snapshot, tab);
      return;
    }
    sharedScanLease = shared.owner;
    activeSharedScanLease = shared.owner;
    // Restore metadata from session storage so popup close/reopen and later
    // rechecks cannot discard dimensions learned from the page's live video.
    await hydrateCandidateMetadataCache();
    candidateMetadataCacheTabId = tab.id;
    const [resources, observed, meta] = await Promise.all([
      scanTab(tab.id), getObservedCandidates(tab.id), readPageMeta(tab.id)
    ]);
    if (scanSequence !== activeScanSequence) return;
    pageMeta = meta || {title: "", thumbnail: "", duration: 0, width: 0, height: 0};
    console.info("[MediaGrab size-debug] scan sources", {
      tabId: tab.id, observedCount: observed.length, pageResourceCount: resources.length
    });
    // Crawl only explicitly identified server/embed targets. This is separate
    // from ordinary page-link crawling and bounded to prevent broad site scans.
    const serverPages = resources.filter(item => item && item.hint === "server-page");
    const mediaResources = resources.filter(item => !item || item.hint !== "server-page");
    const serverPageResults = [];
    for (const target of serverPages.slice(0, 8)) {
      if (scanSequence !== activeScanSequence) return;
      try {
        const result = await crawlPages(target.url, 1, 6, fetchCrawlPage, null, null);
        serverPageResults.push(...result.candidates);
      } catch (error) {
        console.debug("MediaGrab alternate server inspection unavailable:", error.message);
      }
    }
    resources.splice(0, resources.length, ...mediaResources, ...serverPageResults);
    const found = new Map();
    for (const item of observed) {
      const kind = item.kind || classify(item.url);
      if (kind && kind !== "Media segment") upsertCandidate(found, {
        url: item.url, kind, priority: priorityFor(kind), observed: true,
        filename: typeof item.filename === "string" ? item.filename : "",
        sourcePage: typeof item.sourcePage === "string" ? item.sourcePage : "",
        size: Number.isSafeInteger(item.size) ? item.size : null,
        sizeSource: typeof item.sizeSource === "string" ? item.sizeSource : null,
        mimeType: typeof item.mimeType === "string" ? item.mimeType : null,
        estimatedSize: item.estimatedSize === true,
        language: typeof item.language === "string" ? item.language : null,
        label: typeof item.label === "string" ? item.label : "",
        duration: Number.isFinite(item.duration) ? item.duration : null,
        width: Number.isFinite(item.width) && item.width > 0 ? item.width : null,
        height: Number.isFinite(item.height) && item.height > 0 ? item.height : null
      });
    }
    const playerGroups = [];
    for (const item of resources) {
      if (!item || typeof item.url !== "string") continue;
      if (item.hint === "hls-player-group" && item.playerGroup) {
        playerGroups.push(item);
        // Probe the player's own master URL first when available. If it is
        // reachable, its manifest remains authoritative over synthesized data.
        upsertCandidate(found, {url:item.url, kind:"HLS playlist", priority:0,
          observed:false, sourcePage:typeof item.sourcePage === "string" ? item.sourcePage : ""});
        continue;
      }
      const kind = classify(item.url, item.hint);
      if (!kind || kind === "Media segment") continue;
      const language = typeof item.language === "string" ? item.language : null;
      const label = typeof item.label === "string" ? item.label : "";
      const candidate = {url: item.url, kind, priority: priorityFor(kind), observed: false,
        sourcePage: typeof item.sourcePage === "string" ? item.sourcePage : "",
        language, label, duration: Number.isFinite(item.duration) ? item.duration : null,
        width: Number.isFinite(item.width) && item.width > 0 ? item.width : null,
        height: Number.isFinite(item.height) && item.height > 0 ? item.height : null,
        bandwidth: Number.isFinite(item.bandwidth) && item.bandwidth > 0 ? item.bandwidth : null,
        averageBandwidth: Number.isFinite(item.averageBandwidth) && item.averageBandwidth > 0 ? item.averageBandwidth : null,
        audioGroupId: typeof item.audioGroupId === "string" ? item.audioGroupId : "",
        subtitleGroupId: typeof item.subtitleGroupId === "string" ? item.subtitleGroupId : "",
        codecs: typeof item.codecs === "string" ? item.codecs : "",
        frameRate: Number.isFinite(item.frameRate) && item.frameRate > 0 ? item.frameRate : null,
        representationId: typeof item.representationId === "string" ? item.representationId : "",
        groupId: typeof item.groupId === "string" ? item.groupId : "",
        assocLanguage: typeof item.assocLanguage === "string" ? item.assocLanguage : "",
        channels: typeof item.channels === "string" ? item.channels : "",
        codec: typeof item.codec === "string" ? item.codec : "",
        isDefault: item.isDefault === true, autoSelect: item.autoSelect === true};
      if (item.hint === "subtitle") candidate.kind = "Subtitle file";
      upsertCandidate(found, candidate);
    }
    const expanded = new Map();
    const hlsCandidates = [...found.values()].filter(item => item.kind === "HLS playlist");
    const hlsResults = new Map();
    // Inspect every HLS candidate once, with bounded concurrency and no cookies.
    // Failed inspections are deliberately fail-open: original rows remain.
    for (let offset = 0; offset < hlsCandidates.length; offset += 4) {
      await Promise.all(hlsCandidates.slice(offset, offset + 4).map(async item => {
        try { hlsResults.set(item.url, await fetchHlsManifestText(item.url, item.sourcePage || pageMeta.pageUrl)); }
        catch (error) { console.debug("MediaGrab HLS inspection unavailable:", error.message); }
      }));
      if (scanSequence !== activeScanSequence) return;
    }
    const hiddenHlsChildren = new Set();
    const masterRows = new Map();
    for (const item of hlsCandidates) {
      const result = hlsResults.get(item.url);
      if (!result || !result.text.includes("#EXT-X-STREAM-INF:")) continue;
      try {
        const rows = await expandHlsManifest(item.url, item, result);
        const group = rows.find(row => Array.isArray(row.variants) && row.variants.length > 0);
        if (group) {
          const state = {
            results: hlsResults, visited: new Set([item.url]), hiddenChildren: new Set(),
            remaining: 64, renditionRows: []
          };
          const flattened = await expandHlsVariantTree(group.variants, item, state);
          if (flattened.length) {
            // The group row already exposes these child playlists as quality
            // choices. Do not render the same variants again as standalone rows.
            markExpandedHlsVariantUrlsAsGrouped(flattened, state.hiddenChildren);
            group.variants = flattened;
            const preferred = [...flattened].sort((left, right) =>
              (Number(right.height) || 0) - (Number(left.height) || 0) ||
              (Number(right.bandwidth) || 0) - (Number(left.bandwidth) || 0))[0];
            group.height = preferred.height || null;
            group.bandwidth = preferred.bandwidth || 0;
            group.label = preferred.label || "HLS stream";
            group.audioUrl = preferred.audioUrl || null;
            rows.push(...state.renditionRows);
          }
          for (const childUrl of state.hiddenChildren) hiddenHlsChildren.add(childUrl);
          masterRows.set(item.url, rows);
        }
      } catch (error) {
        console.debug("MediaGrab master playlist expansion unavailable:", error.message);
      }
    }
    for (const item of hlsCandidates) {
      const result = hlsResults.get(item.url);
      if (hiddenHlsChildren.has(candidateDedupKey(item.url)) || (result && hiddenHlsChildren.has(candidateDedupKey(result.url)))) continue;
      if (masterRows.has(item.url)) {
        for (const row of splitHlsVariantRows(masterRows.get(item.url))) upsertCandidate(expanded, row);
        continue;
      }
      if (!result) {
        upsertCandidate(expanded, item);
        continue;
      }
      try {
        const rows = await expandHlsManifest(item.url, item, result);
        if (rows.length) for (const row of splitHlsVariantRows(rows)) upsertCandidate(expanded, row);
        else upsertCandidate(expanded, item);
      } catch {
        upsertCandidate(expanded, item);
      }
    }
    // Prefer real master manifests; synthesize only when the player metadata
    // is the sole source of the rendition/audio/subtitle relationship.
    for (const playerItem of playerGroups) {
      const existingMaster = hlsResults.get(playerItem.url);
      if (existingMaster && existingMaster.text.includes("#EXT-X-STREAM-INF:")) continue;
      const syntheticText = buildPlayerHlsMasterText(playerItem.playerGroup);
      if (!syntheticText) continue;
      try {
        const sourceItem = {url:playerItem.url, sourcePage:playerItem.sourcePage || pageMeta.pageUrl, observed:false};
        const rows = await expandHlsManifest(playerItem.url, sourceItem, {url:playerItem.url, text:syntheticText});
        const group = rows.find(row => row.mediaKind === "hls" && Array.isArray(row.variants) && row.variants.length);
        if (!group) continue;
        const state = {results:hlsResults, visited:new Set([playerItem.url]), hiddenChildren:new Set(),
          remaining:64, renditionRows:[]};
        const flattened = await expandHlsVariantTree(group.variants, sourceItem, state);
        if (flattened.length) group.variants = flattened;
        const variantKeys = new Set(group.variants.map(variant => candidateDedupKey(variant.url)));
        const renditionKeys = new Set([
          ...(Array.isArray(playerItem.playerGroup.audio) ? playerItem.playerGroup.audio : []),
          ...(Array.isArray(playerItem.playerGroup.subtitles) ? playerItem.playerGroup.subtitles : [])
        ].map(track => track && typeof track.url === "string" ? candidateDedupKey(track.url) : ""));
        hiddenHlsChildren.add(candidateDedupKey(playerItem.url));
        for (const key of variantKeys) hiddenHlsChildren.add(key);
        for (const key of renditionKeys) if (key) hiddenHlsChildren.add(key);
        for (const [key, candidate] of expanded.entries()) {
          const resourceKey = candidateDedupKey(candidate.url);
          if (resourceKey === candidateDedupKey(playerItem.url) ||
              variantKeys.has(resourceKey) || renditionKeys.has(resourceKey)) expanded.delete(key);
        }
        const preferred = [...group.variants].sort((a,b) =>
          (Number(b.height)||0)-(Number(a.height)||0) || (Number(b.bandwidth)||0)-(Number(a.bandwidth)||0))[0];
        if (preferred) {
          group.height = preferred.height || null;
          group.bandwidth = preferred.bandwidth || 0;
          group.label = preferred.label || "HLS stream";
          group.audioUrl = preferred.audioUrl || null;
        }
        group.playerDerived = true;
        // Keep player-derived qualities as separate rows, just like fetched
        // master playlists; each row retains its own compatible audio choices.
        for (const row of splitHlsVariantRows([group])) upsertCandidate(expanded, row);
        for (const row of [...rows.filter(row => row !== group), ...state.renditionRows]) upsertCandidate(expanded, row);
      } catch (error) {
        console.debug("MediaGrab player-derived HLS grouping unavailable:", error.message);
      }
    }
    for (const item of found.values()) {
      if (item.kind === "HLS playlist" || hiddenHlsChildren.has(candidateDedupKey(item.url))) continue;
      if (item.kind === "DASH manifest") {
        try {
          const rows = await expandDashManifest(item.url, item);
          if (scanSequence !== activeScanSequence) return;
          for (const row of rows) upsertCandidate(expanded, row);
        } catch (error) { console.debug("MediaGrab manifest expansion unavailable:", error.message); }
      } else upsertCandidate(expanded, item);
    }
function estimateHlsVariantSize(playlist, bandwidth, averageBandwidth = 0) {
  if (!playlist || typeof playlist.text !== "string") return null;
  const averageRate = Number(averageBandwidth);
  const hasAverageRate = Number.isFinite(averageRate) && averageRate > 0;
  const rate = hasAverageRate ? averageRate : Number(bandwidth);
  if (!Number.isFinite(rate) || rate <= 0) return null;
  let duration = 0;
  for (const line of playlist.text.split(/\r?\n/)) {
    if (!line.startsWith("#EXTINF:")) continue;
    const seconds = Number.parseFloat(line.slice(8).split(",", 1)[0]);
    if (Number.isFinite(seconds) && seconds > 0) duration += seconds;
  }
  if (duration <= 0) return null;
  // AVERAGE-BANDWIDTH already describes the rendition's average rate.
  // BANDWIDTH is a peak rate, so use a conservative fallback only when the
  // master playlist omitted its average-rate attribute.
  const size = Math.round(duration * rate * (hasAverageRate ? 1 : 0.8) / 8);
  return Number.isSafeInteger(size) && size > 0
    ? {size, duration, estimated:true} : null;
}

function observedHlsPlaylistSize(playlist, observedCandidates) {
  if (!playlist || typeof playlist.text !== "string" || typeof playlist.url !== "string") return null;
  const lines = playlist.text.split(/\r?\n/).map(line => line.trim());
  const segments = [];
  const initialization = [];
  let pendingDuration = null;
  let hasByteRanges = false;
  for (const line of lines) {
    if (line.startsWith("#EXT-X-BYTERANGE")) hasByteRanges = true;
    else if (line.startsWith("#EXT-X-MAP:")) {
      if (/\bBYTERANGE=/.test(line)) hasByteRanges = true;
      const mapUri = line.match(/URI="([^"]+)"/);
      if (mapUri) initialization.push(new URL(mapUri[1], playlist.url).href);
    } else if (line.startsWith("#EXTINF:")) {
      const duration = Number.parseFloat(line.slice(8).split(",")[0]);
      pendingDuration = Number.isFinite(duration) && duration > 0 ? duration : null;
    } else if (line && !line.startsWith("#")) {
      segments.push({url:new URL(line, playlist.url).href, duration:pendingDuration});
      pendingDuration = null;
    }
  }
  // Byte-range playlists can reuse one URL for multiple slices; response
  // Content-Length values cannot safely be attributed to each segment.
  if (hasByteRanges || !segments.length) return null;
  // Segment identity must retain every query parameter. The general candidate
  // deduper intentionally drops unknown parameters, but CDNs sometimes encode
  // the rendition (including 4K vs 1080p) in those parameters. Reusing that
  // lossy key here can make a high-resolution stream inherit another stream's
  // observed byte counts.
  const segmentKey = (raw) => {
    try {
      const parsed = new URL(raw);
      parsed.hash = "";
      parsed.searchParams.sort();
      return parsed.href;
    } catch { return ""; }
  };
  const sizes = new Map();
  for (const item of Array.isArray(observedCandidates) ? observedCandidates : []) {
    if (typeof item.url === "string" && Number.isSafeInteger(item.size) && item.size > 0 && item.sizeSource === "content-length") {
      const key = segmentKey(item.url);
      if (key) sizes.set(key, item.size);
    }
  }
  let initializationTotal = 0;
  for (const url of initialization) {
    const size = sizes.get(segmentKey(url));
    if (!Number.isSafeInteger(size)) return null;
    initializationTotal += size;
    if (!Number.isSafeInteger(initializationTotal)) return null;
  }
  let knownTotal = 0;
  let observedDuration = 0;
  let observedBytes = 0;
  let allKnown = true;
  let validSamples = 0;
  for (const segment of segments) {
    const size = sizes.get(segmentKey(segment.url));
    if (!Number.isSafeInteger(size)) { allKnown = false; continue; }
    knownTotal += size;
    if (!Number.isSafeInteger(knownTotal)) return null;
    if (Number.isFinite(segment.duration)) {
      observedDuration += segment.duration;
      observedBytes += size;
      validSamples++;
    }
  }
  if (allKnown) return {size:knownTotal + initializationTotal, segmentCount:segments.length, estimated:false};
  const totalDuration = segments.reduce((sum, segment) =>
    sum + (Number.isFinite(segment.duration) ? segment.duration : 0), 0);
  // Require at least three observed segments and 18 seconds of sample
  // duration before extrapolating. One or two atypical opening segments can
  // differ dramatically from the rest of a variable-bitrate video.
  if (validSamples < 3 || observedDuration < 18 || totalDuration <= observedDuration ||
      observedBytes <= 0) return null;
  const estimate = Math.round((observedBytes / observedDuration) * totalDuration) + initializationTotal;
  if (!Number.isSafeInteger(estimate) || estimate <= 0) return null;
  return {size:estimate, segmentCount:segments.length, estimated:true,
    observedSegmentCount:validSamples, observedDuration, totalDuration};
}

    // Use already-observed segment headers for an exact total when complete,
    // otherwise estimate from sampled segment bitrate and playlist duration.
    // No post-selection HEAD/Range probes are performed.
    for (const item of expanded.values()) {
      if (item.mediaKind !== "hls" || Number.isSafeInteger(item.size)) continue;
      const playlist = hlsResults.get(item.url) ||
        [...hlsResults.values()].find(result =>
          result && typeof result.url === "string" &&
          candidateDedupKey(result.url) === candidateDedupKey(item.url));
      const aggregate = observedHlsPlaylistSize(playlist, observed);
      const estimate = aggregate || estimateHlsVariantSize(playlist, item.bandwidth, item.averageBandwidth);
      if (!estimate) continue;
      item.size = estimate.size;
      item.estimatedSize = estimate.estimated === true;
      item.sizeSource = aggregate
        ? (aggregate.estimated ? "observed-hls-segment-rate" : "observed-hls-segments")
        : "hls-advertised-bandwidth";
    }
    console.info("[MediaGrab size-debug] final candidates before render", [...expanded.values()].map(item => {
      let parsed;
      try { parsed = new URL(item.url); } catch { parsed = null; }
      return {
        host: parsed ? parsed.host : "", path: parsed ? parsed.pathname : "",
        kind: item.kind, mediaKind: item.mediaKind || null,
        size: item.size ?? null, estimatedSize: Boolean(item.estimatedSize),
        sizeSource: item.sizeSource || null, mimeType: item.mimeType || null,
        height: item.height || null, bandwidth: item.bandwidth || null
      };
    }));
    for (const item of expanded.values()) {
      const isVideo = /Video/.test(String(item.kind || "")) || item.kind === "Preview clip";
      const matchesLiveVideo = pageMeta.videoUrl &&
        candidateDedupKey(pageMeta.videoUrl) === candidateDedupKey(item.url);
      if (isVideo && !item.thumbnail && pageMeta.thumbnail) item.thumbnail = pageMeta.thumbnail;
      if (matchesLiveVideo) {
        item.duration = item.duration || pageMeta.duration || null;
        item.width = item.width || pageMeta.width || null;
        item.height = item.height || pageMeta.height || null;
      }
    }
    // Merge retained metadata before deciding which videos need another probe.
    // A known resolution is authoritative unless a richer value is discovered.
    for (const item of expanded.values()) {
      const retained = retainCandidateMetadata(candidateMetadataCache, tab.id, item);
      if (retained) Object.assign(item, retained);
    }
    const sorted = [...expanded.entries()].sort((a, b) => {
      const rank = (item) => item.kind.includes("Video") || item.kind === "Preview clip" ? 0
        : item.kind.includes("Audio") ? 1 : item.kind.includes("Subtitle") ? 2 : 3;
      return rank(a[1]) - rank(b[1]) || (Number(b[1].height) || 0) - (Number(a[1].height) || 0);
    });
    // Probe every unresolved direct-video candidate. Four workers bound
    // concurrency; persisted five-minute cooldowns prevent repeated retries.
    const probeNow = Date.now();
    const unresolvedVideos = sorted.slice(0, MAX_CANDIDATES)
      .map(([, item]) => item)
      .filter((item) => (/Video/.test(String(item.kind || "")) || item.kind === "Preview clip") &&
        !candidateHeight(item) && item.url &&
        probeNow - Number(item.metadataProbeAttemptedAt || 0) >= 5 * 60 * 1000 &&
        !/\.(?:m3u8|mpd)(?:$|[?#])/i.test(item.url));    if (unresolvedVideos.length) {
      for (const item of unresolvedVideos) item.metadataProbeAttemptedAt = probeNow;
      const batch = unresolvedVideos;
      const probed = await probeVideoMetadata(tab.id, batch.map((item) => item.url));
      if (scanSequence !== activeScanSequence) return;
      const byUrl = new Map(probed.filter((entry) => entry && entry.height)
        .map((entry) => [candidateDedupKey(entry.url), entry]));
      for (const item of batch) {
        const metadata = byUrl.get(candidateDedupKey(item.url));
        if (!metadata) continue;
        item.width = item.width || metadata.width;
        item.height = item.height || metadata.height;
        item.duration = item.duration || metadata.duration;
        item.label = item.label && item.label !== "Video" ? item.label : resolutionLabel(metadata.height);
      }
    }
    if (scanSequence !== activeScanSequence) return;
    const snapshotCandidates = sorted.slice(0, MAX_CANDIDATES).map(([, item]) => {
      const retained = retainCandidateMetadata(candidateMetadataCache, tab.id, item);
      return retained || item;
    });
    await publishSharedScanSnapshot(tab, snapshotCandidates, pageMeta);
    if (scanSequence !== activeScanSequence) return;
    resetCandidateListForReplacement();
    for (const item of snapshotCandidates) addCandidate(item.url, item, tab.id, tab.url);
    await persistCandidateMetadataCache();
    if (scanSequence !== activeScanSequence) return;
    applyCandidateFilter();
    statusNode.textContent = sorted.length ? "" : "No downloadable resources found on this page yet.";
    if (crawlStartButton) crawlStartButton.disabled = !isSafeCrawlPageUrl(tab.url, tab.url);
  } catch (error) {
    if (scanSequence === activeScanSequence) {
      statusNode.textContent = list.querySelector(".candidate")
        ? "Refresh failed; showing previous results."
        : "Scan unavailable on this page.";
      console.error("MediaGrab scan failed:", error.message);
    }
  } finally {
    if (scanSequence === activeScanSequence && recheckButton) {
      recheckButton.disabled = false;
      recheckButton.textContent = "Recheck";
    }
    activeScanInProgress = false;
    if (sharedScanLease) await releaseSharedScan(sharedScanLease);
    if (pendingSidebarTabSwitch) {
      pendingSidebarTabSwitch = false;
      scanActiveTab({automatic: true});
      return;
    }
    if (autoRefreshQueued) {
      autoRefreshQueued = false;
      scheduleCandidateRefresh();
    }
  }
}


if (pinToggleButton) {
  if (isSidebarPage) {
    pinToggleButton.textContent = "Close sidebar";
    pinToggleButton.title = "Close the MediaGrab sidebar";
    pinToggleButton.addEventListener("click", async () => {
      pinToggleButton.disabled = true;
      try {
        await releaseSharedScan(activeSharedScanLease);
        if (typeof browser !== "undefined" && browser.sidebarAction && browser.sidebarAction.close) {
          await browser.sidebarAction.close();
        } else if (api.sidePanel && api.sidePanel.close) {
          await api.sidePanel.close({windowId: api.windows.WINDOW_ID_CURRENT});
        }
      } catch (error) {
        console.error("MediaGrab sidebar close failed:", error.message);
        pinToggleButton.disabled = false;
      }
    });
  } else {
    pinToggleButton.addEventListener("click", async () => {
      pinToggleButton.disabled = true;
      try {
        if (typeof browser !== "undefined" && browser.sidebarAction && browser.sidebarAction.open) {
          await browser.sidebarAction.open();
        } else if (api.sidePanel && api.sidePanel.open) {
          const opening = api.sidePanel.open({windowId: api.windows.WINDOW_ID_CURRENT});
          await opening;
        } else {
          throw new Error("Persistent sidebar is not supported by this browser.");
        }
        // Release the scan lease while the popup is still alive. Relying only
        // on pagehide is unreliable because the browser may tear down the
        // transient popup before the asynchronous message reaches background.
        await releaseSharedScan(activeSharedScanLease);
        // Close the transient browser-action popup only after the sidebar opens.
        window.close();
      } catch (error) {
        console.error("MediaGrab sidebar open failed:", error.message);
        pinToggleButton.disabled = false;
      }
    });
  }
}

async function startLinkedCrawl() {
  const tab = currentTabForCrawl;
  if (!tab || !isSafeCrawlPageUrl(tab.url, tab.url) || crawlController) return;
  crawlController = new AbortController();
  if (crawlStartButton) crawlStartButton.disabled = true;
  if (crawlCancelButton) crawlCancelButton.hidden = false;
  if (crawlStatusNode) crawlStatusNode.textContent = "Scanning linked pages and alternate servers…";
  try {
    const result = await crawlPages(tab.url, Number(crawlDepthSelect?.value || 1),
      Number(crawlPagesSelect?.value || 20), fetchCrawlPage, (progress) => {
        if (crawlStatusNode) crawlStatusNode.textContent =
          "Pages " + progress.pagesScanned + "/" + progress.pagesQueued +
          " · " + progress.resources + " resources found";
      }, crawlController.signal);
    const additional = [];
    for (const item of result.candidates) {
      if (renderedCandidateUrls.has(candidateIdentityKey(item))) continue;
      if (item.kind === "HLS playlist" || item.kind === "DASH manifest") {
        try {
          const expanded = item.kind === "HLS playlist"
            ? await expandHlsManifest(item.url, item) : await expandDashManifest(item.url, item);
          for (const row of expanded) {
            row.sourcePage = item.sourcePage;
            row.sourceTitle = item.sourceTitle;
            if (!renderedCandidateUrls.has(candidateIdentityKey(row))) additional.push(row);
          }
        } catch (error) { console.debug("MediaGrab crawled manifest expansion unavailable:", error.message); }
      } else additional.push(item);
    }
    for (const item of additional) {
      if (renderedCandidateUrls.has(candidateIdentityKey(item))) continue;
      addCandidate(item.url, item, tab.id, item.sourcePage || tab.url);
    }
    if (crawlStatusNode) crawlStatusNode.textContent =
      "Crawl complete · " + result.pagesScanned + " pages scanned · " + additional.length + " additional resources";
  } catch (error) {
    if (crawlStatusNode) crawlStatusNode.textContent = error && error.name === "AbortError"
      ? "Crawl cancelled." : "Crawl could not be completed: " + (error.message || "unknown error");
  } finally {
    crawlController = null;
    if (crawlCancelButton) crawlCancelButton.hidden = true;
    if (crawlStartButton) crawlStartButton.disabled = !currentTabForCrawl || !isSafeCrawlPageUrl(currentTabForCrawl.url, currentTabForCrawl.url);
  }
}

crawlStartButton?.addEventListener("click", () => startLinkedCrawl());
crawlCancelButton?.addEventListener("click", () => crawlController?.abort());

document.getElementById("extension-settings")?.addEventListener("click", () => api.runtime.openOptionsPage());
recheckButton?.addEventListener("click", () => scanActiveTab({force: true}));
loadHiddenFileTypes().finally(() => scanActiveTab());

// A persistent sidebar must follow the active tab. Popups close on tab
// activation, but sidebars stay mounted and otherwise keep the previous tab's UI.
if (isSidebarPage && api.tabs && api.tabs.onActivated) {
  api.tabs.onActivated.addListener((activeInfo) => {
    api.tabs.query({active: true, windowId: activeInfo.windowId}).then(([tab]) => {
      if (!tab || tab.id !== activeInfo.tabId) return;
      pendingSidebarTabSwitch = true;
      if (crawlController) crawlController.abort();
      if (activeScanInProgress) {
        // Invalidate the in-flight scan immediately so it cannot paint stale rows.
        activeScanSequence++;
        list.replaceChildren();
        candidateGroups.clear();
        selectedCandidates.clear();
        updateSelectionSummary();
        renderedCandidateUrls.clear();
        currentTabForCrawl = null;
        if (crawlStartButton) crawlStartButton.disabled = true;
        if (crawlStatusNode) crawlStatusNode.textContent = "";
        statusNode.textContent = "Switching tabs…";
      } else {
        pendingSidebarTabSwitch = false;
        scanActiveTab({automatic: true});
      }
    }).catch((error) => {
      console.debug("MediaGrab could not follow active tab:", error.message);
    });
  });
}
applyBrowserTheme().catch(() => {});
refreshQueueStatus().catch(() => {});
setInterval(() => { refreshQueueStatus().catch(() => {}); }, 5000);
