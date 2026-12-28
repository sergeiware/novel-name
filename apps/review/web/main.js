
import { createLiveClient, formatAge } from "@tailnet-app-kit/core/client";
import { attachPullToRefresh } from "@tailnet-app-kit/core/pull";
import "./style.css";
import { stableQueue } from "./queue.js";

const BASE = new URL(import.meta.env.BASE_URL, location.origin).href;
const api = (path) => new URL(path.replace(/^\//, ""), BASE).href;

const VIEWS = ["list", "candidates", "focus", "history"];
const opened = new URLSearchParams(window.location.search);

function rememberInAddress(key, value) {
  const url = new URL(location.href);
  if (value) url.searchParams.set(key, value);
  else url.searchParams.delete(key);
  window.history.replaceState({}, "", url);
}

let state = {
  projects: [],
  project: opened.get("project") || "",
  view: VIEWS.includes(opened.get("view")) ? opened.get("view") : "list",
  data: null,
  candidates: [],
  history: [],
  selectedReasons: new Set(),
  focusedIndex: 0,
  rowNotes: {},
  undoStack: [],
  inFlight: 0,
  syncGeneration: 0,
  snapshot: null,
  includeFiltered: opened.get("filtered") === "1",
  pendingAnsweredNames: new Set(),
};

function pendingNames() {
  const prefix = `${state.project}\0`;
  return new Set([...state.pendingAnsweredNames].filter((key) => key.startsWith(prefix)).map((key) => key.slice(prefix.length)));
}

function restoreFailedAnswer(entry) {
  state.undoStack = state.undoStack.filter((item) => item !== entry);
  if (entry.undone || state.project !== entry.project) return;
  const queue = state.data.queue;
  if (!queue.some((item) => item.name === entry.item.name)) queue.splice(Math.min(entry.index, queue.length), 0, entry.item);
  state.rowNotes[entry.item.name] = entry.note;
  state.selectedReasons = new Set(entry.reasons);
  const stats = state.data.stats;
  stats.waiting_count += 1;
  stats.reviewed_count = Math.max(0, stats.reviewed_count - 1);
  const counter = entry.action === "like" || entry.action === "yes" ? "liked_count" : entry.action === "maybe" ? "maybe_count" : "rejected_count";
  stats[counter] = Math.max(0, (stats[counter] || 0) - 1);
  render(false);
}

function restoreFailedUndo(entry) {
  entry.undone = false;
  state.undoStack.push(entry);
  if (state.project !== entry.project) return;
  state.data.queue = state.data.queue.filter((item) => item.name !== entry.item.name);
  state.data.stats.waiting_count = Math.max(0, state.data.stats.waiting_count - 1);
  state.data.stats.reviewed_count += 1;
  render(false);
}

function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove("show"), 2200);
}

function updateUndoButton() {
  const btn = document.getElementById("btnUndo");
  if (!btn) return;
  const count = state.undoStack.filter((e) => e.project === state.project).length;
  btn.disabled = count === 0;
  btn.innerHTML = count > 0
    ? `↩ Undo (${count}) <span class="kbd">Z</span>`
    : `↩ Undo <span class="kbd">Z</span>`;
}

let activeSpeech = null;

function updateSpeechButtons() {
  document.querySelectorAll("[data-speak]").forEach((button) => {
    const pressed = activeSpeech?.name === button.dataset.speak && activeSpeech.slow === (button.dataset.slow === "true");
    button.setAttribute("aria-pressed", String(pressed));
  });
}

function bindSpeechButtons() {
  document.querySelectorAll("[data-speak]").forEach((button) => {
    button.onclick = () => speak(button.dataset.speak, button.dataset.slow === "true");
  });
  updateSpeechButtons();
}

function speak(name, slow = false) {
  if (!window.speechSynthesis || typeof SpeechSynthesisUtterance !== "function") {
    showToast("This device cannot speak");
    return;
  }
  activeSpeech = null;
  window.speechSynthesis.cancel();
  const utterance = new SpeechSynthesisUtterance(name);
  utterance.rate = slow ? 0.7 : 0.95;
  const finish = (failed = false) => {
    if (activeSpeech?.utterance !== utterance) return;
    activeSpeech = null;
    updateSpeechButtons();
    if (failed) showToast("This device cannot speak");
  };
  utterance.onend = () => finish();
  utterance.onerror = () => finish(true);
  activeSpeech = { name, slow, utterance };
  updateSpeechButtons();
  showToast(`Speaking ${name}`);
  try {
    window.speechSynthesis.speak(utterance);
  } catch {
    finish(true);
  }
}

function receiptClass(status) {
  if (status === "available" || status === "passed") return "ok";
  if (status === "soft_collision" || status === "not_tested") return "warn";
  return "bad";
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function humanize(value) {
  return String(value ?? "").replaceAll("_", " ");
}

function deltaHtml(d) {
  if (!d) return "";
  return d > 0
    ? `<span class="delta-up">▲ +${d}</span>`
    : `<span class="delta-down">▼ ${d}</span>`;
}

function clampFocus() {
  const len = (state.data?.queue || []).length;
  if (len === 0) state.focusedIndex = 0;
  else if (state.focusedIndex >= len) state.focusedIndex = len - 1;
  else if (state.focusedIndex < 0) state.focusedIndex = 0;
}

function updateProjectWaitingCount(count) {
  const safe = Math.max(0, Number(count) || 0);
  const proj = state.projects.find((p) => p.slug === state.project);
  if (proj) proj.waiting_count = safe;
  const sel = document.getElementById("projectSelect");
  if (!sel) return;
  for (const opt of sel.options) {
    if (opt.value === state.project) {
      opt.textContent = `${state.project} (${safe} waiting)`;
      break;
    }
  }
}

function renderStats() {
  const bar = document.getElementById("statsBar");
  if (!state.data) { bar.textContent = "No project selected."; return; }
  const s = state.data.stats;
  const m = s.model || {};
  const acc = m.calibrated_accuracy != null ? ` (${Math.round(m.calibrated_accuracy * 100)}% acc)` : "";
  const saving = state.inFlight > 0 ? `<span><em>saving…</em></span>` : "";
  bar.innerHTML = [
    `<span>Checked: <strong>${s.checked_count}</strong></span>`,
    `<span>Waiting: <strong>${s.waiting_count}</strong></span>`,
    `<span>Survivors/hr: <strong>${s.survivors_per_hour}</strong></span>`,
    `<span>Liked: <strong>${s.liked_share}%</strong> <small>(recent 20: ${s.recent_liked_share}%)</small></span>`,
    `<span>Model: <strong>${esc(humanize(m.status || "baseline"))}${acc}</strong></span>`,
    saving,
  ].filter(Boolean).join("");
  updateProjectWaitingCount(s.waiting_count);
  updateUndoButton();
}

function renderReceipts(item) {
  const pills = [];
  for (const [surface, info] of Object.entries(item.receipts || {})) {
    const cls = receiptClass(info.status);
    const label = `${humanize(surface)}: ${humanize(info.status)}`;
    if (info.url) {
      pills.push(`<a class="pill ${cls}" href="${esc(info.url)}" target="_blank" rel="noopener">${esc(label)}</a>`);
    } else {
      pills.push(`<span class="pill ${cls}">${esc(label)}</span>`);
    }
  }
  const dict = item.dictation || { status: "not_tested" };
  pills.push(`<span class="pill ${receiptClass(dict.status)}">dictation: ${esc(humanize(dict.status))}</span>`);
  return pills.join("");
}

function renderFocus() {
  const main = document.getElementById("mainView");
  const queue = state.data?.queue || [];
  if (!queue.length) {
    main.innerHTML = `<div class="empty"><h3>New names are being checked</h3><p>Only meaning-checked candidates appear here. New names will show up automatically as they pass.</p></div>`;
    return;
  }
  clampFocus();
  const item = queue[state.focusedIndex] || queue[0];
  const reasons = state.data.reason_tags || [];
  const meaningLine = item.rationale || item.meaning || "";
  const originBits = [
    item.origin ? `Origin: ${item.origin}` : "",
    item.domain ? `Domain: ${item.domain}` : "",
    `${item.length} letters`,
    `${item.syllables} syl`,
    item.generator_name ? `source: ${humanize(item.generator_name)}` : "",
  ].filter(Boolean).join(" · ");
  const draftNote = state.rowNotes[item.name] || "";

  main.innerHTML = `
    <section class="card" data-candidate="${esc(item.name)}">
      <div class="name-row">
        <h1 class="cand-name">${esc(item.name)}</h1>
        <div class="score-box">
          <div class="score-num">${item.queue_score.toFixed(1)}</div>
          <div>#${item.rank} ${deltaHtml(item.rank_delta)}</div>
        </div>
      </div>
      <div class="audio-bar">
        <button class="btn-sm" id="btnSpeak" data-speak="${esc(item.name)}" type="button">🔊 Listen <span class="kbd">Space</span></button>
        <button class="btn-sm" id="btnSpeakSlow" data-speak="${esc(item.name)}" data-slow="true" type="button">🐢 Slow</button>
        <span class="pill">${esc(humanize(item.stage_status))}</span>
        ${item.taste_delta ? `<span class="pill ${item.taste_delta > 0 ? "ok" : "warn"}">taste ${item.taste_delta > 0 ? "+" : ""}${item.taste_delta}</span>` : ""}
      </div>
      <p class="meaning">${esc(meaningLine)}</p>
      <div class="meta-line">${esc(originBits)}</div>
      <div class="receipts">${renderReceipts(item)}</div>
      <div class="reasons" id="reasonChips">
        ${reasons.map((r) => `<button type="button" class="chip ${state.selectedReasons.has(r.id) ? "selected" : ""}" aria-pressed="${state.selectedReasons.has(r.id)}" data-reason="${esc(r.id)}">${esc(humanize(r.label))}</button>`).join("")}
      </div>
      <input type="text" id="noteInput" class="note-input" value="${esc(draftNote)}" placeholder="Optional note (free text, press F)…" aria-label="Optional feedback note">
      <div class="actions">
        <button type="button" class="act no" data-action="no">No <span class="kbd">N</span></button>
        <button type="button" class="act maybe" data-action="maybe">Maybe <span class="kbd">M</span></button>
        <button type="button" class="act like" data-action="like">Yes <span class="kbd">Y</span></button>
      </div>
    </section>
  `;
  const noteInput = document.getElementById("noteInput");
  noteInput.oninput = () => { state.rowNotes[item.name] = noteInput.value; };
  bindSpeechButtons();
  document.querySelectorAll("#reasonChips .chip").forEach((btn) => {
    btn.onclick = () => {
      const id = btn.dataset.reason;
      if (state.selectedReasons.has(id)) state.selectedReasons.delete(id);
      else state.selectedReasons.add(id);
      btn.classList.toggle("selected");
      btn.setAttribute("aria-pressed", String(state.selectedReasons.has(id)));
    };
  });
  document.querySelectorAll(".actions .act").forEach((btn) => {
    btn.onclick = () => sendAnswer(item.name, btn.dataset.action);
  });
}

function renderList(scrollToFocused = false) {
  const main = document.getElementById("mainView");
  const queue = state.data?.queue || [];
  if (!queue.length) {
    main.innerHTML = `<div class="empty"><h3>New names are being checked</h3><p>Only meaning-checked candidates appear here. New names will show up automatically as they pass.</p></div>`;
    return;
  }
  clampFocus();
  main.innerHTML = `<div class="list-table" role="list" aria-label="Ranked candidates">${queue.map((item, idx) => {
    const isFocused = idx === state.focusedIndex;
    const fitLine = item.rationale || [item.meaning, item.origin ? `Origin: ${item.origin}` : ""].filter(Boolean).join(" · ") || `${item.length} letters · ${item.syllables} syl`;
    const draftNote = state.rowNotes[item.name] || "";
    return `
    <div class="list-row ${isFocused ? "focused" : ""}" role="listitem" data-index="${idx}" data-candidate="${esc(item.name)}" data-focused="${isFocused ? "true" : "false"}">
      <div class="list-main">
        <div class="list-title">
          <span class="pill">#${item.rank}</span>
          <button type="button" class="list-name" aria-current="${isFocused}" data-select-index="${idx}">${esc(item.name)}</button>
          ${deltaHtml(item.rank_delta)}
          <button type="button" class="btn-sm" data-speak="${esc(item.name)}" aria-label="Listen to ${esc(item.name)}" title="Listen (Space)">🔊</button>
          <span class="pill">${item.queue_score.toFixed(1)}</span>
          <span class="meta-line" data-inline="true">${item.length}L · ${item.syllables} syl</span>
        </div>
        <div class="list-fit">${esc(fitLine)}</div>
        <div class="receipts" data-inline="true">${renderReceipts(item)}</div>
        <div class="row-note-wrap">
          <input type="text" class="row-note" data-note-for="${esc(item.name)}" value="${esc(draftNote)}" placeholder="Add feedback note… (F)" aria-label="Feedback note for ${esc(item.name)}">
        </div>
      </div>
      <div class="list-acts">
        <button type="button" class="mini-act no" data-name="${esc(item.name)}" data-action="no">No <span class="kbd">N</span></button>
        <button type="button" class="mini-act maybe" data-name="${esc(item.name)}" data-action="maybe">Maybe <span class="kbd">M</span></button>
        <button type="button" class="mini-act like" data-name="${esc(item.name)}" data-action="like">Yes <span class="kbd">Y</span></button>
      </div>
    </div>`;
  }).join("")}</div>`;

  main.querySelectorAll(".list-row").forEach((row) => {
    row.onclick = (e) => {
      if (e.target.closest("button") || e.target.closest("a")) return;
      const idx = Number(row.dataset.index);
      if (!Number.isNaN(idx) && idx !== state.focusedIndex) {
        state.focusedIndex = idx;
        updateListFocusClasses(false);
      }
    };
  });
  main.querySelectorAll("[data-select-index]").forEach((button) => {
    button.onclick = () => {
      state.focusedIndex = Number(button.dataset.selectIndex);
      updateListFocusClasses(false);
    };
  });
  main.querySelectorAll(".row-note").forEach((inp) => {
    inp.onfocus = () => {
      const row = inp.closest(".list-row");
      const idx = row ? Number(row.dataset.index) : -1;
      if (idx >= 0 && idx !== state.focusedIndex) {
        state.focusedIndex = idx;
        updateListFocusClasses(false);
      }
    };
    inp.oninput = () => {
      state.rowNotes[inp.dataset.noteFor] = inp.value;
    };
  });
  bindSpeechButtons();
  main.querySelectorAll(".mini-act").forEach((b) => {
    b.onclick = (e) => { e.stopPropagation(); sendAnswer(b.dataset.name, b.dataset.action); };
  });

  if (scrollToFocused) {
    const focusedRow = main.querySelector(".list-row.focused");
    if (focusedRow) focusedRow.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }
}

function updateListFocusClasses(scrollIntoView = true) {
  const rows = document.querySelectorAll("#mainView .list-row");
  rows.forEach((row) => {
    const idx = Number(row.dataset.index);
    const active = idx === state.focusedIndex;
    row.classList.toggle("focused", active);
    row.querySelector("[data-select-index]").setAttribute("aria-current", String(active));
    row.dataset.focused = active ? "true" : "false";
    if (active && scrollIntoView) {
      row.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
  });
}

function renderCandidates() {
  const main = document.getElementById("mainView");
  if (!state.candidates.length) {
    main.innerHTML = `<div class="empty"><h3>No shortlisted or liked candidates yet</h3><p>Names you mark Yes or Maybe appear here side by side with live availability and notes.</p></div>`;
    return;
  }
  main.innerHTML = `<div class="list-table">${state.candidates.map((item) => {
    const cls = item.verdict === "liked" || item.verdict === "locked" ? "ok" : "warn";
    const badge = item.verdict === "liked" ? "yes" : item.verdict === "shortlisted" ? "maybe" : item.verdict;
    const fitLine = item.rationale || [item.meaning, item.origin ? `Origin: ${item.origin}` : ""].filter(Boolean).join(" · ") || `${item.length} letters · ${item.syllables} syl`;
    return `
    <div class="list-row" data-candidate="${esc(item.name)}">
      <div class="list-main">
        <div class="list-title">
          <span class="list-name">${esc(item.name)}</span>
          <span class="pill ${cls}">${esc(humanize(badge))}</span>
          <button type="button" class="btn-sm" data-speak="${esc(item.name)}" aria-label="Listen to ${esc(item.name)}" title="Listen">🔊</button>
          <span class="meta-line" data-inline="true">${item.length}L · ${item.syllables} syl</span>
          ${(item.reason_tags || []).map((t) => `<span class="pill">${esc(humanize(t))}</span>`).join("")}
        </div>
        <div class="list-fit">${esc(fitLine)}</div>
        ${item.feedback_note ? `<div class="meta-line" data-note-meta="true">Note: ${esc(item.feedback_note)}</div>` : ""}
        <div class="receipts" data-inline="true">${renderReceipts(item)}</div>
      </div>
    </div>`;
  }).join("")}</div>`;
  bindSpeechButtons();
}

function renderHistory() {
  const main = document.getElementById("mainView");
  if (!state.history.length) {
    main.innerHTML = `<div class="empty"><h3>No answers recorded yet</h3></div>`;
    return;
  }
  main.innerHTML = `<div class="list-table">${state.history.map((h) => `
    <div class="list-row">
      <div class="list-main">
        <div class="list-title">
          <span class="list-name">${esc(h.name)}</span>
          <span class="pill ${h.verdict === "liked" || h.verdict === "locked" ? "ok" : h.verdict === "shortlisted" ? "warn" : "bad"}">${esc(humanize(h.verdict))}</span>
          ${(h.reason_tags || []).map((t) => `<span class="pill">${esc(humanize(t))}</span>`).join("")}
        </div>
        ${h.feedback_note ? `<div class="meta-line" data-history-note="true">${esc(h.feedback_note)}</div>` : ""}
      </div>
    </div>
  `).join("")}</div>`;
}

function render(scrollToFocused = false) {
  const active = document.activeElement;
  const noteFor = active?.dataset?.noteFor;
  const noteId = active?.id === "noteInput" ? "noteInput" : null;
  const selection = [active?.selectionStart, active?.selectionEnd];
  const scroll = window.scrollY;
  renderStats();
  if (state.view === "list") renderList(scrollToFocused);
  else if (state.view === "candidates") renderCandidates();
  else if (state.view === "focus") renderFocus();
  else renderHistory();
  const input = noteId ? document.getElementById(noteId) :
    [...document.querySelectorAll(".row-note")].find((el) => el.dataset.noteFor === noteFor);
  if (input && (noteId || noteFor)) {
    input.focus({ preventScroll: true });
    input.setSelectionRange(...selection);
  }
  if (!scrollToFocused) window.scrollTo(0, scroll);
}

function selectProject() {
  const sel = document.getElementById("projectSelect");
  const oldProject = state.project;
  state.projects = state.snapshot?.projects || [];
  sel.innerHTML = state.projects.map((p) =>
    `<option value="${esc(p.slug)}">${esc(p.slug)} (${p.waiting_count} waiting)</option>`
  ).join("");
  if (!state.projects.some((p) => p.slug === state.project)) {
    state.project = (state.projects.find((p) => p.waiting_count > 0) || state.projects[0] || {}).slug || "";
  }
  sel.value = state.project;
  if (oldProject !== state.project) state.data = null;
}

function loadQueue() {
  state.data = null;
  state.focusedIndex = 0;
  state.selectedReasons.clear();
  state.rowNotes = {};
  state.syncGeneration += 1;
  applySnapshot();
}

function loadCandidates() { applySnapshot(); }
function loadHistory() { applySnapshot(); }

function applySnapshot() {
  const project = state.snapshot?.reviews?.[state.project];
  if (!project) { render(); return; }
  const body = state.includeFiltered ? project.filtered : project.ranked;
  state.data = {
    ...body,
    queue: stableQueue(state.data?.queue || [], body.queue || [], pendingNames()),
  };
  state.candidates = project.candidates;
  state.history = project.history;
  clampFocus();
  render(false);
}

function _reconcileServerData(body, myGen) {
  if (myGen !== state.syncGeneration || !body) return;
  state.data = { ...body, queue: stableQueue(state.data?.queue || [], body.queue || [], pendingNames()) };
  clampFocus();
  render(false);
}

function sendAnswer(name, action) {
  if (!state.project || !state.data) return;
  const queue = state.data.queue || [];
  const idx = queue.findIndex((q) => q.name === name);
  if (idx < 0) return;

  const item = queue[idx];
  const note = (state.rowNotes[name] || "").trim();
  const reasons = Array.from(state.selectedReasons);

  queue.splice(idx, 1);
  if (state.data.stats) {
    state.data.stats.waiting_count = Math.max(0, (state.data.stats.waiting_count || 0) - 1);
    state.data.stats.reviewed_count = (state.data.stats.reviewed_count || 0) + 1;
    if (action === "like" || action === "yes") state.data.stats.liked_count = (state.data.stats.liked_count || 0) + 1;
    else if (action === "maybe") state.data.stats.maybe_count = (state.data.stats.maybe_count || 0) + 1;
    else state.data.stats.rejected_count = (state.data.stats.rejected_count || 0) + 1;
  }
  state.selectedReasons.clear();
  delete state.rowNotes[name];
  if (idx < state.focusedIndex) state.focusedIndex -= 1;
  clampFocus();

  const myGen = ++state.syncGeneration;
  const entry = {
    project: state.project,
    item,
    index: idx,
    action,
    note,
    reasons,
    reviewId: null,
    savePromise: null,
    undone: false,
  };
  state.undoStack.push(entry);
  state.pendingAnsweredNames.add(`${entry.project}\0${name}`);
  state.inFlight += 1;
  const label = action === "like" ? "yes" : action;
  render(false);
  showToast(`Saving "${name}" (${label}) · Z to undo`);

  entry.savePromise = (async () => {
    try {
      const res = await fetch(api("/api/answer"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          project: entry.project,
          name,
          action,
          reason_tags: reasons,
          feedback_note: note,
        }),
      });
      const body = await res.json();
      if (!res.ok) {
        state.pendingAnsweredNames.delete(`${entry.project}\0${name}`);
        state.inFlight = Math.max(0, state.inFlight - 1);
        entry.failed = true;
        restoreFailedAnswer(entry);
        showToast(body.error || `Failed to save "${name}"`);
        return;
      }
      entry.reviewId = body.recorded?.id || null;
      if (!entry.undone) showToast(`Saved "${name}" (${label}) · Z to undo`);
      state.pendingAnsweredNames.delete(`${entry.project}\0${name}`);
      state.inFlight = Math.max(0, state.inFlight - 1);
      if (!entry.undone && entry.project === state.project) _reconcileServerData(body, myGen);
      else renderStats();
    } catch (_err) {
      state.pendingAnsweredNames.delete(`${entry.project}\0${name}`);
      state.inFlight = Math.max(0, state.inFlight - 1);
      entry.failed = true;
      restoreFailedAnswer(entry);
      showToast(`Network error saving "${name}"`);
    }
  })();
}

function undoLast() {
  if (!state.project || !state.data) return;
  let stackIdx = -1;
  for (let i = state.undoStack.length - 1; i >= 0; i -= 1) {
    if (state.undoStack[i].project === state.project) {
      stackIdx = i;
      break;
    }
  }
  if (stackIdx < 0) return;

  const entry = state.undoStack.splice(stackIdx, 1)[0];
  entry.undone = true;
  state.pendingAnsweredNames.delete(`${entry.project}\0${entry.item.name}`);
  const myGen = ++state.syncGeneration;

  const queue = state.data.queue || [];
  if (!queue.some((q) => q.name === entry.item.name)) {
    const insertAt = Math.min(entry.index, queue.length);
    queue.splice(insertAt, 0, entry.item);
    state.focusedIndex = insertAt;
  }
  if (entry.note) state.rowNotes[entry.item.name] = entry.note;
  if (state.data.stats) {
    state.data.stats.waiting_count = (state.data.stats.waiting_count || 0) + 1;
    state.data.stats.reviewed_count = Math.max(0, (state.data.stats.reviewed_count || 0) - 1);
  }
  state.inFlight += 1;
  render(true);
  showToast(`Undoing "${entry.item.name}"…`);

  (async () => {
    try {
      if (entry.savePromise) await entry.savePromise;
      if (entry.failed) { state.inFlight = Math.max(0, state.inFlight - 1); renderStats(); return; }
      const res = await fetch(api("/api/undo"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          project: entry.project,
          review_id: entry.reviewId,
          name: entry.item.name,
          restore_stage_status: entry.item.stage_status || "verified_clean",
        }),
      });
      const body = await res.json();
      state.inFlight = Math.max(0, state.inFlight - 1);
      if (!res.ok) {
        showToast(body.error || "Undo failed on server");
        restoreFailedUndo(entry);
        return;
      }
      _reconcileServerData(body, myGen);
      showToast(`Undid "${entry.item.name}"`);
    } catch (_err) {
      state.inFlight = Math.max(0, state.inFlight - 1);
      showToast("Network error during undo");
      restoreFailedUndo(entry);
    }
  })();
}

document.getElementById("btnUndo").onclick = () => undoLast();
document.getElementById("projectSelect").onchange = (event) => {
  state.project = event.target.value;
  rememberInAddress("project", state.project);
  loadQueue();
};
function drawFiltered() {
  const button = document.getElementById("btnFiltered");
  button.setAttribute("aria-pressed", String(state.includeFiltered));
  button.textContent = state.includeFiltered ? "Hide filtered names" : "Show filtered names";
}
document.getElementById("btnFiltered").onclick = () => {
  state.includeFiltered = !state.includeFiltered;
  drawFiltered();
  rememberInAddress("filtered", state.includeFiltered ? "1" : "");
  loadQueue();
};

function drawTabs() {
  document.querySelectorAll(".tab").forEach((tab) => {
    const selected = tab.dataset.view === state.view;
    tab.classList.toggle("active", selected);
    tab.setAttribute("aria-selected", String(selected));
  });
}
document.querySelectorAll(".tab").forEach((t) => {
  t.onclick = () => {
    state.view = t.dataset.view;
    drawTabs();
    rememberInAddress("view", state.view === "list" ? "" : state.view);
    if (state.view === "candidates") loadCandidates();
    else if (state.view === "history") loadHistory();
    else render(true);
  };
});

document.addEventListener("keydown", (e) => {
  const tag = (e.target && e.target.tagName) || "";
  const inInput = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || e.target?.isContentEditable;
  const k = e.key.toLowerCase();

  if (inInput) {
    if (e.key === "Escape" || (e.key === "Enter" && tag === "INPUT")) {
      e.preventDefault();
      e.target.blur();
    }
    return;
  }

  if ((e.key === " " || e.key === "Enter") && (tag === "BUTTON" || e.target?.closest?.("button"))) return;

  if ((e.metaKey || e.ctrlKey) && k === "z") {
    e.preventDefault();
    undoLast();
    return;
  }
  if (e.metaKey || e.ctrlKey || e.altKey) return;

  if (k === "z" || k === "u") {
    e.preventDefault();
    undoLast();
    return;
  }


  if (state.view === "history" || state.view === "candidates") return;
  const queue = state.data?.queue || [];
  if (!queue.length) return;
  clampFocus();
  const current = queue[state.focusedIndex];
  if (!current) return;

  if (e.key === "ArrowDown" || k === "j") {
    e.preventDefault();
    if (state.focusedIndex < queue.length - 1) {
      state.focusedIndex += 1;
      if (state.view === "list") updateListFocusClasses(true);
      else renderFocus();
    }
  } else if (e.key === "ArrowUp" || k === "k") {
    e.preventDefault();
    if (state.focusedIndex > 0) {
      state.focusedIndex -= 1;
      if (state.view === "list") updateListFocusClasses(true);
      else renderFocus();
    }
  } else if (k === "y" || k === "l" || k === "1") {
    e.preventDefault();
    sendAnswer(current.name, "like");
  } else if (k === "m" || k === "2") {
    e.preventDefault();
    sendAnswer(current.name, "maybe");
  } else if (k === "n" || k === "3") {
    e.preventDefault();
    sendAnswer(current.name, "no");
  } else if (k === "f" || e.key === "/") {
    e.preventDefault();
    if (state.view === "list") {
      const inp = document.querySelector(`#mainView .list-row[data-index="${state.focusedIndex}"] .row-note`);
      if (inp) inp.focus();
    } else {
      const inp = document.getElementById("noteInput");
      if (inp) inp.focus();
    }
  } else if (k === " " || k === "p") {
    e.preventDefault();
    speak(current.name, false);
  }
});

const live = createLiveClient({
  ...__LIVE_OPTIONS__,
  base: BASE,
  onChange(view) {
    if (view.data && view.data !== state.snapshot) {
      state.snapshot = view.data;
      selectProject();
      if (state.inFlight === 0) applySnapshot();
    }
    if (view.data || view.stale) document.getElementById("mainView").setAttribute("aria-busy", "false");
    drawAge(view);
  },
});
function drawAge(view = live.state()) {
  const status = view.stale ? "Offline" : view.mode === "sse" ? "Live" :
    view.mode === "poll" ? `Checking every ${__LIVE_OPTIONS__.pollIntervalSeconds} s` : "Connecting";
  document.getElementById("liveStatus").textContent = view.ageSeconds == null
    ? (view.stale ? "Offline, nothing loaded yet" : "Loading names…")
    : `${status}, updated ${formatAge(view.ageSeconds)}`;
}
attachPullToRefresh({ refresh: () => live.refresh() });
setInterval(() => drawAge(), 1000);
drawTabs();
drawFiltered();
live.start();
