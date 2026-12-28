import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { runInNewContext } from "node:vm";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const root = resolve(import.meta.dirname, "../..");
const html = readFileSync(resolve(root, "dist/index.html"), "utf8");
const script = html.match(/<script[^>]*src="([^"]+)"/)[1];
const bundle = readFileSync(resolve(root, "dist", script.replace("/novel-name/", "")), "utf8");
const candidate = (name, score = 85) => ({ name, queue_score: score, rank: 1, length: name.length, syllables: 2, rationale: "A useful name", stage_status: "verified_clean" });
const queue = (names) => ({ queue: names.map((name) => candidate(name)), stats: { waiting_count: names.length, model: {} }, reason_tags: [{ id: "too_long", label: "Too long" }] });
const snapshot = (names = ["kestrel", "caldera"]) => ({ projects: [{ slug: "demo", waiting_count: names.length }, { slug: "empty", waiting_count: 0 }], reviews: {
  demo: { ranked: queue(names), filtered: queue([...names, "unjudged"]), candidates: [], history: [] },
  empty: { ranked: queue([]), filtered: queue([]), candidates: [], history: [] },
} });

function boot({ installed = false, speech = false, search = "" } = {}) {
  const elements = new Map();
  const events = {};
  const sources = [];
  const calls = [];
  const registrations = [];
  const world = { data: snapshot(), fails: false, saveStatus: 200, sources, calls, registrations };
  const element = (id = "") => ({
    id, tagName: "BUTTON", innerHTML: "", textContent: "", options: [], dataset: {},
    relList: { supports: () => true },
    classList: { add() {}, remove() {}, toggle() {} },
    setAttribute(name, value) { this[name] = value; },
    querySelectorAll(selector) {
      const classes = { ".mini-act": "mini-act", "[data-speak]": "data-speak=", ".chip": "chip", "[data-select-index]": "data-select-index=" };
      if (!classes[selector]) return [];
      if (this.cachedHtml !== this.innerHTML) { this.cachedHtml = this.innerHTML; this.cachedNodes = {}; }
      if (this.cachedNodes[selector]) return this.cachedNodes[selector];
      const matches = [...this.innerHTML.matchAll(/<button\b([^>]+)>/g)];
      return this.cachedNodes[selector] = matches.filter(([, attrs]) => attrs.includes(classes[selector])).map(([, attrs]) => {
        const id = attrs.match(/id="([^"]*)"/)?.[1];
        const node = id ? get(id) : element();
        for (const [, key, value] of attrs.matchAll(/data-([\w-]+)="([^"]*)"/g)) node.dataset[key.replace(/-([a-z])/g, (_, letter) => letter.toUpperCase())] = value;
        return node;
      });
    },
    querySelector: () => null,
    scrollIntoView() {}, focus() {}, setSelectionRange() {},
  });
  const get = (id) => {
    if (!elements.has(id)) elements.set(id, element(id));
    return elements.get(id);
  };
  const tabs = ["list", "candidates", "focus", "history"].map((view) => ({ ...element(), dataset: { view } }));
  const doc = {
    baseURI: "http://app.invalid/novel-name/", hidden: false, visibilityState: "visible",
    createElement: () => element(), getElementById: get, activeElement: null,
    querySelector: () => null,
    querySelectorAll: (selector) => {
      if (selector === ".tab") return tabs;
      if (selector === "[data-speak]") return get("mainView").querySelectorAll(selector);
      if (selector === "#reasonChips .chip") {
        world.reasonButtons = get("mainView").querySelectorAll(".chip");
        return world.reasonButtons;
      }
      return [];
    },
    addEventListener(type, fn) { (events[type] ??= []).push(fn); },
    removeEventListener() {},
  };
  class Source {
    constructor(url) { this.url = url; this.events = {}; sources.push(this); }
    addEventListener(type, fn) { this.events[type] = fn; }
    close() { this.closed = true; }
    emit(type, payload) { this.events[type]?.(payload ? { data: JSON.stringify(payload) } : {}); }
  }
  const utterances = [];
  world.utterances = utterances;
  const address = { origin: "http://app.invalid", href: doc.baseURI + search };
  world.address = address;
  const win = {
    location: { pathname: "/novel-name/", search, href: address.href },
    scrollY: 0, scrollTo() {}, history: { replaceState(_state, _title, url) { address.href = String(url); } },
    matchMedia: () => ({ matches: installed }),
    addEventListener: doc.addEventListener, removeEventListener() {},
  };
  if (speech) win.speechSynthesis = { cancel() {}, speak(u) { utterances.push(u); } };
  const fetch = async (url, init = {}) => {
    calls.push({ url, init, at: Date.now() });
    if (world.fails) throw new Error("offline");
    if (init.method === "POST") {
      const body = JSON.parse(init.body);
      const answer = { ...queue(["caldera"]), recorded: { id: "review-1" } };
      if (url.endsWith("/api/undo")) answer.queue = queue(["kestrel", "caldera"]).queue;
      return new Response(JSON.stringify(world.saveStatus === 200 ? answer : { error: "Save refused" }), { status: world.saveStatus });
    }
    return new Response(JSON.stringify({ data: world.data, age_seconds: 0 }));
  };
  runInNewContext(bundle, { SpeechSynthesisUtterance: class { constructor(text) { this.text = text; } }, document: doc, window: win, location: address, navigator: { serviceWorker: { register: (...args) => registrations.push(args) } }, EventSource: Source, fetch, Response, URL, URLSearchParams, Date, Set, Map, setInterval, clearInterval, setTimeout, clearTimeout, console });
  world.push = (data = world.data) => { world.data = data; sources.at(-1).emit("state", { data, age_seconds: 0 }); };
  world.open = () => sources.at(-1).emit("open");
  world.html = () => get("mainView").innerHTML;
  world.get = get;
  world.tabs = tabs;
  world.events = events;
  return world;
}

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

it("boots the real bundle, uses prefixed URLs and appends incoming names without reordering", () => {
  const page = boot();
  page.open(); page.push();
  page.push(snapshot(["meridian", "caldera", "kestrel"]));
  const text = page.html();
  expect(text.indexOf('data-candidate="kestrel"')).toBeLessThan(text.indexOf('data-candidate="caldera"'));
  expect(text.indexOf('data-candidate="caldera"')).toBeLessThan(text.indexOf('data-candidate="meridian"'));
  expect(page.sources[0].url).toBe("http://app.invalid/novel-name/api/events");
  expect(page.registrations).toEqual([]);
  expect(html).not.toMatch(/<style|style=|Refresh ranking|<script[^>]*>[^<\s]/);
});

it("changes projects, toggles filtered names, and reaches all tabs and the empty state", () => {
  const page = boot(); page.push();
  page.get("btnFiltered").onclick({ target: page.get("btnFiltered") });
  expect(page.html()).toContain("unjudged");
  page.get("btnFiltered").onclick({ target: page.get("btnFiltered") });
  expect(page.html()).not.toContain("unjudged");
  for (const tab of page.tabs) {
    tab.onclick();
    expect(page.html()).not.toBe("");
  }
  page.get("projectSelect").onchange({ target: { value: "empty" } });
  page.tabs[0].onclick();
  expect(page.html()).toContain("New names are being checked");
});

it("keeps the open tab and the filtered names in the address and opens them again", () => {
  const page = boot(); page.push();
  page.tabs[2].onclick();
  page.get("btnFiltered").onclick();
  expect(new URL(page.address.href).search).toBe("?view=focus&filtered=1");
  page.tabs[0].onclick();
  page.get("btnFiltered").onclick();
  expect(new URL(page.address.href).search).toBe("");

  const again = boot({ search: "?view=history&filtered=1" });
  expect(again.tabs.map((tab) => tab["aria-selected"])).toEqual(["false", "false", "false", "true"]);
  expect(again.get("btnFiltered").textContent).toBe("Hide filtered names");
  again.push();
  again.tabs[0].onclick();
  expect(again.html()).toContain("unjudged");
  const unknown = boot({ search: "?view=nothing" });
  expect(unknown.tabs[0]["aria-selected"]).toBe("true");
});

it("says that it is busy until names arrive or the connection is lost", async () => {
  expect(html).toContain('<main id="mainView" aria-busy="true">');
  const page = boot(); page.push();
  expect(page.get("mainView")["aria-busy"]).toBe("false");
  const lost = boot();
  lost.fails = true;
  lost.sources.at(-1).emit("error");
  expect(lost.get("mainView")["aria-busy"]).toBeUndefined();
  await vi.advanceTimersByTimeAsync(15000);
  expect(lost.get("liveStatus").textContent).toBe("Offline, nothing loaded yet");
  expect(lost.get("mainView")["aria-busy"]).toBe("false");
});

it("saves a keyboard verdict immediately and undoes it through the real handlers", async () => {
  const page = boot(); page.push();
  const key = (key) => page.events.keydown[0]({ key, target: {}, preventDefault() {} });
  key("y");
  expect(page.html()).not.toContain('data-candidate="kestrel"');
  await vi.advanceTimersByTimeAsync(1);
  expect(page.calls[0].url).toBe("http://app.invalid/novel-name/api/answer");
  expect(JSON.parse(page.calls[0].init.body)).toMatchObject({ name: "kestrel", action: "like", project: "demo" });
  page.get("btnUndo").onclick();
  expect(page.html()).toContain('data-candidate="kestrel"');
  await vi.advanceTimersByTimeAsync(1);
  expect(page.calls[1].url).toBe("http://app.invalid/novel-name/api/undo");
  expect(JSON.parse(page.calls[1].init.body).review_id).toBe("review-1");
});

it("restores the row and reports a failed save", async () => {
  const page = boot(); page.push(); page.saveStatus = 403;
  page.events.keydown[0]({ key: "n", target: {}, preventDefault() {} });
  await vi.advanceTimersByTimeAsync(1);
  expect(page.html()).toContain('data-candidate="kestrel"');
  expect(page.get("toast").textContent).toBe("Save refused");
  expect(page.get("btnUndo").disabled).toBe(true);
});

it("shows age, polls after stream loss, backs off on errors and resumes SSE", async () => {
  const page = boot(); page.open(); page.push();
  await vi.advanceTimersByTimeAsync(2000);
  expect(page.get("liveStatus").textContent).toContain("2 s ago");
  page.sources.at(-1).emit("error");
  await vi.advanceTimersByTimeAsync(14999);
  expect(page.calls).toHaveLength(0);
  page.fails = true;
  await vi.advanceTimersByTimeAsync(1);
  expect(page.calls).toHaveLength(1);
  expect(page.get("liveStatus").textContent).toMatch(/^Offline, updated /);
  expect(page.html()).toContain("kestrel");
  await vi.advanceTimersByTimeAsync(1000);
  expect(page.calls).toHaveLength(2);
  await vi.advanceTimersByTimeAsync(1999);
  expect(page.calls).toHaveLength(2);
  await vi.advanceTimersByTimeAsync(1);
  expect(page.calls).toHaveLength(3);
  page.fails = false;
  page.sources.at(-1).emit("open");
  page.push();
  expect(page.get("liveStatus").textContent).toBe("Live, updated 0 s ago");
});

it("coalesces return events and enables pull-down only in installed mode", async () => {
  const page = boot(); page.push();
  expect(page.events.touchstart).toBeUndefined();
  page.events.visibilitychange[0]();
  page.events.pageshow[0]({ persisted: true });
  page.events.online[0]();
  await vi.advanceTimersByTimeAsync(1);
  expect(page.calls).toHaveLength(1);
  const installed = boot({ installed: true }); installed.push();
  installed.events.touchstart[0]({ touches: [{ clientY: 0 }] });
  installed.events.touchend[0]({ changedTouches: [{ clientY: 90 }] });
  await vi.advanceTimersByTimeAsync(1);
  expect(installed.calls).toHaveLength(1);
});

it("keeps note drafts and selected reason tags through a live update and saves them", async () => {
  const page = boot(); page.push(); page.tabs[2].onclick();
  page.get("noteInput").value = "A useful note";
  page.get("noteInput").oninput();
  page.reasonButtons[0].onclick();
  expect(page.reasonButtons[0]["aria-pressed"]).toBe("true");
  page.push(snapshot(["caldera", "kestrel", "meridian"]));
  expect(page.html()).toContain('value="A useful note"');
  page.events.keydown[0]({ key: "m", target: {}, preventDefault() {} });
  await vi.advanceTimersByTimeAsync(1);
  expect(JSON.parse(page.calls[0].init.body)).toMatchObject({ name: "kestrel", action: "maybe", feedback_note: "A useful note", reason_tags: ["too_long"] });
  page.get("btnUndo").onclick();
  await vi.advanceTimersByTimeAsync(1);
  page.tabs[0].onclick();
  expect(page.html()).toContain('value="A useful note"');
  expect(page.html().indexOf('data-candidate="kestrel"')).toBeLessThan(page.html().indexOf('data-candidate="caldera"'));
});

it("rolls back a refused undo and lets the reviewer retry", async () => {
  const page = boot(); page.push();
  page.events.keydown[0]({ key: "y", target: {}, preventDefault() {} });
  await vi.advanceTimersByTimeAsync(1);
  page.saveStatus = 403;
  page.get("btnUndo").onclick();
  expect(page.html()).toContain('data-candidate="kestrel"');
  await vi.advanceTimersByTimeAsync(1);
  expect(page.html()).not.toContain('data-candidate="kestrel"');
  expect(page.get("btnUndo").disabled).toBe(false);
  page.saveStatus = 200;
  page.get("btnUndo").onclick();
  await vi.advanceTimersByTimeAsync(1);
  expect(page.html()).toContain('data-candidate="kestrel"');
});

it("caps failed-read backoff at the declaration's maximum", async () => {
  const page = boot(); page.open(); page.push(); page.fails = true;
  page.sources.at(-1).emit("error");
  await vi.advanceTimersByTimeAsync(15000);
  let count = 1;
  for (const delay of [1000, 2000, 4000, 8000, 16000, 32000, 64000, 128000, 256000, 300000, 300000]) {
    await vi.advanceTimersByTimeAsync(delay - 1);
    expect(page.calls).toHaveLength(count);
    await vi.advanceTimersByTimeAsync(1);
    expect(page.calls).toHaveLength(++count);
  }
});


it("selects each ranked row with a native button and leaves button activation to the browser", async () => {
  const page = boot(); page.push();
  expect(page.html()).toMatch(/<button[^>]*aria-current="true"[^>]*data-select-index="0"[^>]*>kestrel<\/button>/);
  expect(page.html()).toMatch(/<button[^>]*aria-current="false"[^>]*data-select-index="1"[^>]*>caldera<\/button>/);
  const buttons = page.get("mainView").querySelectorAll("[data-select-index]");
  for (const key of [" ", "Enter"]) {
    const preventDefault = vi.fn();
    page.events.keydown[0]({ key, target: buttons[1], preventDefault });
    expect(preventDefault).not.toHaveBeenCalled();
  }
  buttons[1].onclick();
  page.events.keydown[0]({ key: "y", target: {}, preventDefault() {} });
  await vi.advanceTimersByTimeAsync(1);
  expect(JSON.parse(page.calls[0].init.body).name).toBe("caldera");
});

it("ignores page shortcuts while typing in fields or editable text", () => {
  const page = boot(); page.push();
  for (const target of [{ tagName: "INPUT" }, { tagName: "TEXTAREA" }, { tagName: "SELECT" }, { isContentEditable: true }]) {
    for (const key of ["ArrowDown", "ArrowUp", "j", "k", "y", "m", "n", "f", " ", "z"]) {
      const preventDefault = vi.fn();
      page.events.keydown[0]({ key, target, preventDefault });
      expect(preventDefault).not.toHaveBeenCalled();
    }
  }
  expect(page.calls).toHaveLength(0);
  expect(page.html()).toContain('data-candidate="kestrel"');
});

it("reports speech playback and resets its pressed state on completion and failure", () => {
  const page = boot({ speech: true }); page.push(); page.tabs[2].onclick();
  const listen = page.get("btnSpeak");
  expect(listen["aria-pressed"]).toBe("false");
  listen.onclick();
  expect(page.get("toast").textContent).toBe("Speaking kestrel");
  expect(listen["aria-pressed"]).toBe("true");
  expect(page.utterances[0].text).toBe("kestrel");
  page.utterances[0].onend();
  expect(listen["aria-pressed"]).toBe("false");
  page.get("btnSpeakSlow").onclick();
  expect(page.get("btnSpeakSlow")["aria-pressed"]).toBe("true");
  expect(page.utterances[1].rate).toBe(0.7);
  page.utterances[1].onerror();
  expect(page.get("btnSpeakSlow")["aria-pressed"]).toBe("false");
  expect(page.get("toast").textContent).toBe("This device cannot speak");
});

it("reports unavailable speech in plain language", () => {
  const page = boot(); page.push();
  page.get("mainView").querySelectorAll("[data-speak]")[0].onclick({ stopPropagation() {} });
  expect(page.get("toast").textContent).toBe("This device cannot speak");
});

it("describes live, polling, offline and initial status without machine words", async () => {
  const page = boot();
  await vi.advanceTimersByTimeAsync(1000);
  expect(page.get("liveStatus").textContent).toBe("Loading names…");
  page.open(); page.push();
  await vi.advanceTimersByTimeAsync(10000);
  expect(page.get("liveStatus").textContent).toBe("Live, updated 10 s ago");
  page.sources.at(-1).emit("error");
  expect(page.get("liveStatus").textContent).toBe("Checking every 15 s, updated 10 s ago");
  page.fails = true;
  await vi.advanceTimersByTimeAsync(15000);
  expect(page.get("liveStatus").textContent).toBe("Offline, updated 25 s ago");
});

it("humanizes status, verdict and reason values without changing stored reason ids", () => {
  const page = boot();
  const data = snapshot();
  const project = data.reviews.demo;
  project.ranked.queue[0].receipts = { package_registry: { status: "soft_collision" } };
  project.ranked.stats.model.status = "not_ready";
  project.ranked.reason_tags[0].label = "too_long";
  project.candidates = [{ ...candidate("meridian"), verdict: "needs_review", reason_tags: ["too_long"] }];
  project.history = [{ name: "meridian", verdict: "not_tested", reason_tags: ["too_long"] }];
  page.push(data);
  expect(page.html()).toContain("dictation: not tested");
  expect(page.html()).toContain("package registry: soft collision");
  expect(page.get("statsBar").innerHTML).toContain("not ready");
  page.tabs[2].onclick();
  expect(page.html()).toContain("verified clean");
  expect(page.html()).toContain('data-reason="too_long">too long</button>');
  page.tabs[1].onclick();
  expect(page.html()).toContain("needs review");
  expect(page.html()).toContain(">too long</span>");
  page.tabs[3].onclick();
  expect(page.html()).toContain("not tested");
  expect(page.html()).toContain(">too long</span>");
});


it("shares speech state across list and candidate controls and live redraws", () => {
  const page = boot({ speech: true }); page.push();
  let button = page.get("mainView").querySelectorAll("[data-speak]")[0];
  button.onclick();
  expect(button["aria-pressed"]).toBe("true");
  const data = snapshot();
  data.reviews.demo.candidates = [candidate("kestrel")];
  page.push(data);
  button = page.get("mainView").querySelectorAll("[data-speak]")[0];
  expect(button["aria-pressed"]).toBe("true");
  page.tabs[1].onclick();
  button = page.get("mainView").querySelectorAll("[data-speak]")[0];
  expect(button["aria-pressed"]).toBe("true");
  button.onclick();
  page.utterances[0].onend();
  expect(button["aria-pressed"]).toBe("true");
  page.utterances[1].onend();
  expect(button["aria-pressed"]).toBe("false");
});

it("keeps page navigation and playback shortcuts outside controls", () => {
  const page = boot({ speech: true }); page.push();
  const key = (key) => page.events.keydown[0]({ key, target: {}, preventDefault() {} });
  for (const navigation of ["ArrowDown", "ArrowUp", "j", "k"]) {
    key(navigation); key(" ");
  }
  expect(page.utterances.map((u) => u.text)).toEqual(["caldera", "kestrel", "caldera", "kestrel"]);
});
