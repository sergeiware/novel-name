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

function boot({ installed = false } = {}) {
  const elements = new Map();
  const events = {};
  const sources = [];
  const calls = [];
  const registrations = [];
  const world = { data: snapshot(), fails: false, saveStatus: 200, sources, calls, registrations };
  const element = (id = "") => ({
    id, innerHTML: "", textContent: "", options: [], dataset: {},
    relList: { supports: () => true },
    classList: { add() {}, remove() {}, toggle() {} },
    setAttribute(name, value) { this[name] = value; },
    querySelectorAll(selector) {
      const classes = { ".mini-act": "mini-act", "[data-speak]": "btn-sm", ".chip": "chip" };
      if (!classes[selector]) return [];
      const matches = [...this.innerHTML.matchAll(/<button\b([^>]+)>/g)];
      return matches.filter(([, attrs]) => attrs.includes(classes[selector])).map(([, attrs]) => {
        const node = element();
        for (const [, key, value] of attrs.matchAll(/data-([\w-]+)="([^"]*)"/g)) node.dataset[key] = value;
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
  const win = {
    location: { pathname: "/novel-name/", search: "", href: doc.baseURI },
    scrollY: 0, scrollTo() {}, history: { replaceState() {} },
    matchMedia: () => ({ matches: installed }),
    addEventListener: doc.addEventListener, removeEventListener() {},
  };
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
  runInNewContext(bundle, { document: doc, window: win, location: { origin: "http://app.invalid", href: doc.baseURI }, navigator: { serviceWorker: { register: (...args) => registrations.push(args) } }, EventSource: Source, fetch, Response, URL, URLSearchParams, Date, Set, Map, setInterval, clearInterval, setTimeout, clearTimeout, console });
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
  expect(page.get("liveStatus").textContent).toContain("Stale");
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
  expect(page.get("liveStatus").textContent).not.toContain("Stale");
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
