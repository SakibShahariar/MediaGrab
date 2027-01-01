const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const ROOT = path.resolve(__dirname, "..");

for (const browserName of ["chromium", "firefox"]) {
  test(browserName + ": observes player source changes without reopening the scanner", () => {
    const sent = [];
    const timers = [];
    const documentListeners = new Map();
    let mutationCallback = null;
    const mediaListeners = new Map();
    const textTrackListeners = new Map();
    const audioTrackListeners = new Map();
    const textTracks = {
      addEventListener(name, callback) { textTrackListeners.set(name, callback); },
      fire(name) { textTrackListeners.get(name)?.(); }
    };
    const audioTracks = {
      addEventListener(name, callback) { audioTrackListeners.set(name, callback); },
      fire(name) { audioTrackListeners.get(name)?.(); }
    };
    const subtitleTrack = {
      tagName: "TRACK",
      currentSrc: "",
      getAttribute(name) { return name === "src" ? "https://cdn-a.example.test/captions/en/index.m3u8" : name === "srclang" ? "en" : null; },
      querySelectorAll() { return []; }
    };
    const video = {
      tagName: "VIDEO",
      currentSrc: "https://cdn-a.example.test/first.mp4",
      audioTracks, textTracks,
      addEventListener(name, callback) { mediaListeners.set(name, callback); },
      getAttribute(name) { return name === "src" ? this.currentSrc : null; },
      querySelectorAll() { return []; }
    };
    const document = {
      baseURI: "https://watch.example.test/title/42",
      documentElement: {},
      querySelectorAll(selector) {
        if (selector === "video, audio, source, track") return [video, subtitleTrack];
        return [];
      },
      addEventListener(name, callback) { documentListeners.set(name, callback); }
    };
    class MutationObserver {
      constructor(callback) { mutationCallback = callback; }
      observe() {}
    }
    class PerformanceObserver {
      constructor() {}
      observe() {}
    }
    const api = {runtime: {sendMessage(message) { sent.push(message); return Promise.resolve({ok: true}); }}};
    const context = {
      browser: api, document, location: {href: document.baseURI},
      performance: {getEntriesByType() { return []; }},
      URL, Date, Array, Set, Map, String, Number, RegExp, Math, Promise,
      MutationObserver, PerformanceObserver,
      setTimeout(callback) { timers.push(callback); return timers.length; },
      clearTimeout() {}
    };
    const file = path.join(ROOT, "browser-extension", browserName, "media-observer.js");
    const source = fs.readFileSync(file, "utf8");
    vm.runInNewContext(source, context, {filename: file});
    assert.equal(timers.length, 1);
    timers.shift()();
    assert.equal(sent.length, 1);
    assert.equal(sent[0].candidates[0].url, "https://cdn-a.example.test/first.mp4");
    const subtitleCandidate = sent[0].candidates.find(item =>
      item.url === "https://cdn-a.example.test/captions/en/index.m3u8");
    assert.equal(subtitleCandidate.kind, "subtitle",
      "a subtitle track URL ending in .m3u8 must retain its subtitle role");
    assert.ok(mediaListeners.has("loadstart"), "media load lifecycle is observed");
    assert.ok(textTrackListeners.has("addtrack"), "text track additions are observed");
    assert.ok(audioTrackListeners.has("change"), "audio track changes are observed");

    documentListeners.get("mediagrab:hls-state-change")();
    assert.equal(timers.length, 1, "hls.js state changes schedule a player rescan");
    timers.shift()();
    assert.ok(sent.some(item => item.type === "mediagrab:page-change"),
      "hls.js state changes notify the popup to reinspect live player tracks");

    textTracks.fire("addtrack");
    assert.equal(timers.length, 1, "a newly available subtitle track schedules a rescan");
    timers.shift()();
    assert.ok(sent.some(item => item.type === "mediagrab:page-change"),
      "track changes notify the popup to reinspect player metadata");

    video.currentSrc = "https://cdn-b.example.test/second.mp4";
    mutationCallback([{type: "attributes", target: video, attributeName: "src"}]);
    assert.equal(timers.length, 1);
    timers.shift()();
    assert.equal(sent.filter(item => item.type === "mediagrab:page-media").length, 2,
      "a player source change emits another media observation");
    assert.equal(sent.find(item => item.candidates?.[0]?.url === "https://cdn-b.example.test/second.mp4").type,
      "mediagrab:page-media");
  });

  test(browserName + ": installs the observer in every HTTP(S) frame", () => {
    const manifest = JSON.parse(fs.readFileSync(
      path.join(ROOT, "browser-extension", browserName, "manifest.json"), "utf8"));
    const observer = (manifest.content_scripts || []).find(item =>
      Array.isArray(item.js) && item.js.includes("media-observer.js"));
    assert.ok(observer, "the continuous observer is registered");
    assert.equal(observer.all_frames ?? observer.allFrames, true);
    assert.equal(observer.run_at || observer.runAt, "document_start");
  });
}
