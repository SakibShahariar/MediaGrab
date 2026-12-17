/* Page scan + automatic per-session media response detection. */
const api = typeof browser !== "undefined" ? browser : chrome;
const HOST_NAME = "io.github.sakibshahariar.mediagrab";
const STORAGE_KEY = "mediagrabDetectedCandidates";
const RULES_KEY = "mediagrabRules";

async function loadRules() {
  const stored = await api.storage.local.get(RULES_KEY);
  const value = stored[RULES_KEY];
  return Array.isArray(value) ? value.filter((rule) => rule && typeof rule.pattern === "string") : [];
}

function matchesRule(url, rule) {
  if (!rule.enabled) return false;
  const pattern = rule.pattern.trim();
  if (!pattern) return false;
  const parsed = new URL(url);
  const target = (rule.scope === "path") ? parsed.pathname : parsed.host;
  const regex = new RegExp("^" + pattern.replace(/[.+?^${}()|[\]\\]/g, "\\$&").replace(/\*/g, ".*") + "$", "i");
  return regex.test(target);
}

function ruleEffect(url, rules) {
  let preferred = false;
  for (const rule of rules) {
    if (!matchesRule(url, rule)) continue;
    if (rule.action === "ignore") return "ignore";
    if (rule.action === "prefer") preferred = true;
  }
  return preferred ? "prefer" : "none";
}

async function saveRules(rules) {
  await api.storage.local.set({[RULES_KEY]: rules});
}

const scanButton = document.getElementById("scan");
const downloadAllButton = document.getElementById("download-all");
const rulesInput = document.getElementById("rule-pattern");
const rulesList = document.getElementById("rules-list");
const showIgnored = document.getElementById("show-ignored");
const statusNode = document.getElementById("status");
const list = document.getElementById("candidates");
const filterInput = document.getElementById("candidate-filter");
const queueStatus = document.getElementById("queue-status");
const connectionDot = document.querySelector(".status-dot");
const queueProgress = document.getElementById("queue-progress");
const MAX_CANDIDATES = 40;
let pageMeta = {title: "", thumbnail: "", duration: 0, width: 0, height: 0};
let activeRules = [];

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

function sendNative(url, type = "add-candidate", extra = {}) {
  return sendNativeMessage({
    version: 1, type, url,
    title: cleanPageTitle(extra.title || pageMeta.title) || undefined,
    format: extra.format || undefined,
    media_kind: extra.kind === "HLS playlist" ? "hls" : extra.kind === "DASH manifest" ? "dash" : undefined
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
    const items = (counts.items || []).slice(0, 3);
    queueProgress.textContent = items.length
      ? items.map((item) => {
          const percent = item.percent === null || item.percent === undefined ? "" : ` ${item.percent}%`;
          const speed = item.speed_bps ? ` · ${Math.round(item.speed_bps / 1024)} KB/s` : "";
          return `${item.title} · ${item.status}${percent}${speed}`;
        }).join("\n")
      : "";
  } catch (error) {
    queueStatus.textContent = "Offline";
    connectionDot.classList.remove("connected");
    connectionDot.classList.add("offline");
    queueProgress.textContent = "";
  }
}

function formatChip(url, kind) {
  const path = new URL(url).pathname.toLowerCase();
  const match = path.match(/\.([a-z0-9]+)$/);
  if (match) return match[1].toUpperCase();
  if (kind.includes("HLS")) return "M3U8";
  if (kind.includes("DASH")) return "MPD";
  if (kind.includes("Subtitle")) return "SRT";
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
  const leaf = decodeURIComponent(parsed.pathname.split("/").filter(Boolean).pop() || parsed.host);
  if (kind.includes("Subtitle")) {
    const match = leaf.match(/\.([a-z]{2,3})(?:[-_][a-z0-9]+)?\.(?:srt|vtt|ass|ssa)$/i);
    const code = language || (match && match[1]) || "";
    const label = code ? languageLabel(code) + " subtitles" : "Subtitles";
    return pageTitle ? label + " · " + pageTitle : label;
  }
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
      const video = document.querySelector("video");
      return {
        title: document.title || "",
        thumbnail: (document.querySelector('meta[property="og:image"]') || {}).content ||
          (document.querySelector('meta[name="twitter:image"]') || {}).content ||
          (video && video.poster) ||
          (document.querySelector("video[poster]") || {}).poster || "",
        duration: video && Number.isFinite(video.duration) ? video.duration : 0,
        width: video ? video.videoWidth : 0,
        height: video ? video.videoHeight : 0
      };
    }
  }).then((results) => (results && results[0] && results[0].result) ||
    {title: "", thumbnail: "", duration: 0, width: 0, height: 0});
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
  if (!height) return "";
  if (height >= 2160) return "4K";
  if (height >= 1440) return "1440p";
  if (height >= 1080) return "1080p";
  if (height >= 720) return "720p";
  if (height >= 480) return "480p";
  return `${height}p`;
}

function displayTitle(url, kind, serverFilename = "", language = "") {
  const readableLanguage = kind.includes("Subtitle") && language
    ? languageLabel(language.split(/[-_]/, 1)[0]) : "";
  if (typeof serverFilename === "string" && serverFilename.trim()) {
    const safe = serverFilename.replace(/[\x00-\x1f\x7f/\\]/g, "").trim().replace(/^\.+|\.+$/g, "").slice(0, 180);
    if (safe) return readableLanguage && !safe.toLowerCase().includes(readableLanguage.toLowerCase())
      ? readableLanguage + " · " + safe : safe;
  }
  const base = candidateTitle(url, kind, language).replace(/\.[a-z0-9]+$/i, "");
  const extension = kind.includes("HLS") ? "m3u8"
    : kind.includes("DASH") ? "mpd"
    : kind.includes("Subtitle") ? "srt"
    : kind.includes("Audio") ? "mp3" : "mp4";
  return `${base}.${extension}`;
}

function scanTab(tabId) {
  return api.scripting.executeScript({
    target: {tabId},
    func: () => {
      const resources = performance.getEntriesByType("resource").map((entry) => ({url: entry.name, hint: ""}));
      const candidates = [...resources];
      for (const element of document.querySelectorAll("video, audio")) {
        const hint = element.tagName.toLowerCase();
        if (element.currentSrc) candidates.push({url: element.currentSrc, hint});
        if (element.src) candidates.push({url: element.src, hint});
        for (const source of element.querySelectorAll("source")) {
          if (source.src) candidates.push({url: source.src, hint});
        }
        if (hint === "video" && element.poster) candidates.push({url: element.poster, hint: ""});
        for (const track of element.querySelectorAll("track[src]")) {
          candidates.push({url: track.src, hint: "subtitle", language: track.srclang || track.label || ""});
        }
      }
      for (const link of document.querySelectorAll("a[href]")) candidates.push({url: link.href, hint: ""});
      return candidates.slice(-1000);
    }
  }).then((results) => (results && results[0] && results[0].result) || []);
}

async function getObservedCandidates(tabId) {
  const stored = await api.storage.session.get(STORAGE_KEY);
  const now = Date.now();
  return (Array.isArray(stored[STORAGE_KEY]) ? stored[STORAGE_KEY] : []).filter((item) =>
    item && item.tabId === tabId && typeof item.url === "string" &&
    Number.isFinite(item.lastSeenAt) && now - item.lastSeenAt >= 0 &&
    now - item.lastSeenAt < 30 * 60 * 1000
  );
}

async function removeObservedCandidate(tabId, url) {
  const stored = await api.storage.session.get(STORAGE_KEY);
  const candidates = Array.isArray(stored[STORAGE_KEY]) ? stored[STORAGE_KEY] : [];
  await api.storage.session.set({[STORAGE_KEY]: candidates.filter((item) => item.tabId !== tabId || item.url !== url)});
}

function applyCandidateFilter() {
  const query = filterInput.value.trim().toLowerCase();
  let visibleCount = 0;
  for (const node of list.children) {
    node.hidden = Boolean(query) && !node.dataset.search.includes(query);
    if (!node.hidden) visibleCount += 1;
  }
  downloadAllButton.hidden = visibleCount === 0;
  downloadAllButton.textContent = visibleCount > 1
    ? `Send ${visibleCount} to MediaGrab`
    : "Send to MediaGrab";
}

filterInput.addEventListener("input", applyCandidateFilter);

function addCandidate(url, item, tabId) {
  const effect = ruleEffect(url, activeRules);
  if (effect === "ignore" && !showIgnored.checked) return;
  const node = document.createElement("li");
  node.className = "candidate card"
    + (effect === "prefer" ? " preferred" : "")
    + (effect === "ignore" ? " ignored" : "");
  const parsed = new URL(url);
  const chipText = formatChip(url, item.kind);
  const isManifest = item.kind === "HLS playlist" || item.kind === "DASH manifest";
  const isPreview = item.kind === "Preview clip";
  const isVideoCandidate = isManifest || item.kind.includes("Video") || item.kind.includes("Media segment") || isPreview;
  let titleText = displayTitle(url, item.kind, item.filename, item.language || "");
  if (isPreview && !/preview|trailer|teaser|sample/i.test(titleText)) titleText = "Preview · " + titleText;
  let outputFormat = isVideoCandidate ? "mp4" : null;
  let nameEntry = null;

  const thumb = document.createElement("div");
  thumb.className = "thumb";
  if (/^https?:\/\//.test(pageMeta.thumbnail)) {
    const image = document.createElement("img");
    image.alt = "";
    image.src = pageMeta.thumbnail;
    image.addEventListener("error", () => { image.remove(); thumb.textContent = chipText.slice(0, 1); });
    thumb.append(image);
  } else {
    thumb.textContent = chipText.slice(0, 1);
  }
  const durationText = formatDuration(pageMeta.duration);
  if (durationText) {
    const duration = document.createElement("span");
    duration.className = "duration";
    duration.textContent = durationText;
    thumb.append(duration);
  }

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
  const qualityText = isVideoCandidate ? resolutionLabel(pageMeta.height) : "";
  if (qualityText) {
    const quality = document.createElement("span");
    quality.className = "quality-chip";
    quality.textContent = qualityText;
    meta.append(quality);
  }

  const display = document.createElement("div");
  display.className = "url";
  const sizeLabel = Number.isSafeInteger(item.size) && item.size >= 0
    ? formatBytes(item.size)
    : "Size unknown";
  const languageText = item.language && item.kind.includes("Subtitle")\n    ? languageLabel(item.language.split(/[-_]/, 1)[0]) : "";\n  display.textContent = [languageText, sizeLabel].filter(Boolean).join(" · ");

  function makeAction(type, label, doneLabel, className) {
    const button = document.createElement("button");
    button.className = className;
    button.textContent = label;
    button.addEventListener("click", async () => {
      button.disabled = true;
      button.textContent = "Sending…";
      try {
        const response = await sendNative(url, type, {title: titleText, format: outputFormat, kind: item.kind});
        if (!response || response.ok !== true) throw new Error((response && response.error) || "MediaGrab rejected the URL");
        if (item.observed) removeObservedCandidate(tabId, url).catch((error) => {
          console.error("MediaGrab candidate cleanup failed:", error.message);
        });
        button.textContent = doneLabel;
      } catch (error) {
        button.disabled = false;
        button.textContent = "Retry";
        statusNode.textContent = "Handoff failed. Is MediaGrab running?";
        console.error("MediaGrab handoff failed:", error.message);
      }
    });
    return button;
  }

  const editButton = document.createElement("button");
  editButton.className = "icon edit";
  editButton.textContent = "✎";
  editButton.title = "Edit name";
  editButton.setAttribute("aria-label", "Edit name");
  editButton.addEventListener("click", () => {
    if (nameEntry) { nameEntry.remove(); nameEntry = null; return; }
    nameEntry = document.createElement("input");
    nameEntry.type = "text";
    nameEntry.className = "name-edit";
    nameEntry.value = titleText;
    nameEntry.addEventListener("change", () => {
      titleText = nameEntry.value.trim() || titleText;
      title.textContent = titleText;
      title.setAttribute("title", titleText);
      node.dataset.title = titleText;
    });
    body.insertBefore(nameEntry, display);
    nameEntry.focus();
  });

  const actions = document.createElement("div");
  actions.className = "actions";
  const downloadGroup = document.createElement("div");
  downloadGroup.className = "download-split";
  if (!isManifest) {
    downloadGroup.append(makeAction("add-url", "Download", "Added", "download"));
  } else {
    const detected = document.createElement("span");
    detected.className = "detected-label";
    detected.textContent = "Detected in MediaGrab";
    downloadGroup.append(detected);
  }
  const chevron = document.createElement("button");
  chevron.className = "icon chevron";
  chevron.textContent = "⌄";
  chevron.title = "More actions";
  chevron.setAttribute("aria-label", "More actions");
  const menu = document.createElement("div");
  menu.className = "action-menu";
  menu.hidden = true;
  if (!isManifest) menu.append(makeAction("add-candidate", "Send to MediaGrab", "Added", "review"));
  const copyButton = document.createElement("button");
  copyButton.className = "icon copy";
  copyButton.textContent = "Copy link";
  copyButton.title = "Copy media link";
  copyButton.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(url);
      copyButton.textContent = "Copied";
    } catch (error) {
      copyButton.textContent = "Failed";
    }
  });
  menu.append(copyButton);
  chevron.addEventListener("click", () => { menu.hidden = !menu.hidden; });
  downloadGroup.append(chevron);
  actions.append(editButton, downloadGroup, menu);

  body.append(title, meta, display, actions);
  node.append(thumb, body);
  node.dataset.url = url;
  node.dataset.title = titleText;
  node.dataset.format = outputFormat || "";
  node.dataset.search = (title.textContent + " " + item.kind + " " + parsed.host + " " + parsed.pathname).toLowerCase();
  list.append(node);
  applyCandidateFilter();
}

async function applyBrowserTheme() {
  try {
    // Firefox exposes its active browser theme to WebExtensions. Chromium does
    // not expose equivalent theme colors, so its CSS AccentColor fallback is used.
    if (!api.theme || typeof api.theme.getCurrent !== "function") return;
    const current = await api.theme.getCurrent();
    const colors = current && current.colors;
    if (!colors) return;
    if (colors.frame) document.documentElement.style.setProperty("--accent", colors.frame);
    if (colors.tab_background_text) document.documentElement.style.setProperty("--accent-text", colors.tab_background_text);
  } catch (error) {
    console.error("MediaGrab theme lookup failed:", error.message);
  }
}

if (api.theme && api.theme.onUpdated) {
  api.theme.onUpdated.addListener(() => {
    applyBrowserTheme().catch(() => {});
  });
}

function renderRules(rules) {
  rulesList.replaceChildren();
  for (const rule of rules) {
    const row = document.createElement("div");
    row.className = "rule-row";
    const label = document.createElement("span");
    label.textContent = `${rule.action} · ${rule.pattern}`;
    const remove = document.createElement("button");
    remove.className = "rule-remove";
    remove.textContent = "×";
    remove.title = "Remove rule";
    remove.addEventListener("click", async () => {
      const next = (await loadRules()).filter((item) => item !== rule);
      await saveRules(next);
      activeRules = next;
      renderRules(next);
      scanButton.click();
    });
    row.append(label, remove);
    rulesList.append(row);
  }
}

document.getElementById("add-rule").addEventListener("click", async () => {
  const pattern = rulesInput.value.trim();
  if (!pattern) return;
  const action = document.getElementById("rule-action").value;
  const rules = await loadRules();
  rules.push({pattern, action, enabled: true, scope: "host"});
  await saveRules(rules);
  activeRules = rules;
  rulesInput.value = "";
  renderRules(rules);
  scanButton.click();
});

if (api.storage && api.storage.onChanged) {
  api.storage.onChanged.addListener((changes, areaName) => {
    if (areaName === "session" && changes[STORAGE_KEY]) {
      scanButton.click();
    }
  });
}

scanButton.addEventListener("click", async () => {
  scanButton.disabled = true;
  list.replaceChildren();
  downloadAllButton.hidden = true;
  statusNode.textContent = "Scanning…";
  try {
    const [tab] = await api.tabs.query({active: true, currentWindow: true});
    if (!tab || typeof tab.id !== "number") throw new Error("No active tab");
    const [resources, observed, meta] = await Promise.all([
      scanTab(tab.id), getObservedCandidates(tab.id), readPageMeta(tab.id)
    ]);
    pageMeta = meta || {title: "", thumbnail: "", duration: 0, width: 0, height: 0};
    const found = new Map();
    for (const item of observed) {
      const kind = item.kind || classify(item.url);
      if (kind) found.set(item.url, {kind, priority: priorityFor(kind), observed: true,
        filename: typeof item.filename === "string" ? item.filename : "",
        size: Number.isSafeInteger(item.size) ? item.size : null,
        language: typeof item.language === "string" ? item.language : null});
    }
    for (const item of resources) {
      if (!item || typeof item.url !== "string") continue;
      const kind = classify(item.url, item.hint);
      if (!kind || found.has(item.url)) continue;
      found.set(item.url, {kind, priority: priorityFor(kind), observed: false});
    }
    const sorted = [...found.entries()].sort((a, b) => a[1].priority - b[1].priority);
    for (const [url, item] of sorted.slice(0, MAX_CANDIDATES)) addCandidate(url, item, tab.id);
    applyCandidateFilter();
    statusNode.textContent = sorted.length
      ? sorted.length + " detected · " + sorted.filter(([, item]) => item.observed).length + " from live capture"
      : "No media found on this page yet.";
  } catch (error) {
    statusNode.textContent = "Scan unavailable on this page.";
    console.error("MediaGrab scan failed:", error.message);
  } finally {
    scanButton.disabled = false;
  }
});

loadRules().then((rules) => {
  activeRules = rules;
  renderRules(rules);
  scanButton.click();
}).catch(() => {});
showIgnored.addEventListener("change", () => scanButton.click());
applyBrowserTheme().catch(() => {});
refreshQueueStatus().catch(() => {});
setInterval(() => { refreshQueueStatus().catch(() => {}); }, 5000);

downloadAllButton.addEventListener("click", async () => {
  const cards = [...list.children].filter((node) => !node.hidden);
  if (!cards.length) {
    statusNode.textContent = "Nothing to download on this tab.";
    return;
  }
  downloadAllButton.disabled = true;
  const batch = `batch-${Date.now()}`;
  const items = cards.map((node) => ({
    url: node.dataset.url,
    title: node.dataset.title,
    format: node.dataset.format
  }));
  try {
    const response = await sendNativeMessage({version: 1, type: "add-batch", batch, items});
    statusNode.textContent = response && response.ok
      ? `Sent ${items.length} to MediaGrab as one batch`
      : "Batch handoff failed. Is MediaGrab running?";
  } catch (error) {
    statusNode.textContent = "Batch handoff failed. Is MediaGrab running?";
    console.error("MediaGrab batch handoff failed:", error.message);
  }
  downloadAllButton.disabled = false;
});
