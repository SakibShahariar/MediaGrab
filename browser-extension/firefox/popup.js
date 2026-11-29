/* Page scan + automatic per-session media response detection. */
const api = typeof browser !== "undefined" ? browser : chrome;
const HOST_NAME = "io.github.sakibshahariar.mediagrab";
const STORAGE_KEY = "mediagrabDetectedCandidates";
const scanButton = document.getElementById("scan");
const statusNode = document.getElementById("status");
const list = document.getElementById("candidates");
const filterInput = document.getElementById("candidate-filter");
const queueStatus = document.getElementById("queue-status");
const MAX_CANDIDATES = 40;
let pageMeta = {title: "", thumbnail: ""};

function classify(url, hint = "", mime = "") {
  let parsed;
  try { parsed = new URL(url); } catch { return null; }
  if (!/^https?:$/.test(parsed.protocol) || parsed.username || parsed.password) return null;
  const path = parsed.pathname.toLowerCase();
  const contentType = mime.split(";", 1)[0].trim().toLowerCase();
  if (path.endsWith(".m3u8") || /mpegurl/.test(contentType)) return "HLS playlist";
  if (path.endsWith(".mpd") || contentType.includes("dash+xml")) return "DASH manifest";
  if (/\.(vtt|srt|ass|ssa|ttml|dfxp)$/.test(path) || contentType.includes("text/vtt")) return "Subtitle file";
  if (/\.(mp4|m4v|mkv|webm|mov|ogv|avi|mpeg|mpg)$/.test(path) || contentType.startsWith("video/")) return "Video file";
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

function sendNative(url, type = "add-candidate") {
  return sendNativeMessage({version: 1, type, url, title: pageMeta.title || undefined});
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
  } catch (error) {
    queueStatus.textContent = "Offline";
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
    pt: "Portuguese", ja: "Japanese", ko: "Korean", zh: "Chinese", ru: "Russian", ar: "Arabic", hi: "Hindi"};
  return names[code.toLowerCase()] || code.toUpperCase();
}

function candidateTitle(url, kind) {
  const parsed = new URL(url);
  const leaf = decodeURIComponent(parsed.pathname.split("/").filter(Boolean).pop() || parsed.host);
  if (/\.[a-z]{2,3}\.(?:srt|vtt|ass|ssa)$/i.test(leaf)) {
    const language = leaf.match(/\.([a-z]{2,3})\.[^.]+$/i)[1];
    return languageLabel(language) + " subtitles";
  }
  const stem = leaf
    .replace(/\.[a-z0-9]+$/i, "")
    .replace(/\.v\d+(?:_index\d*)?/i, "")
    .replace(/_(?:index|master|playlist|video)\d*$/i, "")
    .replace(/[_-]+/g, " ")
    .trim();
  if (stem && stem.length < 80 && !/^[0-9a-f]{16,}$/i.test(stem)) return stem;
  if (kind.includes("HLS")) return "HLS stream";
  if (kind.includes("DASH")) return "DASH stream";
  if (kind.includes("Subtitle")) return "Subtitles";
  return pageMeta.title || parsed.host;
}

function candidateContext(url) {
  const parsed = new URL(url);
  return [pageMeta.title, parsed.host].filter(Boolean).join(" · ") || parsed.host;
}

function readPageMeta(tabId) {
  return api.scripting.executeScript({
    target: {tabId},
    func: () => ({
      title: document.title || "",
      thumbnail: (document.querySelector('meta[property="og:image"]') || {}).content ||
        (document.querySelector('meta[name="twitter:image"]') || {}).content ||
        (document.querySelector("video[poster]") || {}).poster || ""
    })
  }).then((results) => (results && results[0] && results[0].result) || {title: "", thumbnail: ""});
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
          candidates.push({url: track.src, hint: "subtitle"});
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
  for (const node of list.children) {
    node.hidden = Boolean(query) && !node.dataset.search.includes(query);
  }
}

filterInput.addEventListener("input", applyCandidateFilter);

function addCandidate(url, item, tabId) {
  const node = document.createElement("li");
  node.className = "candidate card";
  const parsed = new URL(url);
  const chipText = formatChip(url, item.kind);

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

  const body = document.createElement("div");
  body.className = "candidate-body";
  const title = document.createElement("div");
  title.className = "title";
  title.textContent = candidateTitle(url, item.kind);
  const chip = document.createElement("span");
  chip.className = "format-chip";
  chip.textContent = chipText;
  title.append(chip);

  const context = document.createElement("div");
  context.className = "candidate-context";
  context.textContent = candidateContext(url);

  const display = document.createElement("div");
  display.className = "url";
  display.textContent = parsed.host;

  function makeAction(type, label, doneLabel, className) {
    const button = document.createElement("button");
    button.className = className;
    button.textContent = label;
    button.addEventListener("click", async () => {
      button.disabled = true;
      button.textContent = "Sending…";
      try {
        const response = await sendNative(url, type);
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

  const actions = document.createElement("div");
  actions.className = "actions";
  actions.append(
    makeAction("add-url", "Download", "Downloading", "download"),
    makeAction("add-candidate", "Review", "Sent", "review")
  );

  body.append(title, context, display, actions);
  node.append(thumb, body);
  node.dataset.search = (title.textContent + " " + context.textContent + " " + item.kind + " " + parsed.pathname).toLowerCase();
  list.append(node);
}

async function applyBrowserTheme() {
  try {
    if (!api.theme || !api.theme.getCurrent) return;
    const current = await api.theme.getCurrent();
    const colors = current && current.colors;
    if (!colors) return;
    const accent = colors.accent || colors.toolbar || colors.button_background;
    if (accent) document.documentElement.style.setProperty("--accent", accent);
    const accentText = colors.tab_background_text || colors.toolbar_text;
    if (accentText) document.documentElement.style.setProperty("--accent-text", accentText);
    if (colors.frame) document.documentElement.style.setProperty("--frame", colors.frame);
  } catch (error) {
    console.error("MediaGrab theme lookup failed:", error.message);
  }
}

async function showObservedCandidates() {
  try {
    const [tab] = await api.tabs.query({active: true, currentWindow: true});
    if (!tab || typeof tab.id !== "number") return;
    const [observed, meta] = await Promise.all([getObservedCandidates(tab.id), readPageMeta(tab.id)]);
    pageMeta = meta || {title: "", thumbnail: ""};
    if (!observed.length) return;
    for (const item of observed) {
      const kind = item.kind || classify(item.url);
      if (kind) addCandidate(item.url, {kind, priority: priorityFor(kind), observed: true}, tab.id);
    }
    statusNode.textContent = observed.length + " detected on this tab";
  } catch (error) {
    console.error("MediaGrab observed candidate load failed:", error.message);
  }
}

scanButton.addEventListener("click", async () => {
  scanButton.disabled = true;
  list.replaceChildren();
  statusNode.textContent = "Scanning…";
  try {
    const [tab] = await api.tabs.query({active: true, currentWindow: true});
    if (!tab || typeof tab.id !== "number") throw new Error("No active tab");
    const [resources, observed, meta] = await Promise.all([
      scanTab(tab.id), getObservedCandidates(tab.id), readPageMeta(tab.id)
    ]);
    pageMeta = meta || {title: "", thumbnail: ""};
    const found = new Map();
    for (const item of observed) {
      const kind = item.kind || classify(item.url);
      if (kind) found.set(item.url, {kind, priority: priorityFor(kind), observed: true});
    }
    for (const item of resources) {
      if (!item || typeof item.url !== "string") continue;
      const kind = classify(item.url, item.hint);
      if (!kind || found.has(item.url)) continue;
      found.set(item.url, {kind, priority: priorityFor(kind), observed: false});
    }
    const sorted = [...found.entries()].sort((a, b) => a[1].priority - b[1].priority);
    for (const [url, item] of sorted.slice(0, MAX_CANDIDATES)) addCandidate(url, item, tab.id);
    statusNode.textContent = sorted.length
      ? sorted.length + " found · " + sorted.filter(([, item]) => item.observed).length + " observed"
      : "No media found on this page.";
  } catch (error) {
    statusNode.textContent = "Scan unavailable on this page.";
    console.error("MediaGrab scan failed:", error.message);
  } finally {
    scanButton.disabled = false;
  }
});

applyBrowserTheme().catch(() => {});
showObservedCandidates().catch(() => {});
refreshQueueStatus().catch(() => {});
setInterval(() => { refreshQueueStatus().catch(() => {}); }, 5000);
