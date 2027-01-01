/* Continuous, passive media discovery for dynamic players and server switches. */
(() => {
  const api = globalThis.browser || globalThis.chrome;
  if (!api?.runtime?.sendMessage) return;
  const MAX_ITEMS = 120;
  const MAX_URL_LENGTH = 4096;
  const MAX_SCRIPT_CHARS = 512 * 1024;
  const sent = new Set();
  let scheduled = false;

  function normalize(raw) {
    if (typeof raw !== "string" || !raw.trim() || raw.length > MAX_URL_LENGTH) return "";
    try {
      const url = new URL(raw.trim(), document.baseURI);
      if (!/^https?:$/.test(url.protocol) || url.username || url.password) return "";
      return url.href;
    } catch { return ""; }
  }

  function kindFor(url, hint = "") {
    const path = (() => { try { return new URL(url).pathname.toLowerCase(); } catch { return ""; } })();
    if (hint === "subtitle" || /subtitle|caption|texttrack/i.test(hint)) return "subtitle";
    if (/\.m3u8$/.test(path)) return "hls";
    if (/\.mpd$/.test(path)) return "dash";
    if (/\.(vtt|srt|ass|ssa|ttml|dfxp)$/.test(path)) return "subtitle";
    if (/\.(mp3|m4a|aac|ogg|oga|opus|wav|flac|weba|wma)$/.test(path) || /audio/i.test(hint)) return "audio";
    if (/\.(mp4|m4v|webm|mkv|mov|ogv|3gp|3g2|avi|flv|wmv|f4v)$/.test(path) || /video/i.test(hint)) return "video";
    return "";
  }

  function add(raw, hint = "", label = "", language = "") {
    const url = normalize(raw);
    if (!url || sent.has(url)) return;
    const kind = kindFor(url, hint);
    if (!kind) return;
    sent.add(url);
    if (sent.size > 1500) {
      const first = sent.values().next().value;
      sent.delete(first);
    }
    pending.push({url, kind, label: String(label || "").slice(0, 100), language: String(language || "").slice(0, 24)});
    if (pending.length >= MAX_ITEMS) flush();
  }

  let pending = [];
  let flushTimer = null;
  function flush() {
    if (!pending.length) return;
    const candidates = pending.splice(0, MAX_ITEMS);
    try {
      const result = api.runtime.sendMessage({
        type: "mediagrab:page-media",
        pageUrl: location.href,
        candidates
      });
      if (result && typeof result.catch === "function") result.catch(() => {});
    } catch {}
    if (pending.length) flushTimer = setTimeout(flush, 100);
  }

  let lastPageChangeAt = 0;
  function notifyPageChange() {
    const now = Date.now();
    if (now - lastPageChangeAt < 700) return;
    lastPageChangeAt = now;
    try {
      const result = api.runtime.sendMessage({
        type: "mediagrab:page-change",
        pageUrl: location.href
      });
      if (result && typeof result.catch === "function") result.catch(() => {});
    } catch {}
  }

  function isServerControl(element) {
    if (!element || typeof element.getAttribute !== "function") return false;
    const marker = [
      element.id, element.className, element.getAttribute("name"),
      element.getAttribute("title"), element.getAttribute("aria-label"),
      element.getAttribute("data-server"), element.getAttribute("data-server-id"),
      element.textContent
    ].filter(value => typeof value === "string").join(" ").slice(0, 1200);
    return /(?:server|mirror|embed|player|source|host|stream)/i.test(marker);
  }

  const observedEventTargets = new WeakSet();
  function watchEventTarget(target, events) {
    if (!target || typeof target.addEventListener !== "function" || observedEventTargets.has(target)) return;
    observedEventTargets.add(target);
    for (const eventName of events) {
      target.addEventListener(eventName, () => {
        if (["loadstart", "emptied", "addtrack", "removetrack", "change"].includes(eventName)) notifyPageChange();
        scheduleScan();
      }, true);
    }
  }

  function scanDom() {
    const media = document.querySelectorAll("video, audio, source, track");
    const mediaEvents = ["loadstart", "emptied", "durationchange", "loadedmetadata", "playing",
      "canplay", "addtrack", "removetrack", "change", "error"];
    for (const element of Array.from(media).slice(0, 300)) {
      if (/^(?:VIDEO|AUDIO)$/.test(element.tagName || "")) {
        watchEventTarget(element, mediaEvents);
        try {
          watchEventTarget(element.audioTracks, ["addtrack", "removetrack", "change"]);
          watchEventTarget(element.textTracks, ["addtrack", "removetrack", "change"]);
        } catch {}
      }
      const tag = element.tagName.toLowerCase();
      const hint = tag === "audio" ? "audio" : tag === "track" ? "subtitle" : "video";
      add(element.currentSrc || element.getAttribute("src"), hint,
        element.getAttribute("label") || element.getAttribute("title") || "",
        element.getAttribute("srclang") || element.getAttribute("lang") || "");
      if (tag === "video" || tag === "audio") {
        for (const child of Array.from(element.querySelectorAll("source, track")).slice(0, 40)) {
          const childTag = child.tagName.toLowerCase();
          add(child.getAttribute("src"), childTag === "track" ? "subtitle" : hint,
            child.getAttribute("label") || "", child.getAttribute("srclang") || "");
        }
      }
    }

    // Server selectors often switch an iframe or player config without
    // changing the <video> element. Ask the popup scanner to rescan the whole
    // tab when those controls or embedded-page URLs change.
    const serverNodes = document.querySelectorAll(
      'iframe[src], frame[src], [data-server-url], [data-embed-url], [data-iframe-url], [data-player-url], [data-server], [data-server-id], button, [role="button"], [role="tab"]'
    );
    for (const element of Array.from(serverNodes).slice(0, 300)) {
      if (isServerControl(element) ||
          element.matches("iframe[src], frame[src], [data-server-url], [data-embed-url], [data-iframe-url], [data-player-url]")) {
        notifyPageChange();
        break;
      }
    }

    const configNodes = document.querySelectorAll(
      "[data-src], [data-file], [data-url], [data-hls], [data-mp4], [data-dash], [data-source], [data-sources], [data-video], [data-video-src], [data-video-url], [data-stream], [data-media], [data-setup], [data-config], [flashvars]"
    );
    for (const element of Array.from(configNodes).slice(0, 300)) {
      for (const name of ["src", "data-src", "data-file", "data-url", "data-hls", "data-mp4",
        "data-dash", "data-source", "data-video-src", "data-video-url", "data-stream", "data-media", "flashvars"]) {
        add(element.getAttribute(name));
      }
    }

    let budget = MAX_SCRIPT_CHARS;
    for (const script of Array.from(document.querySelectorAll("script:not([src])")).slice(0, 80)) {
      if (budget <= 0) break;
      let source = script.textContent || "";
      if (!source) continue;
      if (source.length > budget) source = source.slice(0, budget);
      budget -= source.length;
      source = source.replaceAll("\\/", "/").replaceAll("\\u002f", "/");
      const urls = /["']((?:https?:\/\/|\.?\.?\/)[^"'\s<>\\]{1,2048})["']/gi;
      for (const match of source.matchAll(urls)) {
        const prefix = source.slice(Math.max(0, match.index - 220), match.index);
        if (!/(?:video|audio|source|stream|file|hls|dash|subtitle|caption|player|playlist)/i.test(prefix)) continue;
        add(match[1]);
      }
    }
  }

  function scanPerformance() {
    for (const entry of performance.getEntriesByType("resource").slice(-600)) {
      add(entry.name, entry.initiatorType === "audio" ? "audio" : entry.initiatorType === "video" ? "video" : "");
    }
  }

  function scheduleScan() {
    if (scheduled) return;
    scheduled = true;
    setTimeout(() => {
      scheduled = false;
      scanDom();
      scanPerformance();
      flush();
    }, 180);
  }

  try {
    const observer = new MutationObserver(records => {
      for (const record of records) {
        if (record.type === "attributes") {
          if ((record.attributeName === "src" && /^(?:IFRAME|FRAME)$/.test(record.target?.tagName || "")) ||
              /^(?:data-server-url|data-embed-url|data-iframe-url|data-player-url|data-server|data-server-id)$/.test(record.attributeName || "")) {
            notifyPageChange();
          }
          const element = record.target;
          add(element.currentSrc || element.getAttribute(record.attributeName), element.tagName === "AUDIO" ? "audio" : "");
        }
      }
      scheduleScan();
    });
    observer.observe(document.documentElement || document, {
      subtree: true, childList: true, attributes: true,
      attributeFilter: ["src", "data-src", "data-file", "data-url", "data-hls", "data-mp4", "data-dash", "data-source", "data-video-src", "data-video-url", "data-server-url", "data-embed-url", "data-iframe-url", "data-player-url", "data-server", "data-server-id"]
    });
  } catch {}

  try {
    const observer = new PerformanceObserver(() => scheduleScan());
    observer.observe({type: "resource", buffered: true});
  } catch {}

  scheduleScan();
  document.addEventListener("click", event => {
    let element = event.target;
    for (let depth = 0; element && depth < 6; depth++, element = element.parentElement) {
      if (isServerControl(element)) {
        notifyPageChange();
        break;
      }
    }
  }, true);
  document.addEventListener("mediagrab:hls-state-change", () => {
    notifyPageChange();
    scheduleScan();
  }, true);
  document.addEventListener("loadstart", scheduleScan, true);
  document.addEventListener("emptied", scheduleScan, true);
  document.addEventListener("addtrack", scheduleScan, true);
  document.addEventListener("removetrack", scheduleScan, true);
  document.addEventListener("change", scheduleScan, true);
  document.addEventListener("loadedmetadata", scheduleScan, true);
  document.addEventListener("playing", scheduleScan, true);
  document.addEventListener("load", scheduleScan, true);
})();
