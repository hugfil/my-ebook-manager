"use strict";
// Shelfwise UI. Plain JavaScript, no build step. All text from the catalog is
// inserted with textContent (never innerHTML) because it comes from files on disk.

const TOKEN = document.querySelector('meta[name="api-token"]').content;
// Bump together with API_LEVEL in server.py whenever the page needs new API data.
const API_LEVEL = 26;
const $ = (sel, el = document) => el.querySelector(sel);
const $$ = (sel, el = document) => [...el.querySelectorAll(sel)];

function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "dataset") Object.assign(el.dataset, v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

// replaceChildren without the null/false placeholders used for optional parts
function put(el, ...children) {
  el.replaceChildren(...children.flat().filter(c => c !== null && c !== undefined && c !== false && c !== ""));
}

async function api(path, body) {
  const opts = body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Token": TOKEN },
    body: JSON.stringify(body),
  };
  const res = await fetch(path, opts);
  const data = await res.json().catch(() => ({ error: res.statusText }));
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}

let toastTimer;
// undo: the id an edit was answered with, for a button that takes that edit back
function toast(msg, isError = false, undo = null) {
  const t = $("#toast");
  put(t, msg, undo ? h("button", { type: "button", class: "link", onclick: () => undoEdit(undo) }, "Undo") : null);
  t.className = "toast" + (isError ? " err" : "");
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), undo ? 12000 : isError ? 6000 : 3000);
}
async function undoEdit(id) {
  try {
    offerUpdate(await api("/api/undo", { id }));
    toast("Undone.");
    CATS = [];
    if (!$("#drawer").hidden && drawerId) openDrawer(drawerId);
    await VIEWS[VIEW]();
    if (VIEW !== "categories") loadCategoryList();
  } catch (e) { toast(e.message, true); }
}

// A text field with a list to choose from. Opening it shows the whole list with the
// current value marked, whatever is in the field; typing filters it, and a text that is
// not in the list can be used as a new entry. items() returns [{ value, label, depth,
// within, count }], where depth and within (the parent) draw a tree. Nothing is saved
// here: the form around the field decides what to do with its value.
let comboCount = 0;
const plain = s => s.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
function combo(input, items) {
  const pop = h("div", { class: "pop", popover: "manual", role: "listbox", id: "combo-" + ++comboCount });
  const btn = h("button", { type: "button", class: "combo-btn", tabindex: "-1", "aria-label": "Show all" });
  const el = h("span", { class: "combo" });
  if (input.parentNode) input.replaceWith(el);
  el.append(input, btn, pop);
  for (const [k, v] of Object.entries({ role: "combobox", "aria-expanded": "false", "aria-controls": pop.id, "aria-autocomplete": "list" })) input.setAttribute(k, v);
  let enabled = true, isOpen = false, active = -1, opts = [];

  function mark(i) {
    active = i;
    opts.forEach((o, j) => o.classList.toggle("active", j === i));
    if (opts[i]) { opts[i].scrollIntoView({ block: "nearest" }); input.setAttribute("aria-activedescendant", opts[i].id); }
    else input.removeAttribute("aria-activedescendant");
  }
  function place() {
    if (!input.isConnected) return close();
    const r = input.getBoundingClientRect(), gap = 4, edge = 8;
    const below = innerHeight - r.bottom - gap - edge, above = r.top - gap - edge;
    const up = below < 220 && above > below;
    pop.style.width = Math.min(Math.max(r.width, 260), innerWidth - 2 * edge) + "px";
    pop.style.maxHeight = Math.max(120, Math.min(340, up ? above : below)) + "px";
    pop.style.left = Math.max(edge, Math.min(r.left, innerWidth - pop.offsetWidth - edge)) + "px";
    pop.style.top = (up ? r.top - gap - pop.offsetHeight : r.bottom + gap) + "px";
  }
  const follow = e => { if (e.target !== pop) place(); };
  function close() {
    if (!isOpen) return;
    isOpen = false;
    if (pop.isConnected) pop.hidePopover();
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
    removeEventListener("scroll", follow, true);
    removeEventListener("resize", follow);
  }
  function pick(value) {
    input.value = value;
    close();
    input.focus();
  }
  async function open(filter = "") {
    if (!enabled) return;
    const all = await items();
    if (!enabled || !input.isConnected || document.activeElement !== input) return;
    if (filter && input.value.trim() !== filter) return;  // typed on while the list was loading
    const want = plain(filter), cur = plain(input.value.trim());
    const rows = all.filter(i => !want || plain(i.value).includes(want));
    const add = filter && !all.some(i => plain(i.value) === want) ? filter : null;
    const row = (cls, value, ...inside) => {
      const o = h("div", { class: "opt " + cls, role: "option", "aria-selected": String(plain(value) === cur), onclick: () => pick(value) }, ...inside);
      o.value = value;
      return o;
    };
    opts = rows.map(i => row((want ? "" : "d" + Math.min(i.depth || 0, 3)) + (plain(i.value) === cur ? " on" : ""), i.value,
      h("span", { class: "name" }, i.label, want && i.within ? h("span", { class: "in" }, `  in ${i.within}`) : null),
      i.count ? h("span", { class: "n" }, i.count) : null));
    if (add) opts.push(row("new", add, h("span", { class: "name" }, `New: “${add}”`)));
    opts.forEach((o, i) => { o.id = `${pop.id}-${i}`; });
    if (!opts.length) return close();
    put(pop, ...opts);
    if (!isOpen) {
      isOpen = true;
      pop.showPopover();
      input.setAttribute("aria-expanded", "true");
      addEventListener("scroll", follow, true);
      addEventListener("resize", follow);
    }
    place();
    mark(want ? 0 : opts.findIndex(o => o.classList.contains("on")));
    if (!want && opts[active]) pop.scrollTop = opts[active].offsetTop - pop.clientHeight / 2;
  }
  input.addEventListener("input", () => open(input.value.trim()));
  input.addEventListener("click", () => { if (!isOpen) { input.select(); open(); } });
  input.addEventListener("blur", close);
  btn.addEventListener("mousedown", e => e.preventDefault());  // the field keeps the focus
  btn.addEventListener("click", () => { if (isOpen) return close(); input.focus(); input.select(); open(); });
  pop.addEventListener("mousedown", e => e.preventDefault());
  input.addEventListener("keydown", e => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (!isOpen) open();
      else mark((active + (e.key === "ArrowDown" ? 1 : active < 0 ? 0 : -1) + opts.length) % opts.length);
    } else if (isOpen && e.key === "Escape") {
      e.preventDefault(); e.stopImmediatePropagation(); close();
    } else if (isOpen && e.key === "Enter") {
      // Enter first fills in the marked entry; when it is already in the field, Enter goes to the form
      const value = opts[active] && opts[active].value;
      if (value !== undefined && value !== input.value.trim()) { e.preventDefault(); e.stopImmediatePropagation(); pick(value); } else close();
    }
  });
  return { el, open, enable: on => { enabled = on; btn.hidden = !on; if (!on) close(); } };
}

async function categoryItems() {
  if (!CATS.length) await loadCategoryList();
  const known = new Set(CATS.map(c => c.path));
  return CATS.map(c => {
    const at = c.path.lastIndexOf("/"), within = at < 0 ? "" : c.path.slice(0, at);
    const inTree = !within || known.has(within);
    return { value: c.path, label: inTree ? c.path.slice(at + 1) : c.path, within: inTree ? within : "",
      depth: inTree && within ? within.split("/").length : 0, count: c.books };
  });
}

// In-page questions instead of the browser's confirm() and prompt(): same look as the
// app, Enter / Esc work, and the text says what will happen.
function ask({ title = "", text = "", input = false, value = "", placeholder = "", categories = false, ok = "OK", danger = false } = {}) {
  const dlg = $("#ask");
  $("#ask-title").textContent = title;
  $("#ask-title").hidden = !title;
  put($("#ask-text"), ...String(text).split("\n\n").filter(Boolean).map(t => h("p", {}, t)));
  const field = $("#ask-input");
  field.hidden = !input;
  field.value = value;
  field.placeholder = placeholder;
  askCombo.enable(categories);
  $("#ask-ok").textContent = ok;
  $("#ask-ok").className = danger ? "danger-ok" : "";
  dlg.returnValue = "";
  dlg.showModal();
  if (input) { field.focus(); field.select(); } else $("#ask-ok").focus();
  if (categories) askCombo.open();
  return new Promise(resolve => {
    dlg.addEventListener("close", () => {
      const yes = dlg.returnValue === "ok";
      resolve(input ? (yes ? field.value : null) : yes);
    }, { once: true });
  });
}
const askCombo = combo($("#ask-input"), categoryItems);
$("#ask-input").addEventListener("keydown", e => {
  if (e.key === "Enter") { e.preventDefault(); $("#ask").close("ok"); }
});
const confirmBox = (text, opts = {}) => ask({ text, ...opts });
const promptBox = (text, value = "", opts = {}) => ask({ text, input: true, value, ...opts });

function size(n) {
  if (n == null) return "";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0, s = n;
  while (s >= 1024 && i < u.length - 1) { s /= 1024; i++; }
  return (i === 0 ? s : s.toFixed(1)) + " " + u[i];
}
const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };

// ------------------------------------------------------------------ summary

let SUMMARY = null;
async function loadSummary() {
  SUMMARY = await api("/api/summary");
  if (SUMMARY.api_level !== API_LEVEL) {
    // The page files are read fresh from disk, but the server keeps running the
    // code it started with: after an update, the server must be restarted.
    $("#stale").hidden = false;
  }
  $("#stats").textContent =
    `${plural(SUMMARY.books, "book")} · ${plural(SUMMARY.files, "file")} · ${size(SUMMARY.bytes)}`;
  $("#dupe-count").textContent = SUMMARY.dupe_pending || "";
  for (const sel of ["#lib-volume", "#dupe-volume"]) fillSelect($(sel), SUMMARY.volumes.map(v => v.name));
  fillSelect($("#lib-format"), SUMMARY.formats.map(f => f.format));
  return SUMMARY;
}

function fillSelect(sel, values) {
  const cur = sel.value;
  const first = sel.options[0];
  put(sel, first, ...values.map(v => h("option", { value: v }, v)));
  sel.value = values.includes(cur) ? cur : "";
}

// ------------------------------------------------------------------ navigation

const VIEWS = { home: loadHome, library: () => { loadFixes(); return loadLibrary(); }, dupes: loadDupes, categories: loadCategories, lists: loadLists, consolidate: loadConsolidate, drives: loadDrives, settings: loadSettings, help: loadHelp, calibre: loadCalibre };
const TITLES = { home: "Home", library: "All books", dupes: "Duplicates", categories: "Categories", lists: "Lists", consolidate: "Copy to library", drives: "Drives & scan", settings: "Settings", help: "Help", calibre: "Calibre" };
let VIEW = null;
function show(view) {
  if (!VIEWS[view]) view = "home";
  if (VIEW !== view) scrollTo(0, 0);  // a long page must not open the next one halfway down
  VIEW = view;
  for (const t of $$(".tab")) t.classList.toggle("on", t.dataset.view === view);
  for (const s of $$(".view")) s.hidden = s.id !== "view-" + view;
  $("#page-title").textContent = TITLES[view];
  $("#page-sub").textContent = "";
  $("#page-help").hidden = !$(`.topic[data-page="${view}"]`);
  document.title = `${TITLES[view]} · Shelfwise`;
  if (location.hash !== "#" + view) history.replaceState(null, "", "#" + view);
  VIEWS[view]();
}
$$(".tab").forEach(t => t.addEventListener("click", () => show(t.dataset.view)));
const typing = e => e.target.closest("input, select, textarea, [contenteditable]") || $("dialog[open]");
document.addEventListener("keydown", e => {
  if (e.key === "/" && !typing(e) && !e.ctrlKey && !e.metaKey) {
    e.preventDefault();
    if (VIEW !== "library") show("library");
    $("#lib-q").focus();
  }
});
// close an open "More" menu after a choice or a click elsewhere
document.addEventListener("click", e => {
  for (const d of $$("details.more[open]")) if (!d.contains(e.target) || e.target.closest(".menu > button")) d.open = false;
});

// ------------------------------------------------------------------ theme (auto / light / dark)

function applyTheme(t) {
  if (t === "light" || t === "dark") document.documentElement.dataset.theme = t;
  else delete document.documentElement.dataset.theme;
  for (const b of $$(".theme-pick button")) {
    b.classList.toggle("on", b.dataset.theme === t);
    b.setAttribute("aria-checked", String(b.dataset.theme === t));
  }
}
let THEME = "auto";
try { THEME = localStorage.getItem("shelfwise-theme") || "auto"; } catch (e) { /* storage off */ }
applyTheme(THEME);
for (const b of $$(".theme-pick button")) {
  b.setAttribute("role", "radio");
  b.addEventListener("click", () => {
    THEME = b.dataset.theme;
    try { localStorage.setItem("shelfwise-theme", THEME); } catch (e) { /* storage off */ }
    applyTheme(THEME);
  });
}

// ------------------------------------------------------------------ categories (shared)

let CATS = [];  // [{path, books}]
let CATINFO = null;  // last /api/categories answer (counts for Home and the sidebar)
async function loadCategoryList() {
  const d = await api("/api/categories");
  CATS = d.categories;
  CATINFO = d;
  $("#review-count-nav").textContent = d.review || "";
  const cur = $("#lib-category").value;
  if (cur && !cur.startsWith("__") && !CATS.some(c => c.path === cur)) $("#lib-category").value = "";
  return d;
}

const SOURCE_LABEL = {
  manual: "set by you", embedded: "from the file's subjects", online: "from online lookup",
  folder: "from the folder name", keyword: "from a keyword in the title",
};
function categoryCell(f) {
  if (!f.category) return h("span", { class: "sub" }, "—");
  const from = `${SOURCE_LABEL[f.category_source] || ""}${f.category_detail ? ": " + f.category_detail : ""}`;
  const why = f.category_review ? `To review: ${from}` : from;
  return h("span", { class: "cat src-" + f.category_source + (f.category_review ? " review" : ""),
    title: f.category + (why ? "\n" + why : "") }, f.category);
}

// ------------------------------------------------------------------ library copies after an edit
// An edit changes the catalog only. When it gives a book that is already in the library
// folder another name or folder, the page offers to move or rename that copy.

// Edits of several books: a notice at the top of the page, for the books edited since it opened.
const stale = { shas: new Set(), info: null };
function offerUpdate(r) {
  const u = r.library_update;
  if (!u) return;
  u.edited.forEach(s => stale.shas.delete(s));  // an edit can also bring back the name the copy has
  u.shas.forEach(s => stale.shas.add(s));
  stale.info = u;
  renderNotice();
}
// an edit in the book panel: the panel makes the offer, the notice only drops what is right again
function recheckNotice(r) {
  const u = r.library_update;
  if (!u) return;
  u.edited.forEach(s => { if (!u.shas.includes(s)) stale.shas.delete(s); });
  renderNotice();
}
function renderNotice() {
  const n = stale.shas.size, box = $("#lib-notice");
  box.hidden = !n;
  if (!n) return;
  put(box,
    h("span", {}, h("b", {}, n === 1 ? "1 copy in the library still has its old name or folder. " : `${n} copies in the library still have their old name or folder. `),
      stale.info.reachable ? "Updating moves or renames them, with no new copies."
        : `The library folder (${stale.info.dest}) is not connected. Connect its drive, then update.`),
    h("span", { class: "row" },
      h("button", { type: "button", class: "job-btn", onclick: () => updateLibrary([...stale.shas]) }, n === 1 ? "Update library copy" : "Update library copies"),
      h("button", { type: "button", class: "secondary", title: "The next Copy to library that includes these books updates them too", onclick: () => { stale.shas.clear(); renderNotice(); } }, "Not now")));
}

// The same offer in a book's panel, for that book.
function updateBox(u, id) {
  if (!u || !u.count) return null;
  const cut = p => p.lastIndexOf("/");
  const what = u.items.some(i => i.from.slice(0, Math.max(cut(i.from), 0)) !== i.to.slice(0, Math.max(cut(i.to), 0)));
  const name = u.items.some(i => i.from.slice(cut(i.from) + 1) !== i.to.slice(cut(i.to) + 1));
  const old = what && name ? "name and folder" : what ? "folder" : "name";
  return h("div", { class: "update-box" },
    h("b", {}, u.count === 1 ? `The library copy still has the old ${old}` : `${u.count} library copies still have the old ${old}`),
    ...u.items.map(i => h("div", { class: "from-to" }, h("span", {}, i.from), h("span", {}, "→ ", i.to))),
    u.reachable ? h("div", { class: "row" },
      h("button", { type: "button", class: "job-btn", onclick: () => updateLibrary(u.items.map(i => i.sha256), id) }, u.count === 1 ? "Update library copy" : "Update library copies"),
      h("span", { class: "sub" }, "Moves or renames it. No new copy."))
      : h("div", { class: "sub" }, `The library folder (${u.dest}) is not connected. Connect its drive and open this book again to update it.`));
}

const UPDATING = { shas: [], drawer: null };
function updateLibrary(shas, drawer = null) {
  Object.assign(UPDATING, { shas, drawer });
  return startJob("/api/library/update", { shas });
}
function finishUpdate(st) {
  const { shas, drawer } = UPDATING, r = st.result;
  UPDATING.shas = [];
  UPDATING.drawer = null;
  if (st.error) return toast(st.error, true);
  if (r.failed) toast(`${plural(r.failed, "file")} could not be updated: ${r.errors[0][1]}`, true);
  else {
    toast(!r.renamed ? "The library is up to date." : (r.renamed === 1 ? `Library copy updated: ${r.moved_to[0]}.` : `${r.renamed} library copies updated.`) + " You can undo it in Copy to library, History.");
    shas.forEach(s => stale.shas.delete(s));
    renderNotice();
  }
  dropPlan();
  con.folders = null;  // the folder tree of step 3 is read again
  if (drawer && !$("#drawer").hidden) openDrawer(drawer);
  if (VIEW === "library") loadLibrary();
  if (VIEW === "consolidate") loadConsolidate();
}

// ------------------------------------------------------------------ covers
// A cover is asked for only when its place comes into view, a few at a time: the server may
// have to read it from a slow disk, and the browser must keep connections free for the rest.
// Until then, and for books without one, a plain cover shows the first letter of the title.

const COVERS_AT_ONCE = 3;
const coverQueue = [], coversSeen = new Set();
let coversLoading = 0;
const coverWatch = new IntersectionObserver(entries => {
  for (const { target, isIntersecting } of entries) {
    const at = coverQueue.indexOf(target);
    if (isIntersecting && at < 0) coverQueue.push(target);
    else if (!isIntersecting && at >= 0) coverQueue.splice(at, 1);
  }
  nextCovers();
}, { rootMargin: "200px" });
function nextCovers() {
  while (coversLoading < COVERS_AT_ONCE && coverQueue.length) {
    const el = coverQueue.shift();
    coverWatch.unobserve(el);
    if (!el.isConnected) continue;
    coversLoading++;
    const done = ok => {
      coversLoading--;
      if (ok) coversSeen.add(el.dataset.sha);
      nextCovers();
    };
    showCover(el, done);
  }
}
function showCover(el, done = () => {}) {
  const img = h("img", { alt: "" });
  img.addEventListener("load", () => { el.append(img); done(true); });
  img.addEventListener("error", () => done(false));
  img.src = `/cover/${el.dataset.sha}`;
  if (img.complete && img.naturalWidth) el.append(img);  // still in memory: no flicker
}
function coverOf(sha, title, cls = "") {
  const letter = (title || "").match(/[\p{L}\p{N}]/u);
  const el = h("span", { class: "cover " + cls, "aria-hidden": "true", dataset: { sha } }, letter ? letter[0].toUpperCase() : "");
  if (coversSeen.has(sha)) showCover(el);
  else coverWatch.observe(el);
  return el;
}
// a table cell's content: small cover, then the text
const withCover = (sha, title, ...text) => h("div", { class: "with-cover" }, coverOf(sha, title), h("div", { class: "txt" }, ...text));

// ------------------------------------------------------------------ library
// "Books" shows one entry per book (the versions of a duplicate group together);
// "Files" shows one per file. Both can be seen as a list (a table) or as large covers.
// A selection is kept as the file ids behind each entry.

const lib = { sort: "title", dir: "asc", offset: 0, limit: 100, mode: "books", look: "list", sel: new Map(), rep: new Map(), names: new Map(), page: [] };
try { lib.mode = localStorage.getItem("shelfwise-lib-mode") === "files" ? "files" : "books"; } catch (e) { /* storage off */ }
try { lib.look = localStorage.getItem("shelfwise-lib-look") === "grid" ? "grid" : "list"; } catch (e) { /* storage off */ }
const selIds = () => [...new Set([...lib.sel.values()].flat())];
const clearSel = () => lib.sel.clear();
// one file per selected row: the version shown for a book (lists hold books, not every version)
const selReps = () => [...lib.sel.keys()].map(k => lib.rep.get(k)).filter(Boolean);
const selWord = () => lib.mode === "books" ? "book" : "file";

const LIB_COLS = {
  books: [["title", "Title", "c-title"], ["category", "Category", "c-category"], ["year", "Year", "num c-year"],
    ["format", "Formats", "c-formats"], ["volume", "Where", "c-drive"], [null, "Library", "c-lib"]],
  files: [["title", "Title", "c-title"], ["authors", "Authors", "c-authors"], ["category", "Category", "c-category"],
    ["year", "Year", "num c-year"], ["format", "Format", "c-format"], ["size", "Size", "num c-size"],
    ["volume", "Drive", "c-drive"], [null, "Copies", "num c-copies"]],
};

// Columns: which ones are hidden and how wide they are, for Books and Files apart, kept
// in this browser. Until an edge is dragged there are no widths and app.css shares the
// space out; from then on every column has its own, and the table scrolls when they need
// more room than there is.
const COL_MIN = 56, COL_MAX = 900;
const colKey = ([sort, label]) => sort || label.toLowerCase();
const colPrefs = { books: { hidden: [], widths: null }, files: { hidden: [], widths: null } };
try {
  const saved = JSON.parse(localStorage.getItem("shelfwise-lib-columns")) || {};
  for (const [mode, prefs] of Object.entries(colPrefs)) {
    const keys = LIB_COLS[mode].map(colKey), { hidden, widths } = saved[mode] || {};
    if (Array.isArray(hidden)) prefs.hidden = hidden.filter(k => k !== "title" && keys.includes(k));
    if (widths && keys.every(k => widths[k] >= COL_MIN && widths[k] <= COL_MAX)) prefs.widths = widths;
  }
} catch (e) { /* storage off or unreadable: default columns */ }
function saveColumns() {
  try { localStorage.setItem("shelfwise-lib-columns", JSON.stringify(colPrefs)); } catch (e) { /* storage off */ }
}
let libCovers = true;
try { libCovers = localStorage.getItem("shelfwise-lib-covers") !== "off"; } catch (e) { /* storage off */ }
function setLibCovers(on) {
  libCovers = on;
  try { localStorage.setItem("shelfwise-lib-covers", on ? "on" : "off"); } catch (e) { /* storage off */ }
}
// A larger window over the page, for a list to look through: its heading, its body and
// its buttons. It closes with Esc, with × and with closeSheet().
function openSheet(title, body, foot) {
  $("#sheet-title").textContent = title;
  put($("#sheet-body"), body);
  put($("#sheet-foot"), foot);
  if (!$("#sheet").open) $("#sheet").showModal();
}
const closeSheet = () => $("#sheet").close();

const mark = (b, on) => { b.classList.toggle("on", on); b.setAttribute("role", "radio"); b.setAttribute("aria-checked", String(on)); };
const colShown = col => !colPrefs[lib.mode].hidden.includes(colKey(col));
const clampCol = w => Math.round(Math.max(COL_MIN, Math.min(COL_MAX, w)));

function applyWidths() {
  const table = $("#lib-table"), { widths } = colPrefs[lib.mode];
  table.classList.toggle("sized", !!widths);
  let total = 40;  // the tick box column
  for (const th of $$("th[data-col]", table)) {
    th.style.width = widths ? widths[th.dataset.col] + "px" : "";
    if (widths) total += widths[th.dataset.col];
  }
  table.style.minWidth = widths ? total + "px" : "";
}
// The first change starts from the widths on screen, so nothing jumps.
function ownWidths() {
  const prefs = colPrefs[lib.mode];
  if (prefs.widths) return prefs.widths;
  prefs.widths = {};
  const shown = Object.fromEntries($$("#lib-table th[data-col]").map(th => [th.dataset.col, th.offsetWidth]));
  for (const col of LIB_COLS[lib.mode]) prefs.widths[colKey(col)] = clampCol(shown[colKey(col)] || 110);
  return prefs.widths;
}
function setWidth(key, w) {
  ownWidths()[key] = clampCol(w);
  applyWidths();
}
function fitColumn(key) {
  ownWidths();
  const table = $("#lib-table"), wrap = table.parentElement, at = wrap.scrollLeft;
  table.classList.add("measuring");
  const w = $(`th[data-col="${key}"]`, table).offsetWidth + 1;
  table.classList.remove("measuring");
  setWidth(key, w);
  wrap.scrollLeft = at;
  saveColumns();
}
function columnEdge(key) {
  const edge = h("span", { class: "col-edge", title: "Drag to change the width. Double-click to fit the longest text." });
  edge.addEventListener("pointerdown", e => {
    if (e.button !== 0) return;
    e.preventDefault();
    edge.setPointerCapture(e.pointerId);
    const from = e.clientX, start = edge.parentElement.offsetWidth;
    let moved = false;
    const move = ev => {
      if (!moved && Math.abs(ev.clientX - from) < 3) return;  // a click is not a drag
      moved = true;
      setWidth(key, start + ev.clientX - from);
    };
    edge.classList.add("on");
    edge.addEventListener("pointermove", move);
    edge.addEventListener("lostpointercapture", () => {
      edge.removeEventListener("pointermove", move);
      edge.classList.remove("on");
      if (moved) saveColumns();
    }, { once: true });
  });
  edge.addEventListener("click", e => e.stopPropagation());  // the heading under it sorts
  edge.addEventListener("dblclick", e => { e.stopPropagation(); fitColumn(key); });
  return edge;
}
function renderColumnMenu() {
  const prefs = colPrefs[lib.mode];
  const covers = h("input", { type: "checkbox", checked: libCovers });
  covers.addEventListener("change", () => { setLibCovers(covers.checked); loadLibrary(); });
  put($("#lib-columns .menu"),
    h("label", { class: "toggle" }, covers, "Covers"),
    ...LIB_COLS[lib.mode].filter(col => colKey(col) !== "title").map(col => {
      const key = colKey(col), box = h("input", { type: "checkbox", checked: colShown(col) });
      box.addEventListener("change", () => {
        prefs.hidden = box.checked ? prefs.hidden.filter(k => k !== key) : [...prefs.hidden, key];
        // with widths of your own, Title takes the room of a hidden column and gives it back
        if (prefs.widths) prefs.widths.title = clampCol(Math.max(180, prefs.widths.title + (box.checked ? -1 : 1) * prefs.widths[key]));
        saveColumns();
        loadLibrary();
      });
      return h("label", { class: "toggle" }, box, col[1]);
    }),
    h("button", { type: "button", class: "reset", title: "Show the covers and every column, with the original widths", onclick: () => {
      colPrefs[lib.mode] = { hidden: [], widths: null };
      saveColumns();
      setLibCovers(true);
      loadLibrary();
    } }, "Reset columns"));
}

function selectAllBox() {
  const all = h("input", { type: "checkbox", id: "lib-all", "aria-label": "Select all on this page" });
  all.addEventListener("change", () => {
    for (const r of lib.page) all.checked ? lib.sel.set(r.key, r.ids) : lib.sel.delete(r.key);
    loadLibrary();
  });
  return all;
}
const markAll = () => { $("#lib-all").checked = lib.page.length > 0 && lib.page.every(r => lib.sel.has(r.key)); };
// the tick box of one entry; el() is its row or card
function selectBox({ key, ids }, el) {
  const box = h("input", { type: "checkbox", checked: lib.sel.has(key), "aria-label": "Select" });
  box.addEventListener("click", e => e.stopPropagation());
  box.addEventListener("change", () => {
    box.checked ? lib.sel.set(key, ids) : lib.sel.delete(key);
    el().classList.toggle("selected", box.checked);
    markAll();
    renderBulk();
  });
  return box;
}

// Covers have no headings to click, so the order is chosen from a list there.
const SORT_LABEL = {
  title: ["Title, A to Z", "Title, Z to A"], authors: ["Author, A to Z", "Author, Z to A"],
  year: ["Year, oldest first", "Year, newest first"], size: ["Size, smallest first", "Size, largest first"],
  category: ["Category, A to Z", "Category, Z to A"], format: ["Format, A to Z", "Format, Z to A"], volume: ["Drive, A to Z", "Drive, Z to A"],
};
function renderSort() {
  const keys = Object.keys(SORT_LABEL).filter(k => lib.mode === "files" || BOOK_SORTABLE.includes(k));
  put($("#lib-sort"), ...keys.flatMap(k => ["asc", "desc"].map((dir, i) => h("option", { value: `${k}:${dir}` }, SORT_LABEL[k][i]))));
  $("#lib-sort").value = `${lib.sort}:${lib.dir}`;
}
$("#lib-sort").addEventListener("change", e => {
  [lib.sort, lib.dir] = e.target.value.split(":");
  reloadLibrary();
});
function setLibLook(look) {
  lib.look = look;
  try { localStorage.setItem("shelfwise-lib-look", look); } catch (e) { /* storage off */ }
  loadLibrary();
}
$$("#lib-look button").forEach(b => b.addEventListener("click", () => setLibLook(b.dataset.look)));

function libHead() {
  const all = selectAllBox();
  put($("#lib-table thead"), h("tr", {}, h("th", { class: "pick" }, all),
    ...LIB_COLS[lib.mode].filter(colShown).map(col => {
      const [sort, label, cls] = col;
      const th = h("th", { "aria-sort": sort === lib.sort ? (lib.dir === "asc" ? "ascending" : "descending") : null, class: cls + (sort === lib.sort ? " sorted" + (lib.dir === "desc" ? " desc" : "") : ""), "data-sort": sort, "data-col": colKey(col) },
        sort ? h("button", { type: "button", class: "link col-name" }, label) : h("span", { class: "col-name" }, label), columnEdge(colKey(col)));
      if (sort) th.addEventListener("click", () => {
        if (lib.sort === sort) lib.dir = lib.dir === "asc" ? "desc" : "asc";
        else { lib.sort = sort; lib.dir = ["size", "year"].includes(sort) ? "desc" : "asc"; }
        reloadLibrary().then(() => $(`#lib-table th[data-sort="${sort}"] .col-name`)?.focus({ preventScroll: true }));
      });
      return th;
    }), h("th", { class: "fill" })));
  $("#lib-table").className = "grid mode-" + lib.mode;
  applyWidths();
  renderColumnMenu();
}

const copiedText = when => when ? "In the library folder since " + new Date(when).toLocaleString() : "";
const fmtBadge = f => h("span", { class: "badge fmt-" + f }, f);

// one book (or file) as a large cover with its title underneath
function libCard(f, entry) {
  const books = lib.mode === "books", name = f.title || f.filename;
  const card = h("li", { class: "card" + (f.in_library ? " copied" : "") + (lib.sel.has(entry.key) ? " selected" : "") },
    coverOf(f.sha256, name),
    h("div", { class: "txt" },
      h("div", { class: "ttl" }, h("button", { type: "button", class: "link t1", dataset: { open: f.id }, title: [name, f.authors, f.category, f.filename].filter(Boolean).join("\n"), onclick: () => openDrawer(f.id) }, name)),
      h("div", { class: "t2" }, [f.authors, f.year].filter(Boolean).join(" · ") || "—")),
    h("div", { class: "tags" }, h("label", { class: "pick" }, selectBox(entry, () => card)), books ? f.formats.map(fmtBadge) : fmtBadge(f.format),
      f.in_library ? h("span", { class: "pill keep", title: copiedText(f.in_library) }, "in library") : null));
  return card;
}

// ---- titles that can be cleaned up: proposed in one window, changed only when chosen
const FIX_KINDS = {
  number: ["Only a number", "The title and author come from the online lookup of the ISBN."],
  site: ["Site's name", "The name of the site the file came from is removed."],
  author: ["Author in the title", "The author goes to its own field."],
  swapped: ["Title and author exchanged", "Each goes to its place."],
  dashes: ["Dashes", "The words are separated by spaces again."],
};
let fixes = [];
async function loadFixes() {
  try { fixes = (await api("/api/titles/fixes")).items; } catch (e) { fixes = []; }
  $("#lib-fixes").hidden = !fixes.length;
  $("#lib-fixes").textContent = `Clean up titles (${fixes.length})`;
}
// The answer is on the button itself: a toast would stay behind the window.
function copyButton(text) {
  const b = h("button", { type: "button", class: "link", title: "Copy this title, to look for the book somewhere else", "aria-label": `Copy ${text}`,
    onclick: async () => {
      let done = true;
      try { await navigator.clipboard.writeText(text); } catch (e) { done = false; }
      b.textContent = done ? "Copied" : "Not copied";
      setTimeout(() => (b.textContent = "Copy"), 1500);
    } }, "Copy");
  return b;
}
// To check a book before its title is corrected: copy the title, or see the file.
function fixTools(p) {
  const problem = h("div", { class: "sub", role: "status" });  // here, because a toast would stay behind the window
  return [h("div", { class: "now-tools" }, copyButton(p.title),
    h("button", { type: "button", class: "link", title: p.filename, "aria-label": `Show ${p.title} in its folder`, onclick: async () => {
      problem.textContent = "";
      try { await api("/api/open", { sha: p.shas[0], reveal: true }); } catch (e) { problem.textContent = `Not opened: ${e.message}.`; }
    } }, "Show in folder")), problem];
}
// One kind of correction is shown at a time, and "Correct" acts only on what is shown:
// ticks in the other kinds wait there, and the bottom line says how many there are.
function showFixes() {
  fixes = fixes.filter(p => !p.kept);
  for (const p of fixes) p.picked ??= p.sure;
  const kinds = () => Object.keys(FIX_KINDS).filter(k => fixes.some(p => p.kind === k));
  let kind = kinds()[0];
  let last = null;  // the last change made here: { text, undo, back }, the only one that can be undone
  const body = h("div", { class: "fixes" });
  const total = h("span", { class: "sub fix-total", role: "status" });
  const open = () => fixes.filter(p => !p.kept);
  const shown = () => open().filter(p => p.kind === kind);

  const go = h("button", { type: "button", onclick: async () => {
    const picked = shown().filter(p => p.picked), before = fixes;
    go.disabled = true;
    const ok = await change("/api/titles/fix", { shas: picked.flatMap(p => p.shas),
      typed: picked.filter(p => p.typed).map(p => ({ shas: p.shas, ...p.typed })) },
      picked.length === 1 ? `Corrected. The title is now “${picked[0].typed?.title || picked[0].new_title}”.` : `${plural(picked.length, "title")} corrected.`,
      () => { fixes = before; });
    if (ok) fixes = fixes.filter(p => !picked.includes(p));
    if (!kinds().includes(kind)) kind = kinds()[0];
    draw();
  } });
  // Everything is answered in the window: a toast would stay behind it.
  const change = async (path, data, text, back) => {
    try {
      const r = await api(path, data);
      offerUpdate(r);
      last = { text, undo: r.undo, back, kind };
      loadLibrary();
      return true;
    } catch (e) { last = { text: e.message, error: true }; return false; }
  };
  const undo = async () => {
    const { undo: id, back, kind: was } = last;
    if (await change("/api/undo", { id }, "Undone.", null)) { back(); kind = was; }
    last.undo = null;
    draw();
  };
  const keep = async p => {
    if (await change("/api/titles/keep", { shas: p.shas }, `“${p.title}” is left as it is.`, () => { p.kept = false; })) p.kept = true;
    draw();
  };
  const count = () => {
    const here = shown().filter(p => p.picked).length, all = open().filter(p => p.picked).length;
    go.disabled = !here;
    go.textContent = here === 1 ? "Correct this title" : here ? `Correct these ${here} titles` : "Correct these titles";
    total.textContent = kinds().length > 1 ? `Selected: ${here} of ${shown().length} here, ${all} of ${open().length} in all kinds` : `Selected: ${here} of ${shown().length}`;
    const left = open().length;
    $("#lib-fixes").hidden = !left;
    $("#lib-fixes").textContent = `Clean up titles (${left})`;
  };

  const who = (title, authors, cls) => [h("div", { class: cls }, title), h("div", { class: "sub" }, authors || "—")];
  // The corrected title and author; "Edit" writes others in their place, and ticks the line.
  const corrected = (p, tick) => {
    const cell = h("td", {});
    const show = () => {
      const t = p.typed || { title: p.new_title, authors: p.new_authors };
      const edit = h("button", { type: "button", class: "link", "aria-label": `Edit the correction of ${p.title}`, onclick: write }, "Edit");
      put(cell, who(t.title, t.authors, "t1"), p.kept ? null : h("div", { class: "now-tools" }, edit,
        p.typed ? h("button", { type: "button", class: "link", title: "Forget what you wrote here", onclick: () => { p.typed = null; show().focus(); } }, "Back to the proposal") : null));
      return edit;
    };
    const write = () => {
      const t = p.typed || { title: p.new_title, authors: p.new_authors || p.authors };
      const title = h("input", { "aria-label": "Title", placeholder: "Title" }), authors = h("input", { "aria-label": "Authors", placeholder: "Several: Author 1 & Author 2" });
      title.value = t.title;
      authors.value = t.authors || "";
      const typed = () => {  // kept while typing: "Correct" can be pressed at once
        p.typed = { title: title.value.trim() || p.new_title, authors: authors.value.trim() };
        tick(true);
      };
      title.addEventListener("input", typed);
      authors.addEventListener("input", typed);
      put(cell, h("div", { class: "fix-edit", onkeydown: e => {
        if (e.key !== "Escape" && (e.key !== "Enter" || e.target.tagName !== "INPUT")) return;
        e.preventDefault();  // Escape would close the window
        e.stopPropagation();
        show().focus();
      } }, title, authors, h("div", {}, h("button", { type: "button", class: "link", onclick: () => show().focus() }, "Done"))));
      title.focus();
      title.select();
    };
    show();
    return cell;
  };

  const table = () => {
    const rows = fixes.filter(p => p.kind === kind);
    const all = h("input", { type: "checkbox", disabled: !shown().length, onchange: () => {
      rows.forEach((p, i) => { if (!p.kept) boxes[i].checked = p.picked = all.checked; });
      count();
    } });
    const sync = () => { all.checked = shown().length > 0 && shown().every(p => p.picked); count(); };
    const boxes = rows.map(p => h("input", { type: "checkbox", checked: p.picked && !p.kept, disabled: !!p.kept, "aria-label": `Correct ${p.title}`,
      onchange: e => { p.picked = e.target.checked; sync(); } }));
    sync();
    return h("section", {},
      h("label", { class: "check fix-kind" }, all, h("b", {}, "Select all"), h("span", { class: "sub" }, FIX_KINDS[kind][1])),
      h("div", { class: "table-wrap" }, h("table", { class: "grid" },
        h("thead", {}, h("tr", {}, h("th", { class: "pick" }, h("span", { class: "unseen" }, "Correct")), h("th", {}, "Now"), h("th", {}, "Corrected"), h("th", {}, h("span", { class: "unseen" }, "Leave as is")))),
        h("tbody", {}, rows.map((p, i) => h("tr", { class: p.kept ? "kept" : null },
          h("td", { class: "pick" }, boxes[i]),
          h("td", { title: p.filename }, who(p.title, p.authors, "was"), fixTools(p)),
          corrected(p, on => { p.picked = boxes[i].checked = on; sync(); }),
          h("td", {}, p.kept ? h("span", { class: "sub" }, "Left as is")
            : h("button", { type: "button", class: "link", title: "The title in the Now column is right", onclick: () => keep(p) }, "Leave as is"))))))));
  };
  const draw = () => {
    const tabs = kinds().map(k => {
      const b = h("button", { type: "button", onclick: () => { kind = k; draw(); $("#sheet-body").scrollTop = 0; $(".fix-kinds .on").focus(); } },
        FIX_KINDS[k][0], h("span", { class: "sub" }, fixes.filter(p => p.kind === k && !p.kept).length));
      mark(b, k === kind);
      return b;
    });
    put(body,
      h("p", { class: "hint" }, "Only the catalog changes: your files stay as they are. A line without a tick is a guess, so look at it first. ",
        h("b", {}, "Edit"), " lets you write another title or author. ",
        h("b", {}, "Leave as is"), " refuses the correction: the title stays like in the Now column and is not proposed again."),
      tabs.length ? h("div", { class: "segmented fix-kinds", role: "radiogroup", "aria-label": "Kind of correction" }, tabs) : null,
      h("p", { class: "fix-done" + (last?.error ? " err" : ""), role: "status", hidden: !last }, last?.text,
        last?.undo ? h("button", { type: "button", class: "link", onclick: undo }, "Undo") : null),
      tabs.length ? table() : h("p", {}, "No title left to clean up."));
    count();
  };
  draw();
  openSheet("Clean up titles", body, [total, h("button", { type: "button", class: "secondary", onclick: closeSheet }, "Close"), go]);
}
$("#lib-fixes").addEventListener("click", showFixes);

async function loadLibrary() {
  if (!CATS.length) await loadCategoryList();
  renderFacets();
  const missing = $("#lib-missing").checked;
  const params = new URLSearchParams({ ...libraryFilter(), sort: lib.sort, dir: lib.dir, offset: lib.offset, limit: lib.limit });
  const books = lib.mode === "books";
  const data = await api((books ? "/api/books?" : "/api/files?") + params);
  if (VIEW === "library") $("#page-sub").textContent = books ? `${plural(data.total, "book")} · ${plural(data.files, "file")}` : plural(data.total, "file");
  const grid = lib.look === "grid";
  $$("#lib-mode button").forEach(b => mark(b, b.dataset.mode === lib.mode));
  $$("#lib-look button").forEach(b => mark(b, b.dataset.look === lib.look));
  $("#lib-list").hidden = $("#lib-columns").hidden = grid;
  $("#lib-grid").hidden = $("#lib-sort").hidden = !grid;
  $("#lib-clear").hidden = !libFiltered();
  const tbody = $("#lib-table tbody");
  lib.page = data.items.map(f => ({ key: books ? "b:" + f.key : "f:" + f.id, ids: books ? f.file_ids : [f.id] }));
  data.items.forEach((f, i) => {
    lib.rep.set(lib.page[i].key, f.id);
    lib.names.set(lib.page[i].key, { title: f.title || f.filename, authors: f.authors, sha256: f.sha256 });
  });
  lib.total = books ? data.files : data.total;
  $("#lib-missing-note").hidden = !missing || !data.items.length;
  $("#missing-forget-all").textContent = lib.total === 1 ? "Remove it from catalog…" : `Remove all ${lib.total} from catalog…`;
  // only the view in use is drawn; the other is emptied, so there is one "select all" box
  put($("#lib-table thead"));
  put(tbody);
  put($("#lib-grid"));
  if (grid) renderSort(); else libHead();
  if (!data.items.length) {
    const msg = SUMMARY && SUMMARY.files === 0
      ? "The catalog is empty. Go to “Drives & scan” to scan your first folder."
      : `No ${selWord()}s match.`;
    const none = [msg, libFiltered() ? h("div", {}, h("button", { type: "button", class: "secondary", onclick: clearFilters }, "Clear search and filters")) : null];
    if (grid) put($("#lib-grid"), h("div", { class: "empty cards-empty" }, none));
    else put(tbody, h("tr", { class: "none" }, h("td", { colspan: 10, class: "empty" }, none)));
  } else if (grid) {
    put($("#lib-grid"),
      h("div", { class: "grid-head" }, h("label", { class: "check" }, selectAllBox(), "Select all on this page")),
      h("ul", { class: "cards" }, data.items.map((f, i) => libCard(f, lib.page[i]))));
  } else {
    put(tbody, ...data.items.map((f, i) => {
      const { key } = lib.page[i], box = selectBox(lib.page[i], () => tr);
      // the full text of what a narrow column cuts, plus the file name
      const tip = [f.title, f.authors, f.filename, copiedText(f.in_library)].filter(Boolean).join("\n");
      const name = f.title || f.filename, open = h("button", { type: "button", class: "link t1", dataset: { open: f.id } }, name);  // a click reaches the row
      const titled = (...text) => libCovers ? withCover(f.sha256, name, ...text) : text;
      const cells = (books ? [
        h("td", { class: "c-title", title: tip },
          titled(open, h("div", { class: "t2" }, f.authors || "—"))),
        h("td", {}, categoryCell(f)),
        h("td", { class: "num" }, f.year || ""),
        h("td", {}, h("span", { class: "fmts" }, f.formats.map(fmtBadge)),
          f.files > f.versions ? h("span", { class: "sub copies", title: "identical copies in the catalog" }, ` ×${f.files}`) : null),
        h("td", { class: "sub", title: f.volumes.join(", ") }, f.volumes.join(" · ")),
        h("td", { title: copiedText(f.in_library) }, f.in_library ? h("span", { class: "pill keep" }, "in library") : h("span", { class: "sub" }, "—")),
      ] : [
        h("td", { title: tip }, titled(open)),
        h("td", { title: f.authors || "" }, f.authors || h("span", { class: "sub" }, "—")),
        h("td", {}, categoryCell(f)),
        h("td", { class: "num" }, f.year || ""),
        h("td", {}, fmtBadge(f.format)),
        h("td", { class: "num" }, size(f.size)),
        h("td", { title: f.volume }, f.volume),
        h("td", { class: "num" }, f.copies > 1 ? h("span", { class: "badge warn" }, "×" + f.copies) : ""),
      ]).filter((_, n) => colShown(LIB_COLS[lib.mode][n]));
      const tr = h("tr", { dataset: { id: f.id }, onclick: () => openDrawer(f.id), class: (f.in_library ? "copied" : "") + (lib.sel.has(key) ? " selected" : "") },
        h("td", { class: "pick" }, box), ...cells, h("td", { class: "fill" }));
      return tr;
    }));
  }
  if ($("#lib-all")) markAll();
  const pager = $("#lib-pager");
  const end = Math.min(data.offset + data.items.length, data.total);
  put(pager,
    data.total ? `${data.offset + 1}–${end} of ${data.total}` : "",
    h("button", { class: "secondary", disabled: data.offset === 0, onclick: () => { lib.offset = Math.max(0, lib.offset - lib.limit); libTop(); loadLibrary(); } }, "Previous"),
    h("button", { class: "secondary", disabled: end >= data.total, onclick: () => { lib.offset += lib.limit; libTop(); loadLibrary(); } }, "Next"),
  );
  renderBulk();
}

// category tree on the left of All books
function renderFacets() {
  const cur = $("#lib-category").value;
  const d = CATINFO || { books: 0, review: 0, uncategorized: 0 };
  const item = (value, label, count, cls = "") => h("button", {
    type: "button", class: "facet " + cls + (cur === value ? " on" : ""),
    onclick: () => { $("#lib-category").value = value; reloadLibrary(); } },
    h("span", { class: "name" }, label), count ? h("span", { class: "n" }, count) : null);
  // counts include sub-categories, as the filter does; empty categories are left out and
  // a sub-category shows only under the selected branch
  const total = path => CATS.reduce((n, c) => n + (c.path === path || c.path.startsWith(path + "/") ? c.books || 0 : 0), 0);
  const visible = CATS.filter(c => {
    if (!total(c.path)) return false;
    const parent = c.path.includes("/") ? c.path.slice(0, c.path.lastIndexOf("/")) : null;
    return !parent || cur === parent || cur.startsWith(parent + "/");
  });
  put($("#lib-facets"),
    h("div", { class: "facet-head" }, "Categories"),
    item("", "All", null),
    d.review ? item("__review__", "To review", d.review, "warn") : null,
    item("__none__", "No category", d.uncategorized, "warn"),
    h("div", { class: "facet-sep" }),
    ...visible.map(c => item(c.path, c.path.split("/").pop(), total(c.path), "depth-" + Math.min(c.path.split("/").length - 1, 3))));
}

function renderBulk() {
  const n = lib.sel.size;
  $("#bulk").hidden = n === 0;
  $("#bulk-count").textContent = `${plural(n, selWord())} selected`;
  const away = selAway();
  $("#bulk-away").textContent = away ? `${away} not on this page: show` : "Show";
  $("#bulk-away").classList.toggle("away", away > 0);
  const missing = $("#lib-missing").checked;  // there is nothing to copy of a missing file
  $("#bulk-forget").hidden = !missing;
  $("#bulk-consolidate").hidden = missing;
  $("#bulk-join").hidden = missing || n < 2;
  if (n && !$("#bulk-list").options.length) fillListSelect();
}
// The selection stays when you search again, so books can be gathered from several
// searches. What is ticked but not in view is always counted, and shown on request.
const selAway = () => { const here = new Set(lib.page.map(r => r.key)); return [...lib.sel.keys()].filter(k => !here.has(k)).length; };
const awayNote = () => { const n = selAway(); return n ? `${n} of them ${n === 1 ? "is" : "are"} not on the page you are looking at.\n\n` : ""; };
function showSelection() {
  const drop = key => { lib.sel.delete(key); loadLibrary(); lib.sel.size ? showSelection() : closeSheet(); };
  const clear = () => { clearSel(); loadLibrary(); closeSheet(); };
  openSheet(`${plural(lib.sel.size, selWord())} selected`,
    h("ul", { class: "picked-list" }, [...lib.sel.keys()].map(key => {
      const b = lib.names.get(key);
      return h("li", {}, withCover(b.sha256, b.title, h("div", { class: "t1" }, b.title), h("div", { class: "sub" }, b.authors || "—")),
        h("button", { type: "button", class: "icon-btn", title: "Take out of the selection", "aria-label": `Take ${b.title} out of the selection`, onclick: () => drop(key) }, "×"));
    })),
    [h("button", { type: "button", class: "secondary", onclick: clear }, "Clear the selection"), h("button", { type: "button", onclick: closeSheet }, "Done")]);
}
$("#bulk-away").addEventListener("click", showSelection);
async function bulk(path, body, msg) {
  try {
    const r = await api(path, { file_ids: selIds(), ...body });
    offerUpdate(r);
    toast(msg, false, r.undo);
    clearSel();
    await loadCategoryList();
    loadLibrary();
  } catch (e) { toast(e.message, true); }
}
$("#bulk-setcat").addEventListener("click", async () => {
  const category = await promptBox(awayNote() + "Use / for sub-categories. It is kept after rescans and wins over automatic suggestions.", "",
    { title: `Category for ${plural(lib.sel.size, selWord())}`, placeholder: "e.g. Development/Java", categories: true, ok: "Set category" });
  if (!category || !category.trim()) return;
  bulk("/api/category/set", { category: category.trim() }, `Category set to ${category.trim()}.`);
});
$("#bulk-join").addEventListener("click", async () => {
  const picked = [...lib.sel.keys()].map(k => lib.names.get(k)), n = picked.length;
  const names = picked.slice(0, 6).map(b => `• ${b.title}${b.authors ? ` (${b.authors})` : ""}`).join("\n\n") + (n > 6 ? `\n\n• and ${n - 6} more` : "");
  if (!await confirmBox(`${awayNote()}${names}\n\nTheir files become versions of one book, on one row. No file, title or author changes. To separate them again, use Duplicates.`,
    { title: `Are these ${plural(n, selWord())} the same book?`, ok: "Join as one book" })) return;
  try {
    const r = await api("/api/join", { file_ids: selIds() });
    toast("Joined as one book.", false, r.undo);
    clearSel();
    await loadSummary();
    loadLibrary();
  } catch (e) { toast(e.message, true); }
});
$("#bulk-auto").addEventListener("click", () => bulk("/api/category/clear", {}, "Back to automatic suggestions."));
$("#bulk-none").addEventListener("click", () => { clearSel(); loadLibrary(); });
$("#bulk-filename").addEventListener("click", async () => {
  const n = lib.sel.size;
  if (!await confirmBox(awayNote() + `Each book takes its title (and its author, when the name has one, e.g. “Title - Author”) from its own file name. You can undo it per book in its details.`,
    { title: `Use the file name as the title of ${plural(n, selWord())}?`, ok: "Use file names" })) return;
  try {
    const r = await api("/api/book/use-filename", { file_ids: selIds() });
    offerUpdate(r);
    toast(`${plural(r.changed, "file")} now use their file name` + (r.skipped ? `; ${r.skipped} skipped (no usable name).` : "."));
    clearSel(); loadLibrary();
  } catch (e) { toast(e.message, true); }
});
$("#bulk-author").addEventListener("click", async () => {
  const a = await promptBox(awayNote() + "Several authors: Author 1 & Author 2. Leave empty to forget authors you set before.", "",
    { title: `Author for ${plural(lib.sel.size, selWord())}`, placeholder: "e.g. Isaac Asimov", ok: "Set author" });
  if (a === null) return;
  bulk("/api/book/info", { authors: a }, a.trim() ? `Author set to ${a.trim()}.` : "Back to the files' own authors.");
});

// "Original missing": forget the records of files that are gone. The server removes only
// records flagged as missing, so a book that is still there can never be removed here.
async function forgetMissing(n, body) {
  if (!await confirmBox("Only the records in the catalog are removed. No file on your drives is moved or deleted, and copies in the library folder stay there.\n\n" +
    "This cannot be undone here, but if a file comes back to its folder, the next scan adds it again with the category and title you set.",
    { title: `Remove ${plural(n, "missing file")} from the catalog?`, ok: "Remove from catalog", danger: true })) return;
  try {
    const r = await api("/api/files/forget-missing", body);
    toast(`${plural(r.removed, "missing file")} removed from the catalog.`);
    clearSel();
    await loadSummary();
    reloadLibrary();
  } catch (e) { toast(e.message, true); }
}
$("#bulk-forget").addEventListener("click", () => forgetMissing(selIds().length, { file_ids: selIds() }));
$("#missing-forget-all").addEventListener("click", () => forgetMissing(lib.total, { filter: libraryFilter() }));

// back to the first row: inside the list, and on the page when its top has scrolled away
const libTop = () => {
  $("#lib-list").scrollTop = 0;
  if ($(".lib-main").getBoundingClientRect().top < 0) scrollTo(0, 0);
};
const libFiltered = () => { const f = libraryFilter(); return !!(f.q || f.volume || f.format || f.category || f.copied || f.missing === "1"); };
function clearFilters() {
  if ($("#lib-missing").checked) clearSel();  // the same as turning it off by hand
  $("#lib-missing").checked = false;
  for (const id of ["#lib-q", "#lib-volume", "#lib-format", "#lib-copied", "#lib-category"]) $(id).value = "";
  reloadLibrary();
  $("#lib-q").focus();
}
$("#lib-clear").addEventListener("click", clearFilters);
const reloadLibrary = () => { lib.offset = 0; libTop(); return loadLibrary(); };
$("#lib-missing").addEventListener("change", clearSel);  // what was ticked is not in the other list
// ↓ and ↑ go from the search to the list and from one book to the next; Space ticks
$("#lib-q").addEventListener("keydown", e => {
  const first = $(".lib-main [data-open]");
  if (e.key === "ArrowDown" && first) { e.preventDefault(); first.focus(); }
});
$("#lib-table").addEventListener("keydown", e => {
  if (!e.target.dataset.open || e.ctrlKey || e.metaKey || e.altKey) return;
  const row = e.target.closest("tr");
  if (e.key === " ") { e.preventDefault(); $(".pick input", row).click(); }
  if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
  e.preventDefault();
  const next = e.key === "ArrowDown" ? row.nextElementSibling : row.previousElementSibling;
  (next ? $("[data-open]", next) : e.key === "ArrowUp" ? $("#lib-q") : null)?.focus();
});
$("#lib-q").addEventListener("input", debounce(reloadLibrary, 250));
for (const id of ["#lib-volume", "#lib-format", "#lib-copied", "#lib-missing"]) $(id).addEventListener("change", reloadLibrary);
function setLibMode(mode) {
  lib.mode = mode;
  try { localStorage.setItem("shelfwise-lib-mode", mode); } catch (e) { /* storage off */ }
  if (mode === "books" && !BOOK_SORTABLE.includes(lib.sort)) { lib.sort = "title"; lib.dir = "asc"; }
  clearSel();
  reloadLibrary();
}
const BOOK_SORTABLE = ["title", "authors", "category", "year", "format", "volume"];
$$("#lib-mode button").forEach(b => b.addEventListener("click", () => setLibMode(b.dataset.mode)));
function showCategoryInLibrary(path) {
  $("#lib-q").value = "";
  $("#lib-category").value = path;
  lib.offset = 0;
  show("library");
}

// ------------------------------------------------------------------ reading lists
// Lists are stored apart from the catalog; nothing here changes books or files.

const lists = { all: [], current: null, setup: false, phone: null, device: null };

function libraryFilter() {
  return { q: $("#lib-q").value.trim(), volume: $("#lib-volume").value, format: $("#lib-format").value,
    category: $("#lib-category").value, copied: $("#lib-copied").value, missing: $("#lib-missing").checked ? "1" : "0" };
}

async function fillListSelect() {
  lists.all = (await api("/api/lists")).lists;
  const sel = $("#bulk-list");
  const cur = sel.value;
  put(sel, ...lists.all.map(l => h("option", { value: l.id }, `${l.name} (${l.books})`)), h("option", { value: "__new__" }, "New list…"));
  sel.value = [...sel.options].some(o => o.value === cur) ? cur : sel.options[0].value;
}

async function askListName(title, value = "", text = "") {
  const name = await promptBox(text, value, { title, placeholder: "e.g. To read this summer", ok: "Save" });
  return name === null ? null : name.trim();
}

async function addToList(target, body, what) {
  try {
    let l;
    if (target === "__new__") {
      const name = await askListName("Name of the new list");
      if (!name) return null;
      l = await api("/api/lists/create", { name, ...body });
    } else {
      l = await api("/api/lists/add", { id: target, ...body });
    }
    toast(`${what} in “${l.name}”, which now has ${plural(l.books, "book")}.`);
    await fillListSelect();
    $("#bulk-list").value = l.id;
    return l;
  } catch (e) { toast(e.message, true); return null; }
}

$("#bulk-list-add").addEventListener("click", async () => {
  const l = await addToList($("#bulk-list").value, { file_ids: selReps() }, "Added");
  if (l) { clearSel(); loadLibrary(); }
});
$("#lib-to-list").addEventListener("click", async () => {
  const f = libraryFilter();
  const catName = { __none__: "No category", __review__: "To review" }[f.category] || f.category;
  const desc = [f.q && `“${f.q}”`, catName, f.volume, f.format].filter(Boolean).join(", ");
  const name = await askListName("Save as a new list", desc, "Every book that matches the search and filters goes into the list.");
  if (!name) return;
  try {
    const l = await api("/api/lists/create", { name, filter: f });
    toast(`List “${l.name}” saved with ${plural(l.books, "book")}.`);
    lists.current = l.id;
    show("lists");
  } catch (e) { toast(e.message, true); }
});

async function loadLists() {
  const d = await api("/api/lists");
  lists.all = d.lists;
  if (!lists.all.some(l => l.id === lists.current)) lists.current = lists.all.length ? lists.all[0].id : null;
  put($("#list-index"), lists.all.length ? lists.all.map(l => h("li", {
      class: l.id === lists.current ? "on" : null,
      onclick: () => { lists.current = l.id; loadLists(); } },
    h("span", {}, l.name), h("span", { class: "sub" }, plural(l.books, "book"))))
    : h("li", { class: "empty" }, "No lists yet."));
  $("#list-panel").hidden = !lists.current;
  if (lists.current) await loadList();
  renderPhone(d.phone);
}

async function loadList() {
  const l = await api("/api/lists/" + encodeURIComponent(lists.current));
  $("#list-name").textContent = l.name;
  $("#list-count").textContent = plural(l.books, "book");
  $("#list-download").href = `/export/list/${encodeURIComponent(l.id)}.html`;
  put($("#list-books"), l.items.length ? l.items.map(b => h("tr", {},
      h("td", { title: b.title }, withCover(b.sha256, b.title, b.title)),
      h("td", { title: b.authors }, b.authors || h("span", { class: "sub" }, "—")),
      h("td", {}, b.category || h("span", { class: "sub" }, "—")),
      h("td", { class: "num" }, b.year || ""),
      h("td", {}, h("span", { class: "badge" }, b.format)),
      h("td", {}, h("button", { class: "link danger-link", title: "Remove from this list (the book stays in the catalog)",
        onclick: () => listAction("/api/lists/remove", { shas: [b.sha256] }, "Removed from the list.") }, "Remove"))))
    : h("tr", {}, h("td", { colspan: 6, class: "empty" }, "This list is empty. Add books in All books.")));
  $("#list-gone").hidden = !l.not_in_catalog;
  $("#list-gone").textContent = `${plural(l.not_in_catalog, "book")} of this list ${l.not_in_catalog === 1 ? "is" : "are"} no longer in the catalog (the drive was removed).`;
}

async function listAction(path, body, msg) {
  try {
    await api(path, { id: lists.current, ...body });
    toast(msg);
    $("#bulk-list").replaceChildren();
    await loadLists();
  } catch (e) { toast(e.message, true); }
}

$("#list-new").addEventListener("submit", async e => {
  e.preventDefault();
  try {
    const l = await api("/api/lists/create", { name: $("#list-new-name").value });
    $("#list-new-name").value = "";
    lists.current = l.id;
    $("#bulk-list").replaceChildren();
    loadLists();
  } catch (err) { toast(err.message, true); }
});
$("#list-rename").addEventListener("click", async () => {
  const name = await askListName("Rename the list", $("#list-name").textContent);
  if (name) listAction("/api/lists/rename", { name }, "List renamed.");
});
$("#list-delete").addEventListener("click", async () => {
  if (await confirmBox("Only the list goes; the books stay in the catalog.", { title: `Delete the list “${$("#list-name").textContent}”?`, ok: "Delete list", danger: true }))
    listAction("/api/lists/delete", {}, "List deleted.");
});

// ---- phones and tablets: each device shows the lists chosen for it

const deviceNow = () => lists.phone.devices.find(d => d.id === lists.device);
const pressToggle = (id, on, text, onchange) => h("label", { class: "toggle" },
  h("input", { type: "checkbox", id, checked: on ? "" : null, onchange: e => onchange(e.target.checked) }), text);

function renderPhone(st) {
  lists.phone = st;
  const focus = document.activeElement && document.activeElement.id;
  if (!deviceNow()) { lists.device = st.devices.length ? st.devices[0].id : null; lists.setup = false; }
  const d = deviceNow();
  $("#phone-state").textContent = st.running ? "On" : st.on ? "Not working" : "Off";
  $("#phone-intro").hidden = st.running;
  $("#phone-error").hidden = !st.error;
  $("#phone-error").textContent = st.error || "";
  $("#phone-off").hidden = !st.on;
  put($("#devices"), ...st.devices.map(x => h("button", { type: "button", id: "device-" + x.id, class: x === d ? "on" : null, "aria-pressed": String(x === d),
    onclick: () => { lists.device = x.id; renderPhone(lists.phone); } }, x.name, h("span", { class: "sub" }, plural(x.lists.length, "list")))));
  $("#devices").hidden = !st.devices.length;
  $("#device").hidden = !d;
  if (d) renderDevice(st, d);
  $("#phone-out").hidden = !d || !st.running || !lists.setup;
  renderListDevices();
  clearTimeout(lists.phoneTimer);  // Shelfwise keeps trying by itself: show when it works
  if (st.on && !st.running) lists.phoneTimer = setTimeout(() => {
    if (!$("#view-lists").hidden) api("/api/phone").then(renderPhone).catch(() => {});
  }, 4000);
  if (focus && document.activeElement === document.body && $("#" + CSS.escape(focus))) $("#" + CSS.escape(focus)).focus();
}

function renderDevice(st, d) {
  $("#device-label").textContent = `Lists on “${d.name}”`;
  put($("#device-lists"),
    ...lists.all.map(l => pressToggle(`device-list-${l.id}`, d.lists.includes(l.id), l.name, on => changeDevice(d.id, { lists: { [l.id]: on } }))),
    pressToggle("device-new", d.new, "Lists made later", on => changeDevice(d.id, { new: on })));
  $("#device-hint").textContent = !lists.all.length ? "You have no lists yet. Create one below."
    : !d.lists.length ? "Press the lists this device shows." : "The device shows changes the next time it opens the page.";
  $("#phone-setup").textContent = !st.running && st.on ? "Try again" : st.running && lists.setup ? "Hide QR code" : "Show QR code";
  $("#phone-setup").classList.toggle("secondary", st.running && lists.setup);
  $("#phone-setup").setAttribute("aria-expanded", st.running && lists.setup);
  $("#device-save").href = `/export/device/${encodeURIComponent(d.id)}.html`;
  $("#phone-new").hidden = !st.on;
  if (!st.running) return;
  $("#phone-for").textContent = `Once, on “${d.name}”`;
  $("#phone-qr").src = d.qr || "";
  $("#phone-qr").alt = `QR code with the address of “${d.name}”`;
  $("#phone-qr").hidden = !d.qr;
  $("#phone-url").textContent = d.url;
  $("#phone-others").textContent = d.others.length ? "If that does not open, try: " + d.others.join("  ·  ") : "";
}

// the same choice, seen from the open list
function renderListDevices() {
  $("#list-devices").hidden = !lists.phone.devices.length;
  put($("#list-devices"), ...(lists.phone.devices.length ? [h("span", { class: "sub" }, "Show on"),
    ...lists.phone.devices.map(d => pressToggle(`list-device-${d.id}`, d.lists.includes(lists.current), d.name,
      on => changeDevice(d.id, { lists: { [lists.current]: on } })))] : []));
}

async function phoneAction(path, body = {}, msg = "") {
  try {
    const st = await api(path, body);
    if (st.added) lists.device = st.added;
    renderPhone(st);
    if (msg && !st.error) toast(msg);
    return st;
  } catch (e) {
    toast(e.message, true);
    if (lists.phone) renderPhone(lists.phone);  // the buttons go back to what is saved
    return null;
  }
}
const changeDevice = (id, what, msg) => phoneAction("/api/phone/device", { id, ...what }, msg);

$("#device-add").addEventListener("click", async () => {
  const name = await promptBox("Then choose its lists and scan its QR code with it.", "", { title: "Name of the device", placeholder: "e.g. Phone 1, Tablet", ok: "Add" });
  if (name === null) return;
  if (await phoneAction("/api/phone/device/add", { name })) { lists.setup = true; phoneAction("/api/phone/start"); }
});
$("#device-rename").addEventListener("click", async () => {
  const d = deviceNow(), name = await promptBox("", d.name, { title: "Rename the device", ok: "Save" });
  if (name !== null) changeDevice(d.id, { name }, "Device renamed.");
});
$("#device-remove").addEventListener("click", async () => {
  const d = deviceNow();
  if (await confirmBox("Its icon stops working. Your lists stay.", { title: `Remove “${d.name}”?`, ok: "Remove device", danger: true }))
    phoneAction("/api/phone/device/remove", { id: d.id }, "Device removed.");
});
$("#phone-off").addEventListener("click", () => { lists.setup = false; phoneAction("/api/phone/stop", {}, "Your devices can no longer see the lists. Turning it on again uses the same addresses."); });
$("#phone-setup").addEventListener("click", () => {
  if (lists.phone.running) { lists.setup = !lists.setup; return renderPhone(lists.phone); }
  lists.setup = true;
  phoneAction("/api/phone/start");
});
$("#phone-new").addEventListener("click", async () => {
  const d = deviceNow(), all = !lists.phone.running;  // the port cannot be used: another one, for every device
  if (!await confirmBox(all ? "The icons on all your phones and tablets stop working. Set up each device again with its new code."
    : `The icon on “${d.name}” stops working. Set it up again with the new code. Other devices are not affected.`, { title: all ? "Make new addresses?" : "Make a new address?", ok: all ? "New addresses" : "New address" })) return;
  lists.setup = true;
  phoneAction("/api/phone/new-address", all ? {} : { id: d.id }, all ? "New addresses made." : "New address made.");
});

// ------------------------------------------------------------------ file drawer

async function openFile(id, reveal) {
  try { await api("/api/open", { id, reveal }); }
  catch (e) { toast(e.message, true); }
}

const META_LABEL = {
  embedded: "from inside the file", filename: "guessed from the file name",
  mixed: "title from the file name, the rest from inside the file", manual: "title/author set by you",
};
const META_SHORT = { embedded: "embedded", filename: "from file name", mixed: "partly from file name", manual: "set by you" };

function bookInfoBox(f, refresh) {
  const title = h("input", { value: f.title || "", placeholder: "Title", "aria-label": "Title" });
  const authors = h("input", { value: f.authors || "", placeholder: "Several: Author 1 & Author 2", "aria-label": "Authors" });
  const g = f.filename_guess || {};
  const save = async (path, body, msg) => {
    try {
      const r = await api(path, { shas: [f.sha256], whole_book: true, ...body });
      recheckNotice(r);
      toast(msg, false, r.undo);
      refresh();
      if (VIEW === "library") loadFixes();
    }
    catch (e) { toast(e.message, true); }
  };
  const form = h("form", { class: "info-edit", hidden: true, onsubmit: e => {
      e.preventDefault();
      save("/api/book/info", { title: title.value, authors: authors.value }, "Title and author saved. They stay after rescans.");
    } },
    h("label", {}, "Title", title), h("label", {}, "Authors", authors),
    h("div", { class: "row" },
      h("button", {}, "Save"),
      g.title ? h("button", { type: "button", class: "secondary", title: "Fill in from the file name; press Save to keep it",
        onclick: () => { title.value = g.title; if (g.authors) authors.value = g.authors; title.focus(); } }, "Use file name") : null,
      f.edited ? h("button", { type: "button", class: "secondary", title: "Forget your title and author and use the file's own again",
        onclick: () => save("/api/book/reset", {}, "Back to the file's own metadata.") }, "Undo my changes") : null,
      h("button", { type: "button", class: "link", onclick: () => { form.hidden = true; link.hidden = false; } }, "Cancel")),
    g.title ? h("div", { class: "sub" }, "File name suggests: ", g.title, g.authors ? ` · ${g.authors}` : "") : null);
  const link = h("button", { type: "button", class: "link", onclick: () => { form.hidden = false; link.hidden = true; title.focus(); } },
    "Edit title & author");
  return h("div", { class: "info-box" }, link, form);
}

// The books of the page the panel was opened from, for the previous and next buttons.
// The order is the one at that moment, so a book that leaves the list (accepted, for
// example) does not break the way.
let drawerId = null, drawerOrder = [], drawerFrom = null;
const pageOrder = () => VIEW === "library" ? lib.page.map(r => lib.rep.get(r.key)) : VIEW === "categories" ? REVIEW.map(i => i.id) : [];
function closeDrawer() {
  if ($("#drawer").hidden) return;
  $("#drawer").hidden = true;
  markOpen(null);
  const back = $(`.view:not([hidden]) [data-open="${drawerId}"]`) || (drawerFrom?.isConnected ? drawerFrom : null);
  back?.focus({ preventScroll: true });
}
function markOpen(id) {
  for (const el of $$("#lib-table tr.open")) el.classList.remove("open");
  const row = id && VIEW === "library" ? $(`#lib-table tr[data-id="${id}"]`) : null;
  if (row) { row.classList.add("open"); row.scrollIntoView({ block: "nearest" }); }
}
function stepDrawer(by) {
  const at = drawerOrder.indexOf(drawerId), id = at < 0 ? null : drawerOrder[at + by];
  if (id) openDrawer(id);
}
$("#drawer-prev").addEventListener("click", () => stepDrawer(-1));
$("#drawer-next").addEventListener("click", () => stepDrawer(1));
async function openDrawer(id) {
  const fresh = $("#drawer").hidden, same = drawerId === id;
  drawerId = id;
  const f = await api("/api/files/" + id);
  if (drawerId !== id) return;  // another book was opened meanwhile
  if (fresh || !drawerOrder.includes(id)) drawerOrder = pageOrder();
  if (fresh) drawerFrom = document.activeElement;
  const at = drawerOrder.indexOf(id);
  $("#drawer-prev").hidden = $("#drawer-next").hidden = at < 0;
  $("#drawer-prev").disabled = at < 1;
  $("#drawer-next").disabled = at >= drawerOrder.length - 1;
  if (!same) $("#drawer").scrollTop = 0;
  const main = [
    ["Publisher", f.publisher], ["ISBN", f.isbn], ["Language", f.language], ["Pages", f.pages],
    ["Subjects", f.subjects], ["Online subjects", (f.online_subjects || []).join("; ")],
  ].filter(([, v]) => v !== null && v !== undefined && v !== "");
  const tech = [
    ["Path", f.rel_path], ["Full path", f.full_path], ["Metadata", META_LABEL[f.meta_source] || "none found"],
    ["Read error", f.meta_error], ["SHA-256", f.sha256], ["First seen", f.first_seen], ["Last seen", f.last_seen],
    ["Status", f.missing ? "missing on last scan" : null],
  ].filter(([, v]) => v !== null && v !== undefined && v !== "");
  const catInput = h("input", { value: f.category || "", placeholder: "Choose or type a category", "aria-label": "Category", autocomplete: "off" });
  const catField = combo(catInput, categoryItems).el;
  const refresh = () => { openDrawer(id); if (VIEW === "library") loadLibrary(); };
  const saveCat = async (path, body, msg) => {
    try {
      const r = await api(path, { shas: [f.sha256], whole_book: true, ...body });
      recheckNotice(r);
      toast(msg, false, r.undo);
      await loadCategoryList(); refresh();
      if (VIEW === "categories") loadCategories();
    }
    catch (e) { toast(e.message, true); }
  };
  // add to a list straight from the panel
  const listSel = h("select", { "aria-label": "List" });
  api("/api/lists").then(d => put(listSel, ...d.lists.map(l => h("option", { value: l.id }, l.name)), h("option", { value: "__new__" }, "New list…")));
  const fileRow = (x, format, decision, here) => h("li", { class: here ? "here" : null },
    h("span", { class: "dot" + (driveOnline(x.volume) ? "" : " off"), title: driveOnline(x.volume) ? "connected" : "not connected" }),
    format ? fmtBadge(format) : null,
    h("span", { class: "loc-drive" }, x.volume),
    decision ? h("span", { class: "pill " + decision }, decision === "keep" ? "kept" : "discard") : null,
    here ? h("span", { class: "sub" }, "this file") : h("button", { class: "link", onclick: () => openDrawer(x.id) }, "details"),
    h("span", { class: "path", title: x.rel_path }, x.rel_path));
  const nFiles = 1 + f.copies.length + f.versions.reduce((n, v) => n + v.files.length, 0);
  put($("#drawer-body"),
    h("div", { class: "drawer-top" },
      coverOf(f.sha256, f.title || f.filename, "large"),
      h("div", {},
        h("h2", {}, f.title || f.filename),
        h("div", { class: "sub drawer-who" }, [f.authors, f.year].filter(Boolean).join(" · ") || "No author"))),
    updateBox(f.library_update, id),
    bookInfoBox(f, refresh),
    h("div", { class: "actions" },
      h("button", { onclick: () => openFile(f.id, false) }, "Open"),
      h("button", { class: "secondary", onclick: () => openFile(f.id, true) }, "Show in folder"),
      h("span", { class: "list-add" }, listSel, h("button", { class: "secondary", onclick: async () => {
        await addToList(listSel.value, { shas: [f.sha256] }, "Added");
      } }, "Add to list"))),
    h("div", { class: "cat-box" },
      h("div", {}, h("b", {}, "Category: "), f.category || "none",
        f.category_review ? h("span", { class: "badge review-badge" }, "to review") : null,
        f.category ? h("span", { class: "sub" }, ` · ${SOURCE_LABEL[f.category_source]}${f.category_detail ? " (" + f.category_detail + ")" : ""}`) : null),
      f.online_match ? h("div", { class: "sub" }, "Online lookup found: ", onlineMatchText(f.online_match)) : null,
      f.online_status && f.online_status !== "found" ? h("div", { class: "sub" },
        f.online_status === "not_found" ? "Online lookup: not found."
          : "Online lookup failed last time" + (f.online_error ? `: ${f.online_error}` : ".")) : null,
      f.category_review ? h("div", { class: "row" },
        h("button", { type: "button", onclick: () => saveCat("/api/review/accept", {}, "Category accepted.") }, "Accept"),
        h("button", { type: "button", class: "secondary", onclick: () => saveCat("/api/review/reject", {}, "Suggestion rejected.") }, "Reject")) : null,
      h("form", { class: "row", onsubmit: e => { e.preventDefault(); const c = catInput.value.trim(); if (c) saveCat("/api/category/set", { category: c }, "Category saved."); } },
        catField, h("button", {}, "Set"),
        f.category_source === "manual" ? h("button", { type: "button", class: "secondary", onclick: () => saveCat("/api/category/clear", {}, "Back to automatic.") }, "Use automatic") : null),
      f.rejected.length ? h("div", { class: "sub" }, `You rejected: ${f.rejected.join(", ")}. `,
        h("button", { type: "button", class: "link", onclick: () => saveCat("/api/review/allow", {}, "It can be suggested again.") }, "Allow again")) : null,
      h("button", { type: "button", class: "link", onclick: () => lookupOne(f) }, f.online_status ? "Look up online again" : "Look up online")),
    main.length ? h("dl", {}, main.flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, v)])) : null,
    h("h3", { class: "drawer-h" }, plural(nFiles, "file"), f.versions.length ? ` · ${plural(f.versions.length + 1, "version")}` : ""),
    h("ul", { class: "files" },
      fileRow(f, f.format, f.decision, true),
      f.copies.map(c => fileRow(c, f.format, null, false)),
      f.versions.flatMap(v => v.files.map(x => fileRow(x, v.format, v.decision, false)))),
    f.versions.length ? h("button", { class: "link", onclick: () => { $("#drawer").hidden = true; setDupeStatusQuiet(f.decision ? "decided" : "pending"); show("dupes"); } },
      f.decision ? "Change which version is kept" : "Choose which version to keep") : null,
    h("details", { class: "help tech" }, h("summary", {}, "Technical details"),
      h("dl", {}, tech.flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, v)]))),
  );
  $("#drawer").hidden = false;
  markOpen(id);
  if (fresh || document.activeElement === document.body) $("#drawer").focus({ preventScroll: true });
}
$("#drawer-close").addEventListener("click", closeDrawer);
document.addEventListener("keydown", e => {
  if ($("#drawer").hidden || typing(e) || e.ctrlKey || e.metaKey || e.altKey || (e.key !== "ArrowLeft" && e.key !== "ArrowRight")) return;
  if (!drawerOrder.includes(drawerId)) return;
  e.preventDefault();
  stepDrawer(e.key === "ArrowRight" ? 1 : -1);
});
document.addEventListener("keydown", e => {
  if (e.key !== "Escape" || $("dialog[open]") || e.target.closest?.("option")) return;  // an open drop-down closes itself
  const menus = $$("details.more[open]");  // Esc closes an open menu first, then the panel
  if (menus.length) menus.forEach(d => (d.open = false));
  else closeDrawer();
});

// ------------------------------------------------------------------ duplicates
// "To decide" shows one book at a time with its versions side by side; one click
// keeps a version. "Decided" and "Identical copies" list the groups one below another.

const dupes = { status: "pending", groups: [], idx: 0, several: false };
const REASON_LABEL = { exact: "identical files", isbn: "same ISBN", title: "same title & author", fuzzy: "similar title", joined: "joined by you" };
const FIELDS = [
  ["Title", v => v.best.title || v.best.filename], ["Authors", v => v.best.authors], ["Year", v => v.best.year],
  ["Pages", v => v.best.pages], ["Size", v => size(v.best.size)], ["ISBN", v => v.best.isbn],
  ["Language", v => v.best.language], ["Publisher", v => v.best.publisher],
  ["Metadata", v => META_SHORT[v.best.meta_source] || "none"],
];

async function loadDupes() {
  const inLibrary = dupes.status === "library";
  for (const el of [$("#dupe-volume"), $("#view-dupes details.kinds")]) el.hidden = inLibrary;
  $("#repeats-bar").hidden = !inLibrary;
  if (inLibrary) return loadRepeats();
  const kinds = $$("#dupe-kinds input:checked").map(i => i.value);
  if (!kinds.length) { dupes.groups = []; put($("#dupe-list"), h("div", { class: "dupes-done" }, "Select at least one kind of match (Match kinds).")); return; }
  const params = new URLSearchParams({ status: dupes.status, kinds: kinds.join(","), volume: $("#dupe-volume").value });
  const data = await api("/api/dupes?" + params);
  dupes.groups = data.groups;
  dupes.idx = Math.min(dupes.idx, Math.max(0, data.groups.length - 1));
  renderDupes();
}

function setDupeStatus(status) {
  dupes.status = status;
  dupes.idx = 0;
  dupes.several = false;
  if (status === "library") repeats.data = null;  // choices made in the other views count here too
  $$("#dupe-status button").forEach(x => x.classList.toggle("on", x.dataset.status === status));
  loadDupes();
}

function moveDupe(step) {
  const n = dupes.groups.length;
  dupes.idx = Math.max(0, Math.min(n - 1, dupes.idx + step));
  dupes.several = false;
  renderDupes();
}

function renderDupes() {
  if (VIEW !== "dupes" || dupes.status === "library") return;
  const list = $("#dupe-list");
  const gs = dupes.groups, n = gs.length;
  const pendingView = dupes.status === "pending";
  const suggested = pendingView ? gs.filter(g => g.suggested) : [];
  $("#dupe-accept-all").hidden = !suggested.length;
  $("#dupe-accept-all").textContent = `Accept all suggestions (${suggested.length})`;
  const ident = SUMMARY ? SUMMARY.dupe_identical : 0;
  $("#page-sub").textContent = !n ? "" : pendingView ? `${plural(n, "book")} to decide · choose which version goes to your library`
    : dupes.status === "decided" ? `${plural(n, "book")} decided` : `${plural(n, "group")} of byte-identical copies · nothing to choose`;
  const identNote = ident && dupes.status !== "identical" ? h("p", { class: "identical-note" },
    `${plural(ident, "group")} of byte-identical copies ${ident === 1 ? "needs" : "need"} nothing from you: one copy goes to the library. `,
    h("button", { class: "link", onclick: () => setDupeStatus("identical") }, "See them")) : null;
  if (!n) {
    put(list, h("div", { class: "dupes-done" },
      h("b", {}, pendingView ? "Nothing left to decide." : "Nothing here."),
      pendingView ? "Every book found in more than one version has a decision." : ""), identNote);
    return;
  }
  if (pendingView) {
    put(list,
      h("div", { class: "dupe-progress" }, h("span", {}, `Book ${dupes.idx + 1} of ${n}`), meter((dupes.idx + 1) / n)),
      renderCompare(gs[dupes.idx], true), identNote);
  } else {
    put(list, ...gs.map(g => renderCompare(g, false)));
  }
}

function driveOnline(name) {
  const v = SUMMARY && SUMMARY.volumes.find(x => x.name === name);
  return !!(v && v.online);
}

function renderCompare(g, single) {
  const vs = g.versions, one = vs.length === 1, pending = g.status === "pending";
  const allShas = vs.map(v => v.sha256);
  const ref = vs.find(v => v.sha256 === g.suggested) || vs[0];
  const card = h("article", { class: "compare" + (single ? "" : " compact") });

  async function act(path, shas, msg, leaves = true) {  // leaves: the book is no longer in this view
    try {
      const r = await api(path, { shas });
      toast(msg, false, r.undo);
      dupes.several = false;
      await loadSummary();
      if (single && leaves) {
        dupes.groups.splice(dupes.groups.indexOf(g), 1);
        dupes.idx = Math.min(dupes.idx, Math.max(0, dupes.groups.length - 1));
        renderDupes();
      } else loadDupes();
    } catch (e) { toast(e.message, true); }
  }
  // two versions: they are different books. More: ask which one is, so the others stay together
  function different() {
    if (vs.length === 2) return act("/api/not-dupes", allShas, "Marked as different books.");
    const ticks = vs.map(v => [h("input", { type: "checkbox" }), v.sha256]);
    const go = () => {
      const out = ticks.filter(([b]) => b.checked).map(([, sha]) => sha);
      if (!out.length) return toast("Tick the files that are another book.", true);
      if (out.length === vs.length) return toast("Leave at least one file without a tick, or use “All are different books”.", true);
      closeSheet();
      act("/api/separate", out, `${plural(out.length, "file")} separated; the others stay together.`, false);
    };
    openSheet("Which files are another book?",
      [h("p", { class: "sub" }, "Tick them. The files without a tick stay together as one book."),
        h("ul", { class: "picked-list" }, vs.map((v, i) => h("li", {}, h("label", { class: "pick-other" }, ticks[i][0],
          withCover(v.sha256, v.best.title || v.best.filename,
            h("div", { class: "t1" }, fmtBadge(v.best.format), " ", v.best.title || v.best.filename),
            h("div", { class: "sub" }, v.best.authors || "—"),
            h("div", { class: "sub" }, v.files[0].rel_path))))))],
      [h("button", { type: "button", class: "secondary", onclick: () => { closeSheet(); act("/api/not-dupes", allShas, "Marked as different books."); } }, "All are different books"),
        h("button", { type: "button", onclick: go }, "Separate")]);
  }
  const keep = shas => act("/api/keep", shas, shas.length === allShas.length ? "Keeping every version."
    : `Kept ${shas.length === 1 ? "one version" : plural(shas.length, "version")}; ${plural(allShas.length - shas.length, "other")} marked to discard.`);
  g._keep = keep;  // used by the number keys

  const grid = h("div", { class: "cmp" });
  grid.style.gridTemplateColumns = `minmax(96px, 140px) repeat(${vs.length}, minmax(190px, 1fr))`;
  const cls = v => (pending && v.sha256 === g.suggested ? "best " : "") + (v.decision === "discard" ? "gone " : "");
  const boxes = [];
  grid.append(h("div", { class: "vhead lab" }, one ? "" : "Versions"));
  vs.forEach((v, i) => {
    const box = h("input", { type: "checkbox", checked: v.decision === "keep", "aria-label": "Keep this version" });
    boxes.push([box, v.sha256]);
    grid.append(h("div", { class: "vhead " + cls(v) },
      coverOf(v.sha256, v.best.title || v.best.filename, "medium"),
      h("div", { class: "top" },
        h("span", { class: "badge" }, v.best.format),
        pending && v.sha256 === g.suggested ? h("span", { class: "pill keep" }, "Suggested") : null,
        v.decision ? h("span", { class: "pill " + v.decision }, v.decision === "keep" ? "kept" : "discard") : null,
        single && i < 9 ? h("kbd", { title: "Press to keep this version" }, String(i + 1)) : null),
      one ? null : dupes.several ? h("label", { class: "check" }, box, "Keep")
        : h("button", { class: pending && v.sha256 === g.suggested ? "" : "secondary", onclick: () => keep([v.sha256]) },
          v.decision === "keep" && !pending ? "Keep only this one" : "Keep this one")));
  });
  FIELDS.forEach(([label, get]) => {
    if (vs.every(v => !get(v))) return;
    grid.append(h("div", { class: "lab" }, label));
    const want = String(get(ref) ?? "");
    for (const v of vs) {
      const val = get(v);
      const differs = !one && String(val ?? "") !== want;
      grid.append(h("div", { class: cls(v) }, h("span", { class: differs ? "diff" : (val ? null : "sub") }, val || "—")));
    }
  });
  grid.append(h("div", { class: "lab" }, "Where"));
  for (const v of vs) {
    grid.append(h("div", { class: cls(v) }, h("div", { class: "locs" }, v.files.map(f => h("div", { class: "loc" },
      h("span", { class: "loc-drv" }, h("span", { class: "dot" + (driveOnline(f.volume) ? "" : " off"), title: driveOnline(f.volume) ? "connected" : "not connected" }), f.volume),
      h("span", { class: "path", title: f.rel_path }, f.rel_path),
      h("span", { class: "acts" },
        h("button", { class: "link", onclick: () => openFile(f.id, false) }, "Open"),
        h("button", { class: "link", onclick: () => openFile(f.id, true) }, "Show in folder")))))));
  }

  const sameFolder = g.same_folder_formats || [];
  const who = [ref.best.authors, g.reasons.map(r => REASON_LABEL[r] + (r === "fuzzy" && g.fuzzy_score && g.reasons.length === 1 ? ` ${Math.round(g.fuzzy_score)}%` : "")).join(", ")];
  put(card,
    h("header", {},
      h("div", {}, h("h3", {}, g.title), h("div", { class: "who" }, who.filter(Boolean).join(" · "))),
      h("div", { class: "nav-btns" },
        single ? h("button", { class: "ghost", disabled: dupes.idx === 0, onclick: () => moveDupe(-1) }, "‹ Previous") : null,
        one ? null : h("button", { class: "ghost", title: vs.length > 2 ? "Choose which files are another book" : "Never group these files again",
          onclick: different }, vs.length > 2 ? "Not all the same book…" : "These are different books"),
        g.status === "decided" ? h("button", { class: "secondary", onclick: () => act("/api/undecide", allShas, "Decision cleared: the book is back in “To decide”.") }, "Change decision") : null,
        single ? h("button", { class: "secondary", disabled: dupes.idx >= dupes.groups.length - 1, onclick: () => moveDupe(1) }, "Skip ›") : null)),
    sameFolder.length ? h("div", { class: "notice" }, h("b", {}, "Note: "),
      "this book is in several formats in the same folder, which is often intentional; “Keep all” keeps every format. ",
      h("span", { class: "sub" }, sameFolder.join(" · "))) : null,
    h("div", { class: "cmp-scroll" }, grid),
    one ? null : h("footer", {},
      h("span", { class: "why" }, pending ? (g.suggested ? `Why suggested: ${g.suggested_why.join(", ")}.` : "No clear favourite: compare the versions and choose.") : ""),
      dupes.several
        ? h("span", { class: "several" },
          h("button", { onclick: () => {
            const k = boxes.filter(([b]) => b.checked).map(([, sha]) => sha);
            if (!k.length) return toast("Tick at least one version to keep.", true);
            keep(k);
          } }, "Save choice"),
          h("button", { class: "link", onclick: () => { dupes.several = false; renderDupes(); } }, "Cancel"))
        : [vs.length > 2 ? h("button", { class: "link", onclick: () => { dupes.several = true; renderDupes(); } }, "Keep some…") : null,
          h("button", { class: "secondary", title: "Keep every version (none is discarded)", onclick: () => keep(allShas) }, "Keep all")],
      single ? h("span", { class: "sub keys" }, h("kbd", {}, "1"), "–", h("kbd", {}, String(Math.min(vs.length, 9))), " keep · ",
        h("kbd", {}, "A"), " keep all · ", h("kbd", {}, "→"), " skip") : null),
  );
  return card;
}

$$("#dupe-status button").forEach(b => b.addEventListener("click", () => setDupeStatus(b.dataset.status)));
$$("#dupe-kinds input").forEach(i => i.addEventListener("change", () => { dupes.idx = 0; loadDupes(); }));
$("#dupe-volume").addEventListener("change", () => { dupes.idx = 0; loadDupes(); });
$("#dupe-accept-all").addEventListener("click", async () => {
  const gs = dupes.groups.filter(g => g.status === "pending" && g.suggested);
  if (!gs.length) return;
  const fmt = g => (g.versions.find(v => v.sha256 === g.suggested).best.format || "").toUpperCase();
  const ex = gs.slice(0, 3).map(g => `${g.title} (${fmt(g)})`).join(", ") + (gs.length > 3 ? ` and ${gs.length - 3} more` : "");
  if (!await confirmBox(`For each book the suggested version is kept and the others are marked to discard: ${ex}.\n\nBooks without a clear favourite stay in “To decide”. You can change any decision later under “Decided”.`,
    { title: `Accept the suggestion for ${plural(gs.length, "book")}?`, ok: "Accept all" })) return;
  try {
    await api("/api/keep", { shas: gs.map(g => g.suggested) });
    toast(`Decided ${plural(gs.length, "book")}.`);
    await loadSummary();
    dupes.idx = 0;
    loadDupes();
  } catch (e) { toast(e.message, true); }
});
document.addEventListener("keydown", e => {
  if (VIEW !== "dupes" || dupes.status !== "pending" || dupes.several || typing(e) || e.ctrlKey || e.metaKey || e.altKey) return;
  const g = dupes.groups[dupes.idx];
  if (!g || !g._keep) return;
  if (/^[1-9]$/.test(e.key)) {
    const v = g.versions[+e.key - 1];
    if (v) { e.preventDefault(); g._keep([v.sha256]); }
  } else if (e.key === "a" || e.key === "A") { e.preventDefault(); g._keep(g.versions.map(v => v.sha256)); }
  else if (e.key === "ArrowRight" || e.key === "s" || e.key === "S") { e.preventDefault(); moveDupe(1); }
  else if (e.key === "ArrowLeft") { e.preventDefault(); moveDupe(-1); }
});

// ------------------------------------------------------------------ repeated files in the library
// The last view of Duplicates: books that are in the library folder more than once. The
// files to keep are ticked by hand; the others are set aside, and History puts them back.

const repeats = { data: null, kept: false, checking: false };
const GONE_TEXT = "They are moved to a set-aside folder in the library, not deleted. You can undo it in Copy to library, History.";

async function loadRepeats(again = false) {
  $("#dupe-accept-all").hidden = true;
  if (again || !repeats.data) {
    if (repeats.checking) return renderRepeats();
    repeats.checking = true;
    renderRepeats();
    if (!await startJob("/api/repeats/find", {})) repeats.checking = false;  // something else is running
  }
  renderRepeats();
}
// what other tasks change in the library: checked again when the view is next opened
function forgetRepeats() {
  repeats.data = null;
  if (VIEW === "dupes" && dupes.status === "library") loadRepeats();
}
function finishRepeats(st) {
  if (st.kind === "repeats") {
    repeats.checking = false;
    repeats.data = st.result;
    return renderRepeats();
  }
  const r = st.result;
  if (r && r.failed) toast(`${r.errors[0][0]}: ${r.errors[0][1]}` + (r.failed > 1 ? ` (and ${r.failed - 1} more)` : ""), true);
  else if (st.kind === "aside" && r) toast(`${plural(r.removed, "file")} set aside (${size(r.bytes)}). You can undo it in Copy to library, History.`);
  else if (!r) toast(st.error, true);
  else toast(`${plural(r.deleted, "file")} deleted for good (${size(r.bytes)}).`);
  dropPlan();
  con.folders = null;
  forgetRepeats();
}

const setAside = groups => startJob("/api/repeats/set-aside", { groups });
const asChoice = (g, keep) => {
  const pick = on => g.files.filter(f => keep.has(f.path) === on).map(f => ({ path: f.path, sha256: f.sha256 }));
  return { keep: pick(true), remove: pick(false) };
};
const suggestedFiles = g => new Set(g.files.filter(f => f.suggested).map(f => f.path));

function renderRepeats() {
  if (VIEW !== "dupes" || dupes.status !== "library") return;
  const d = repeats.data, list = $("#dupe-list");
  const all = d ? d.groups : [], todo = all.filter(g => !g.kept), kept = all.filter(g => g.kept);
  if (!kept.length) repeats.kept = false;
  const shown = repeats.kept ? kept : todo;
  const same = todo.filter(g => g.versions === 1);
  $("#repeats-where").textContent = d && d.reachable ? `${plural(d.files, "ebook")} in ${d.dest}` : "";
  $("#repeats-again").hidden = !d || !d.dest;
  $("#repeats-kept-wrap").hidden = !kept.length;
  $("#repeats-kept").checked = repeats.kept;
  $("#repeats-kept-n").textContent = `(${kept.length})`;
  $("#repeats-same").hidden = repeats.kept || same.length < 2;
  $("#repeats-same").textContent = `Use the suggestion for all identical files (${same.length})…`;
  $("#page-sub").textContent = d && todo.length ? `${plural(todo.length, "book")} ${todo.length === 1 ? "is" : "are"} in the library folder more than once` : "";
  const box = (head, text, ...extra) => h("div", { class: "dupes-done" }, h("b", {}, head), text, ...extra);
  if (!d) {
    put(list, repeats.checking ? box("Checking the library folder…", "Files Shelfwise does not know yet are read, which can take a while on a slow disk.")
      : box("The library folder was not checked.", "", h("div", { class: "row center" }, h("button", { type: "button", onclick: () => loadRepeats(true) }, "Check now"))));
    return;
  }
  if (!d.reachable) {
    put(list, d.dest ? box("The library folder cannot be reached.", `Connect the drive of ${d.dest}, then check again.`)
      : box("There is no library folder yet.", "Once you have copied books with Copy to library, this shows the ones that are there more than once."));
    return;
  }
  const a = d.aside;
  put(list,
    a.count ? h("div", { class: "aside-note" },
      h("span", {}, h("b", {}, `${plural(a.count, "file")} set aside (${size(a.bytes)})`), ` in ${a.folder}. To put them back, undo their run in History.`),
      h("span", { class: "row" },
        h("button", { type: "button", class: "secondary", onclick: openHistory }, "Open History"),
        h("button", { type: "button", class: "danger", onclick: () => purgeAside(a) }, "Delete for good…"))) : null,
    shown.length ? shown.map(renderRepeat) : box("No repeated files.", "Every book is in the library folder once, or as often as you chose."),
    d.unknown ? h("p", { class: "identical-note" }, `${plural(d.unknown, "file")} in the library ${d.unknown === 1 ? "is" : "are"} not in the catalog, so only identical copies of ${d.unknown === 1 ? "it" : "them"} are found. To compare versions too, scan the library folder in Drives & scan.`) : null);
}

function renderRepeat(g) {
  const keep = new Set();
  const go = h("button", { type: "button", title: GONE_TEXT, onclick: () => setAside([asChoice(g, keep)]) });
  const refresh = () => {
    const out = g.files.filter(f => !keep.has(f.path));
    go.disabled = !keep.size || !out.length;
    go.textContent = go.disabled ? "Set the others aside" : `Set ${out.length === 1 ? "the other file" : `the other ${out.length} files`} aside (${size(out.reduce((n, f) => n + f.size, 0))})`;
  };
  const again = undo => async () => {
    try {
      await api("/api/repeats/keep-all", { key: g.key, shas: [...new Set(g.files.map(f => f.sha256))], again: undo });
      g.kept = !undo;
      toast(undo ? "The book is back in the list to decide." : "Keeping every file.");
      if (undo && g.versions > 1) loadRepeats(true);  // its earlier choice in Duplicates is gone too
      else renderRepeats();
      loadSummary();
    } catch (e) { toast(e.message, true); }
  };
  const open = (f, reveal) => api("/api/open", { library_path: f.path, reveal }).catch(e => toast(e.message, true));
  const rows = g.files.map(f => {
    const cut = f.path.lastIndexOf("/");
    const tick = h("input", { type: "checkbox", "aria-label": `Keep ${f.path}`, onchange: e => {
      if (e.target.checked) keep.add(f.path); else keep.delete(f.path);
      row.classList.toggle("kept", e.target.checked);
      refresh();
    } });
    const row = h("tr", {},
      g.kept ? null : h("td", {}, h("label", { class: "check" }, tick, "Keep")),
      h("td", {}, h("div", { class: "file" }, f.path.slice(cut + 1)), h("div", { class: "sub" }, cut < 0 ? "(library folder)" : f.path.slice(0, cut))),
      h("td", {}, fmtBadge(f.format), f.suggested && !g.kept ? h("span", { class: "pill keep" }, "Suggested") : null),
      g.versions > 1 && g.repeated ? h("td", { class: "sub", title: "Files with the same version number are identical" }, `Version ${f.version}`) : null,
      h("td", { class: "num" }, size(f.size)),
      h("td", { class: "sub" }, new Date(f.mtime * 1000).toLocaleDateString()),
      h("td", { class: "acts" }, h("button", { type: "button", class: "link", onclick: () => open(f, false) }, "Open"),
        h("button", { type: "button", class: "link", onclick: () => open(f, true) }, "Show in folder")));
    return row;
  });
  refresh();
  const kind = g.versions === 1 ? "identical files" : `${g.versions} versions` + (g.repeated ? ", some more than once" : "");
  return h("article", { class: "compare repeat" },
    h("header", {}, coverOf(g.sha256, g.title), h("div", {}, h("h3", {}, g.title), h("div", { class: "who" }, [g.authors, kind].filter(Boolean).join(" · ")))),
    h("div", { class: "cmp-scroll" }, h("table", {}, h("tbody", {}, rows))),
    h("footer", {},
      h("span", { class: "why" }, g.kept ? "You chose to keep every file." : g.why.length ? `Why suggested: ${g.why.join(", ")}.`
        : g.files.some(f => f.suggested) ? "The files are identical: any of them will do." : "No clear favourite: open the files and choose."),
      g.kept ? h("button", { type: "button", class: "secondary", onclick: again(true) }, "Decide again")
        : [h("button", { type: "button", class: "secondary", title: "Leave every file where it is", onclick: again(false) }, "Keep all"), go]));
}

function openHistory() {
  show("consolidate");
  if (!con.history) $("#wiz-history").click();
  setTimeout(() => $("#run-list").scrollIntoView({ behavior: "smooth", block: "center" }), 500);  // once it is loaded
}
async function purgeAside(a) {
  if (await confirmBox(`${plural(a.count, "file")} (${size(a.bytes)}) in ${a.folder} ${a.count === 1 ? "is" : "are"} deleted from the disk. This cannot be undone.\n\nA version you set aside may have no other copy on your drives.`,
    { title: "Delete the files set aside for good?", ok: "Delete for good", danger: true })) startJob("/api/repeats/purge", {});
}
$("#repeats-again").addEventListener("click", () => loadRepeats(true));
$("#repeats-kept").addEventListener("change", e => { repeats.kept = e.target.checked; renderRepeats(); });
$("#repeats-same").addEventListener("click", async () => {
  const gs = repeats.data.groups.filter(g => !g.kept && g.versions === 1);
  const out = gs.flatMap(g => g.files.filter(f => !f.suggested));
  if (await confirmBox(`One file of each book stays, the suggested one. The other ${plural(out.length, "file")} (${size(out.reduce((n, f) => n + f.size, 0))}), identical to it, ${out.length === 1 ? "is" : "are"} set aside.\n\n${GONE_TEXT}\n\nBooks with different versions are left for you to choose.`,
    { title: `Use the suggestion for ${plural(gs.length, "book")}?`, ok: "Set aside" })) setAside(gs.map(g => asChoice(g, suggestedFiles(g))));
});

// ------------------------------------------------------------------ home

function meter(frac, cls = "") {
  const bar = h("i");
  bar.style.width = `${Math.round(Math.max(0, Math.min(1, frac || 0)) * 100)}%`;
  return h("div", { class: "meter " + cls }, bar);
}

function ago(iso) {
  if (!iso) return "never";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 90) return "just now";
  if (s < 5400) return `${Math.round(s / 60)} minutes ago`;
  if (s < 129600) return `${Math.round(s / 3600)} hours ago`;
  return `${Math.round(s / 86400)} days ago`;
}

async function loadHome() {
  const [s, c] = await Promise.all([loadSummary(), loadCategoryList()]);
  if (VIEW !== "home") return;
  const vols = s.volumes, connected = vols.filter(v => v.online).length;
  const books = s.books, inLib = Math.min(s.in_library, books), categorized = c.books - c.uncategorized;
  const kpi = (n, label, extra) => h("div", { class: "home-kpi" }, h("b", {}, n), h("span", {}, label), extra);
  put($("#home-kpis"),
    kpi(books.toLocaleString(), `${books === 1 ? "book" : "books"} in ${plural(s.files, "file")}`),
    kpi(vols.length, `${vols.length === 1 ? "drive" : "drives"} · ${connected} connected now`),
    kpi(c.books ? `${Math.floor(categorized * 100 / c.books)}%` : "—", "categorized", meter(c.books ? categorized / c.books : 0)),
    kpi(inLib.toLocaleString(), `${inLib === 1 ? "book" : "books"} in the library folder`, meter(books ? inLib / books : 0, "keep")));
  const scanned = vols.length > 0;
  const last = vols.map(v => v.last_scan_at).filter(Boolean).sort().pop();
  const ident = s.dupe_identical ? ` ${plural(s.dupe_identical, "group")} of identical copies need nothing from you.` : "";
  const steps = [
    { done: scanned, title: "Scan your drives",
      text: scanned ? `${plural(vols.length, "drive")} in the catalog, ${connected} connected now. Last scan ${ago(last)}.`
        : "Scan a folder or a whole disk to start your catalog. Your files are only read.",
      actions: [[scanned ? "Scan a folder" : "Scan your first folder", () => { show("drives"); $("#scan-folder").focus(); }],
        ...(scanned ? [] : [["Restore a backup", openBackups, true]])] },
    { done: scanned && !s.dupe_pending, title: "Choose between versions",
      text: s.dupe_pending ? `${plural(s.dupe_pending, "book")} ${s.dupe_pending === 1 ? "exists" : "exist"} in more than one version (e.g. EPUB and PDF).${ident}`
        : scanned ? `Nothing to decide.${ident}` : "Books found in more than one version show up here after a scan.",
      actions: s.dupe_pending ? [[`Review ${plural(s.dupe_pending, "book")}`, () => { setDupeStatusQuiet("pending"); show("dupes"); }]]
        : scanned ? [["See decisions", () => { setDupeStatusQuiet("decided"); show("dupes"); }]] : [] },
    { done: scanned && !c.review, title: "Check categories",
      text: !scanned ? "Categories are suggested from the files, folder names and titles."
        : [c.review ? `${plural(c.review, "suggestion")} ${c.review === 1 ? "waits" : "wait"} for a yes or no.` : "No suggestion waits for review.",
          c.uncategorized ? `${plural(c.uncategorized, "book")} ${c.uncategorized === 1 ? "has" : "have"} no category yet.` : "Every book has a category."].join(" "),
      actions: !scanned ? [] : c.review ? [[`Review ${c.review}`, reviewCats], ["Find more", () => show("categories"), true]]
        : [["Open categories", () => show("categories")]] },
    { done: books > 0 && inLib >= books, title: "Copy to your library",
      text: inLib ? `${plural(books - inLib, "book")} not in the library folder yet.`
        : "One copy of each book, renamed and in folders, e.g. on your external disk. Originals are never touched.",
      actions: scanned ? [[inLib ? "Copy the rest" : "Set up the copy", () => show("consolidate")]] : [] },
  ];
  const next = steps.findIndex(x => !x.done);
  renderBackupNote(scanned);
  put($("#home-steps"), ...steps.map((st, i) => h("div", { class: "step" + (st.done ? " done" : "") + (i === next ? " next" : "") },
    h("div", { class: "num" }, st.done ? "✓" : String(i + 1)),
    h("h3", {}, st.title),
    h("p", {}, st.text),
    h("div", { class: "row" }, st.actions.map(([label, fn, ghost], j) =>
      h("button", { class: j === 0 && i === next ? "next-btn" : ghost ? "ghost" : null, onclick: fn }, label))))));
}

// Only when something is needed: no folder chosen yet, its disk is not connected, or it failed.
async function renderBackupNote(scanned) {
  const box = $("#backup-note");
  let b;
  try { b = scanned ? await api("/api/backup/auto") : null; } catch (e) { b = null; }
  const text = !b || !b.due ? "" : b.error ? `The automatic backup failed: ${b.error}`
    : !b.folder ? "What you organize here has no backup yet. Choose a folder once, and Shelfwise makes one every week."
      : !b.ready ? `${b.last ? `The last backup was made ${ago(b.last)}` : "There is no backup yet"}. Connect the disk with ${b.folder} and the next one is made by itself.` : "";
  box.hidden = !text;
  put(box, h("span", {}, text), h("button", { type: "button", class: "secondary", onclick: openBackups }, b && b.folder ? "Backup settings" : "Choose a folder"));
}

const reviewCats = () => { show("categories"); setTimeout(() => $("#review-panel").scrollIntoView({ behavior: "smooth" }), 300); };
function setDupeStatusQuiet(status) {
  dupes.status = status;
  dupes.idx = 0;
  $$("#dupe-status button").forEach(x => x.classList.toggle("on", x.dataset.status === status));
}

// ------------------------------------------------------------------ categories view

async function loadCategories() {
  const d = await loadCategoryList();
  const src = d.by_source;
  put($("#cat-summary"),
    h("div", { class: "kpis small" },
      kpi(d.books - d.uncategorized, "categorized"),
      kpi(d.uncategorized, "no category", () => showCategoryInLibrary("__none__")),
      kpi(d.review, "to review"),
      kpi(src.manual || 0, "set by you")),
    h("div", { class: "sub" }, "Automatic: " + [
      ["embedded", "from file subjects"], ["online", "online"], ["folder", "folder names"], ["keyword", "title keywords"],
    ].map(([k, l]) => `${src[k] || 0} ${l}`).join(" · ")));
  const lk = d.lookup;
  LOOKUP_PENDING = lk.pending;
  const troubled = lk.problems.failed + lk.problems.changed;
  $("#lookup-problems").hidden = !troubled;
  $("#lookup-problems").textContent = `Lookup problems (${troubled})`;
  updateLookupButton();
  $("#lookup-done").textContent = Object.keys(lk.done).length
    ? "Already looked up: " + Object.entries(lk.done).map(([k, v]) => `${v} ${k.replace("_", " ")}`).join(" · ")
    : "";
  renderGoogleKey(lk.google_key);

  const tree = $("#cat-tree");
  put(tree, ...d.categories.map(c => {
    const depth = c.path.split("/").length - 1;
    return h("li", { class: `depth-${Math.min(depth, 4)}` + (c.unlisted ? " unlisted" : "") },
      h("button", { class: "link", onclick: () => showCategoryInLibrary(c.path) }, c.path.split("/").pop()),
      h("span", { class: "sub" }, c.books ? ` ${c.books}` : ""),
      h("span", { class: "tools" },
        h("button", { class: "link", onclick: () => renameCategory(c.path) }, "rename"),
        h("button", { class: "link danger-link", onclick: () => removeCategory(c.path, c.books) }, "remove")));
  }));
  loadReview();
}
function renderGoogleKey(state) {
  $("#google-key-state").textContent = {
    env: "Google Books: on (key from SHELFWISE_GOOGLE_API_KEY)",
    settings: "Google Books: on (key saved)",
  }[state] || "Google Books: off";
  $("#google-key-clear").hidden = state !== "settings";
  $("#google-key-form").hidden = state === "env";
}

const MATCH_LABEL = { isbn: "same ISBN", title_author: "title and author match", title: "title only (no author to compare)" };
function onlineMatchText(m) {
  const who = (m.authors || []).slice(0, 2).join(", ");
  return h("span", { class: m.match ? "" : "mismatch" },
    (m.title ? `“${m.title}”` : "(no title in the answer)") + `${who ? " by " + who : ""} · ` + (m.match ? MATCH_LABEL[m.match] : "a different book, ignored"));
}

// review queue
let REVIEW = [];
const reviewSel = new Set();
async function loadReview() {
  const d = await api("/api/review");
  REVIEW = d.items;
  for (const sha of [...reviewSel]) if (!REVIEW.some(i => i.sha256 === sha)) reviewSel.delete(sha);
  $("#review-count").textContent = d.total ? plural(d.total, "book") + (d.total > REVIEW.length ? `, first ${REVIEW.length} shown` : "") : "nothing to review";
  $("#review-bulk").hidden = !REVIEW.length;
  // one group for each suggested category (the server sorts by it)
  const groups = new Map();
  for (const i of REVIEW) groups.set(i.category, [...(groups.get(i.category) || []), i]);
  put($("#review-list"), ...[...groups].flatMap(([category, items]) => [reviewGroup(category, items), ...items.map(reviewRow)]));
  renderReviewSel();
}
function reviewGroup(category, items) {
  const shas = items.map(i => i.sha256), all = items.length > 1 ? ` all ${items.length}` : "";
  return h("tr", { class: "group" },
    h("td", {}, h("input", { type: "checkbox", dataset: { group: category }, "aria-label": `Select all of ${category}`,
      onchange: e => { shas.forEach(s => e.target.checked ? reviewSel.add(s) : reviewSel.delete(s)); renderReviewSel(); } })),
    h("td", {}, h("b", {}, category), h("span", { class: "sub" }, ` ${plural(items.length, "book")}`)),
    h("td", { colspan: 3, class: "group-actions" },
      h("button", { onclick: () => reviewAction("/api/review/accept", shas, `${plural(shas.length, "book")} accepted in ${category}.`) }, "Accept" + all),
      h("button", { class: "secondary", onclick: () => reviewAction("/api/review/reject", shas, `${category} rejected for ${plural(shas.length, "book")}.`) }, "Reject" + all)));
}
function reviewRow(i) {
  const name = i.title || i.filename;
  return h("tr", {},
    h("td", {}, h("input", { type: "checkbox", dataset: { sha: i.sha256 }, "aria-label": `Select ${name}`,
      onchange: e => { e.target.checked ? reviewSel.add(i.sha256) : reviewSel.delete(i.sha256); renderReviewSel(); } })),
    h("td", {}, withCover(i.sha256, name,
      h("button", { class: "link", dataset: { open: i.id }, onclick: () => openDrawer(i.id) }, name),
      i.authors ? h("div", { class: "sub" }, i.authors) : null)),
    h("td", { class: "sub" }, `${SOURCE_LABEL[i.source] || i.source}${i.detail ? ": " + i.detail : ""}`),
    h("td", { class: "sub" }, i.online ? onlineMatchText(i.online) : "—"),
    h("td", { class: "review-actions" },
      h("button", { class: "secondary", onclick: () => reviewAction("/api/review/accept", [i.sha256], `Accepted: ${i.category}.`) }, "Accept"),
      h("button", { class: "secondary", onclick: () => reviewAction("/api/review/reject", [i.sha256], `Rejected: ${i.category}.`) }, "Reject")));
}
// the ticks and the buttons above the list, after anything is ticked
function renderReviewSel() {
  const n = reviewSel.size;
  $("#review-all").checked = REVIEW.length > 0 && n === REVIEW.length;
  $$("#review-list input[data-sha]").forEach(c => (c.checked = reviewSel.has(c.dataset.sha)));
  $$("#review-list input[data-group]").forEach(c => (c.checked = REVIEW.every(i => i.category !== c.dataset.group || reviewSel.has(i.sha256))));
  for (const [id, what] of [["#review-accept", "Accept selected"], ["#review-reject", "Reject selected"]]) {
    $(id).disabled = !n;
    $(id).textContent = n ? `${what} (${n})` : what;
  }
  $("#review-set").disabled = !n;
}
async function reviewAction(path, shas, msg, extra = {}) {
  if (!shas.length) return toast("Select at least one book.", true);
  try {
    const r = await api(path, { shas, ...extra });
    offerUpdate(r);
    shas.forEach(s => reviewSel.delete(s));
    toast(msg, false, r.undo); CATS = []; loadCategories();
  } catch (e) { toast(e.message, true); }
}
combo($("#review-category"), categoryItems);
$("#review-all").addEventListener("change", e => {
  reviewSel.clear();
  if (e.target.checked) REVIEW.forEach(i => reviewSel.add(i.sha256));
  renderReviewSel();
});
$("#review-accept").addEventListener("click", () => reviewAction("/api/review/accept", [...reviewSel], `${plural(reviewSel.size, "book")} accepted.`));
$("#review-reject").addEventListener("click", () => reviewAction("/api/review/reject", [...reviewSel], `${plural(reviewSel.size, "suggestion")} rejected.`));
$("#review-bulk").addEventListener("submit", e => {
  e.preventDefault();
  const category = $("#review-category").value.trim();
  if (!category) return toast("Type or pick a category.", true);
  reviewAction("/api/category/set", [...reviewSel], `Category set to ${category}.`, { category }).then(() => ($("#review-category").value = ""));
});

function kpi(n, label, onclick) {
  return h(onclick ? "button" : "div", { class: "kpi", onclick }, h("b", {}, n), h("span", {}, label));
}

async function catAction(path, body, msg) {
  try { offerUpdate(await api(path, body)); toast(msg); CATS = []; VIEW === "settings" ? loadRules() : loadCategories(); }
  catch (e) { toast(e.message, true); }
}
async function renameCategory(path) {
  const name = await promptBox("Use / for sub-categories, e.g. Development/Java.", path, { title: `Rename “${path}”`, ok: "Rename" });
  if (name && name.trim() !== path) catAction("/api/categories/rename", { old: path, new: name.trim() }, "Category renamed.");
}
async function removeCategory(path, books) {
  const msg = "Its sub-categories and their keyword rules go too." + (books ? ` ${plural(books, "book")} will become uncategorized.` : "");
  if (await confirmBox(msg, { title: `Remove “${path}”?`, ok: "Remove", danger: true })) catAction("/api/categories/remove", { path }, "Category removed.");
}
$("#cat-add").addEventListener("submit", e => {
  e.preventDefault();
  const path = $("#cat-add-path").value.trim();
  if (path) catAction("/api/categories/add", { path }, "Category added.").then(() => ($("#cat-add-path").value = ""));
});

let RULES = [];
async function loadRules() {
  RULES = (await api("/api/rules")).rules;
  renderRules();
}
function renderRules() {
  const f = $("#rule-filter").value.trim().toLowerCase();
  const rows = RULES.filter(r => !f || r.keyword.includes(f) || r.category.toLowerCase().includes(f));
  put($("#rule-list"), ...rows.slice(0, 400).map(r => h("tr", {},
    h("td", {}, h("code", {}, r.keyword)), h("td", {}, r.category),
    h("td", {}, h("select", { class: "weight w" + r.priority, "aria-label": "Weight", onchange: e => saveRule(r, { priority: +e.target.value }) },
      [[1, "Specific"], [0, "Normal"], [-1, "Generic"]].map(([v, l]) => h("option", { value: v, selected: v === r.priority }, l)))),
    h("td", {}, h("button", { class: "link", title: "Edit the words that cancel this rule",
      onclick: async () => {
        const u = await promptBox("Separate words with commas. Leave empty for none.", (r.unless || "").replace(/; /g, ", "), { title: `Words that cancel “${r.keyword}”`, ok: "Save" });
        if (u !== null) saveRule(r, { unless: u });
      } },
      r.unless ? r.unless.replace(/; /g, ", ") : "add")),
    h("td", { class: "num" }, h("button", { class: "link danger-link", onclick: () => catAction("/api/rules/remove", { id: r.id }, "Rule removed.") }, "remove")))),
    rows.length > 400 ? h("tr", {}, h("td", { colspan: 5, class: "sub" }, `… ${rows.length - 400} more, use the filter`)) : null);
  $("#rule-count").textContent = plural(RULES.length, "rule");
}
function saveRule(r, change) {
  catAction("/api/rules/add", { keyword: r.keyword, category: r.category, priority: r.priority, unless: r.unless || "", ...change },
    "Rule saved. In Categories, use Find categories with “Recalculate” (in Options) to apply it.");
}
$("#rule-filter").addEventListener("input", debounce(renderRules, 150));
$("#rule-add").addEventListener("submit", e => {
  e.preventDefault();
  const keyword = $("#rule-keyword").value.trim(), category = $("#rule-category").value.trim();
  if (!keyword || !category) return toast("Fill in the keyword and the category.", true);
  catAction("/api/rules/add", { keyword, category, priority: +$("#rule-weight").value, unless: $("#rule-unless").value },
    "Rule added. In Categories, use Find categories to apply it.");
  $("#rule-keyword").value = ""; $("#rule-unless").value = "";
});
combo($("#rule-category"), categoryItems);
$("#rule-reset").addEventListener("click", async () => {
  if (await confirmBox("Your own rules will be removed.", { title: "Replace all keyword rules with the defaults?", ok: "Reset rules", danger: true }))
    catAction("/api/rules/reset", {}, "Rules reset.");
});
// "Find categories": the local suggestion first, then (optionally) the online lookup,
// which applies the subjects it finds to the categories too
let CHAIN_LOOKUP = null;
$("#find-btn").addEventListener("click", async () => {
  CHAIN_LOOKUP = null;
  if ($("#find-online").checked) {
    const n = +($("#find-online").dataset.count || 0);
    if (n && await confirmLookup(n)) CHAIN_LOOKUP = lookupChoice();
  }
  startJob("/api/categorize", { recompute: $("#categorize-recompute").checked });
});
try { $("#find-online").checked = localStorage.getItem("shelfwise-find-online") === "1"; } catch (e) { /* storage off */ }
$("#find-online").addEventListener("change", e => {
  try { localStorage.setItem("shelfwise-find-online", e.target.checked ? "1" : "0"); } catch (err) { /* storage off */ }
});
$$(".go-settings").forEach(a => a.addEventListener("click", e => { e.preventDefault(); show("settings"); }));
async function saveGoogleKey(key, msg) {
  try { await api("/api/settings/google-key", { key }); toast(msg); CATS = []; loadSettings(); }
  catch (e) { toast(e.message, true); }
}
$("#google-key-form").addEventListener("submit", ev => {
  ev.preventDefault();
  const key = $("#google-key-input").value.trim();
  if (!key) return;
  $("#google-key-input").value = "";
  saveGoogleKey(key, "Google API key saved.");
});
$("#google-key-clear").addEventListener("click", () => saveGoogleKey("", "Google API key removed."));
let LOOKUP_PENDING = null;
const lookupChoice = () => ({ scope: $("#lookup-scope").value, again: $("#lookup-again").value });
function updateLookupButton() {
  if (!LOOKUP_PENDING) return;
  const { scope, again } = lookupChoice();
  const n = LOOKUP_PENDING[scope][again];
  $("#find-online-count").textContent = n ? `(${plural(n, "book")})` : "(nothing new to ask)";
  $("#find-online").dataset.count = n;
}
$("#lookup-scope").addEventListener("change", updateLookupButton);
$("#lookup-again").addEventListener("change", updateLookupButton);
async function confirmLookup(n) {
  return n <= 100 || await confirmBox(`It takes about ${Math.ceil(n * 0.6 / 60)} minute(s); you can keep using the app.`, { title: `Look up ${n} books online?`, ok: "Look up" });
}
// what the online lookup could not settle, to ask only about those again
async function showProblems() {
  let d;
  try { d = await api("/api/lookup/problems"); } catch (e) { return toast(e.message, true); }
  const again = async items => {
    closeSheet();
    if (!await confirmLookup(items.length)) return;
    if (await startJob("/api/lookup", { file_ids: items.map(i => i.id) })) toast(`Asking again about ${plural(items.length, "book")}; the progress is shown at the top.`);
  };
  const part = (name, what, items) => !items.length ? null : h("section", { class: "problems" },
    h("div", { class: "problems-head" },
      h("div", {}, h("b", {}, `${name} (${items.length})`), h("div", { class: "sub" }, what)),
      h("button", { type: "button", onclick: () => again(items) }, `Ask again (${items.length})`)),
    h("div", { class: "table-wrap" }, h("table", { class: "grid" },
      h("thead", {}, h("tr", {}, h("th", {}, "Book"), h("th", {}, "What happened"))),
      h("tbody", {}, items.map(i => h("tr", {},
        h("td", {}, h("div", { class: "t1" }, i.title), h("div", { class: "sub" }, i.authors || "—")),
        h("td", { class: "sub" }, i.reason)))))));
  openSheet("Lookup problems", h("div", {},
    part("Failed", "A service did not answer, so nobody knows yet whether the book is there.", d.failed),
    part("Not found, worth another try", "They were asked about with another title or author than they have now.", d.changed),
    d.failed.length + d.changed.length ? null : h("p", {}, "No problems left.")),
    [h("button", { type: "button", class: "secondary", onclick: closeSheet }, "Close")]);
}
$("#lookup-problems").addEventListener("click", showProblems);
let LOOKUP_DRAWER = null;  // file id whose drawer reopens when its lookup ends
async function lookupOne(f) {
  LOOKUP_DRAWER = f.id;
  await startJob("/api/lookup", { file_ids: [f.id] });
  toast("Looking up this book online…");
}
$("#bulk-lookup").addEventListener("click", async () => {
  const ids = selIds();
  if (!ids.length || !await confirmLookup(ids.length)) return;
  clearSel();
  startJob("/api/lookup", { file_ids: ids });
  toast(`Looking up ${plural(ids.length, "book")} online; the progress is shown at the top.`);
});

// ------------------------------------------------------------------ drives & scan

async function loadDrives() {
  const s = await loadSummary();
  const list = $("#drive-list");
  if (!s.volumes.length) { put(list, h("div", { class: "empty" }, "No drives yet. Scan a folder above.")); return; }
  put(list, ...s.volumes.map(v => h("div", { class: "drive" },
    h("h3", {}, v.name, h("span", { class: "badge " + (v.online ? "keep" : "muted") }, v.online ? "connected" : "not connected")),
    h("div", { class: "meta" }, `${plural(v.files - v.missing, "file")} · ${size(v.bytes)}` + (v.missing ? ` · ${v.missing} missing` : "")),
    h("div", { class: "meta" }, "Last scan: " + (v.last_scan_at ? new Date(v.last_scan_at).toLocaleString() : "never")),
    v.last_mount ? h("div", { class: "meta" }, (v.online ? "Connected at: " : "Last seen at: ") + v.last_mount) : null,
    h("div", { class: "roots" }, v.roots.map(r => h("div", {},
      h("code", {}, "/" + r.root),
      h("button", { class: "secondary", disabled: !v.online || !r.folder, onclick: () => startScan(r.folder, v.name) }, "Rescan")))),
    h("div", { class: "drive-actions" },
      h("button", { class: "link", onclick: () => renameDrive(v) }, "Rename"),
      h("button", { class: "link danger-link", onclick: () => removeDrive(v) }, "Remove from catalog")),
  )));
}

async function renameDrive(v) {
  const name = await promptBox("No rescan is needed.", v.name, { title: `Rename the drive “${v.name}”`, ok: "Rename" });
  if (name === null || name.trim() === v.name) return;
  try {
    const r = await api("/api/volumes/rename", { name: v.name, new_name: name });
    toast(`Drive renamed to “${r.name}”.`);
    loadDrives();
  } catch (e) { toast(e.message, true); }
}

async function removeDrive(v) {
  if (!await confirmBox("Your ebook files are not touched, and a copy of the catalog is saved first. Categories, duplicate choices and lists are kept, " +
    "and the books come back if you scan the drive again.",
    { title: `Remove “${v.name}” and its ${plural(v.files, "file record")} from the catalog?`, ok: "Remove drive", danger: true })) return;
  try {
    const r = await api("/api/volumes/remove", { name: v.name });
    toast(`Removed “${r.name}” (${plural(r.files, "file record")}).`);
    clearSel();
    loadDrives();
  } catch (e) { toast(e.message, true); }
}


// ------------------------------------------------------------------ consolidate (rename + copy to the library)

const ACTION_LABEL = { copy: "Copy", rename: "Update", adopt: "Check", unavailable: "Not reachable", present: "In library" };
const con = { loaded: false, plan: null, filter: "todo", report: null, lastInput: null, step: 1, history: false,
  dropped: new Set(), picked: null, folders: null, open: new Map(), run: null };

// the copy is set up in four steps: where, which books, names and folders, preview and copy
function wizGo(n) {
  if (n > 1 && !$("#plan-dest").value.trim()) {
    n = 1;
    $("#plan-dest").focus();
    toast("Choose the library folder first.", true);
  }
  if (n > 2 && noSelection()) {  // never fall back to copying everything
    n = 2;
    toast("No books selected. Tick books in All books, or choose other books here.", true);
  }
  con.step = n;
  for (const p of $$(".wiz-step")) p.hidden = +p.dataset.step !== n;
  for (const b of $$("#wiz-steps button")) {
    b.classList.toggle("on", +b.dataset.step === n);
    b.classList.toggle("done", +b.dataset.step < n);
  }
  if (n === 2) loadPicked();
  if (n === 3) { renderPresetCards(); con.folders = null; previewTemplates(); }
  if (n === 4) { con.filter = "todo"; makePlan(); }
}
$$("#wiz-steps button").forEach(b => b.addEventListener("click", () => wizGo(+b.dataset.step)));
$$(".wiz-next").forEach(b => b.addEventListener("click", () => wizGo(con.step + 1)));
$$(".wiz-back").forEach(b => b.addEventListener("click", () => wizGo(con.step - 1)));
$("#plan-dest").addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); wizGo(2); } });
$("#plan-dest").addEventListener("change", () => { dropPlan(); loadReport(); });
$("#wiz-history").addEventListener("click", () => {
  con.history = !con.history;
  $("#wiz-history").classList.toggle("on", con.history);
  $("#report-panel").hidden = !con.history;
  if (con.history) $("#report-panel").scrollIntoView({ behavior: "smooth", block: "start" });
});

async function fillScope() {
  const sel = $("#plan-scope");
  const cur = con.scopeWanted || sel.value;
  con.scopeWanted = null;
  const [ls, cs] = await Promise.all([api("/api/lists"), loadCategoryList()]);
  const group = (label, opts) => opts.length ? h("optgroup", { label }, ...opts) : null;
  put(sel,
    h("option", { value: "all" }, "All books"),
    h("option", { value: "selection" }, selectionLabel()),
    group("Lists", ls.lists.map(l => h("option", { value: "list:" + l.id }, `${l.name} (${plural(l.books, "book")})`))),
    group("Categories", [h("option", { value: "category:__none__" }, `Uncategorized (${cs.uncategorized})`),
      ...CATS.filter(c => c.books).map(c => h("option", { value: "category:" + c.path }, `${c.path} (${c.books})`))]),
    group("Drives", (SUMMARY ? SUMMARY.volumes : []).map(v => h("option", { value: "drive:" + v.name }, v.name))));
  sel.value = [...sel.options].some(o => o.value === cur) ? cur : "all";
}

function planScope() {
  const v = $("#plan-scope").value;
  if (v === "all") return { kind: "all" };
  if (v === "selection") return { kind: "selection", file_ids: copyIds() };
  const i = v.indexOf(":");
  return { kind: v.slice(0, i), value: v.slice(i + 1) };
}

const dropPlan = () => { $("#plan-out").hidden = $("#plan-done").hidden = true; con.plan = null; };
for (const id of ["#plan-scope", "#plan-skip"]) $(id).addEventListener("change", () => { dropPlan(); loadPicked(); });

// The books ticked in All books, minus the versions taken out here (con.dropped). The
// selection keeps whole books ticked: an edit made there must reach every version.
const copyIds = () => $("#lib-missing").checked ? [] : selIds().filter(id => !con.dropped.has(id));
const noSelection = () => $("#plan-scope").value === "selection" && !copyIds().length;
const selectionLabel = () => `Selected in All books (${copyIds().length ? plural(lib.sel.size, selWord()) : "none"})`;
function dropFromCopy(ids) {
  for (const id of ids) con.dropped.add(id);
  for (const [key, all] of [...lib.sel]) {
    if (!all.every(id => con.dropped.has(id))) continue;
    lib.sel.delete(key);  // no version left: the book is not selected any more
    for (const id of all) con.dropped.delete(id);
  }
  const o = $('#plan-scope option[value="selection"]');
  if (o) o.textContent = selectionLabel();
}

const BOOK_STATE = {
  there: ["keep", "in library", "In this library already: it is not copied again. If you changed its details, its file there is moved or renamed"],
  discarded: ["discard", "left out", "You marked this version to discard in Duplicates"],
  undecided: ["", "left out", "In a duplicate group you have not decided"],
};
let pickedCall = 0;
async function loadPicked() {
  const box = $("#picked"), call = ++pickedCall;
  if (con.step !== 2) return;
  const scope = planScope(), mine = scope.kind === "selection";
  $("#step2-next").disabled = noSelection();
  if (noSelection()) {
    return put(box, h("div", { class: "picked-none" }, h("b", {}, "No books selected"),
      h("p", {}, "Tick books in All books, then press “Copy to library…” in the bar at the bottom."),
      h("button", { type: "button", class: "secondary", onclick: () => show("library") }, "Go to All books")));
  }
  let d;
  try {
    d = await api("/api/organize/books", { dest: $("#plan-dest").value.trim(), scope, skip_undecided: $("#plan-skip").checked });
  } catch (e) { if (call === pickedCall) put(box, h("div", { class: "tpl-error" }, e.message)); return; }
  if (call !== pickedCall) return;
  con.picked = d;
  const s = d.states, books = mine ? lib.sel.size : d.total;
  const facts = [
    mine && lib.mode === "books" && d.total > books ? `${plural(d.total, "version")} (each one is a file of its own)` : null,
    s.there ? `${s.there} already in the library (not copied again)` : null,
    s.discarded ? `${s.discarded} marked to discard` : null,
    s.undecided ? `${s.undecided} not decided` : null,
    s.copy ? `${s.copy} to copy, ${size(d.bytes)}` : "nothing new to copy"].filter(Boolean);
  put(box,
    h("div", { class: "picked-head" },
      h("div", {}, h("h3", {}, mine ? `${plural(books, selWord())} selected` : plural(d.total, "book")), h("p", { class: "sub" }, facts.join(" · "))),
      mine ? h("div", { class: "row" },
        con.dropped.size ? h("button", { type: "button", class: "link", onclick: () => { con.dropped.clear(); dropPlan(); dropFromCopy([]); loadPicked(); } }, "Put removed versions back") : null,
        h("button", { type: "button", class: "secondary", onclick: () => show("library") }, "Change in All books")) : null),
    h("div", { class: "table-wrap picked-wrap" }, h("table", { class: "grid" },
      h("thead", {}, h("tr", {}, h("th", {}, "Title"), h("th", {}, "Format"), h("th", { class: "num" }, "Size"), h("th", {}, "Category"), h("th", {}, "Where"), h("th", {}, ""), mine ? h("th", { class: "x" }) : null)),
      h("tbody", {}, ...d.books.map(b => {
        const st = BOOK_STATE[b.state];
        return h("tr", { class: b.state === "copy" ? "" : "off" },
          h("td", { class: "ttl", title: [b.title, b.authors, b.current].filter(Boolean).join("\n") }, withCover(b.sha256, b.title, h("div", { class: "t1" }, b.title), h("div", { class: "t2" }, b.authors || "—"))),
          h("td", {}, fmtBadge(b.format)),
          h("td", { class: "num" }, size(b.size)),
          h("td", { class: "sub", title: b.category }, b.category || "No category"),
          h("td", { class: "sub", title: b.volumes.join(", ") }, b.volumes.join(" · ")),
          h("td", {}, st ? h("span", { class: "pill " + st[0], title: st[2] }, st[1]) : ""),
          mine ? h("td", { class: "x" }, h("button", { type: "button", class: "icon-btn", title: "Remove from this copy", "aria-label": `Remove ${b.title} from this copy`,
            onclick: () => { dropPlan(); dropFromCopy(b.file_ids); loadPicked(); } }, "×")) : null);
      })))),
    d.total > d.books.length ? h("p", { class: "sub" }, `Showing the first ${d.books.length} of ${d.total}.`) : null);
}

$("#bulk-consolidate").addEventListener("click", () => {
  con.dropped.clear();
  con.scopeWanted = "selection";
  con.review = true;  // show what was selected before going on
  dropPlan();
  show("consolidate");
});

async function loadConsolidate() {
  const scopeReady = fillScope();
  if (!con.loaded) {
    const d = await api("/api/organize");
    $("#tpl-folder").value = d.folder_template;
    $("#tpl-name").value = d.name_template;
    setStyle(d.style);
    con.defaults = d.defaults;
    con.plainStyle = d.plain_style;
    con.allAuthors = d.all_authors;
    renderPresets(d.presets);
    if (d.dest && !$("#plan-dest").value) $("#plan-dest").value = d.dest;
    con.dest = d.dest;
    put($("#tpl-fields"), ...Object.entries(d.fields).map(([k, help]) =>
      h("button", { type: "button", title: help, onclick: () => insertField(k) }, `{${k}}`)));
    con.loaded = true;
  } else if (con.dest && $("#plan-dest").value === con.dest) {
    // the library's drive may have come back under another letter meanwhile
    const { dest } = await api("/api/organize");
    if (dest !== con.dest) {
      $("#plan-dest").value = con.dest = dest;
      dropPlan();
    }
  }
  if ($("#plan-dest").value.trim()) loadReport();
  await scopeReady;
  if (con.review) {
    con.review = false;
    if ($("#plan-dest").value.trim()) return wizGo(2);
    toast("Choose the library folder, then press Next.");
    return wizGo(1);
  }
  const step = con.step === 4 && !con.plan ? 3 : con.step;
  wizGo(step > 2 && noSelection() ? 2 : step);
}

function insertField(name) {
  const input = con.lastInput || $("#tpl-name");
  const token = `{${name}}`;
  const start = input.selectionStart ?? input.value.length, end = input.selectionEnd ?? input.value.length;
  input.value = input.value.slice(0, start) + token + input.value.slice(end);
  input.focus();
  input.setSelectionRange(start + token.length, start + token.length);
  previewTemplates();
}
for (const id of ["#tpl-folder", "#tpl-name"]) {
  $(id).addEventListener("focus", e => (con.lastInput = e.target));
  $(id).addEventListener("input", debounce(previewTemplates, 250));
}

// naming style: letters, spaces, separator between parts, accents

function choose(select, other, value) {
  const known = [...select.options].some(o => o.value === value && value !== "other");
  select.value = known ? value : "other";
  other.hidden = known;
  if (!known) other.value = value;
}

function setStyle(st) {
  $("#st-case").value = st.case;
  choose($("#st-spaces"), $("#st-spaces-other"), st.spaces);
  choose($("#st-sep"), $("#st-sep-other"), st.separator === null ? "keep" : st.separator);
  $("#st-accents").checked = st.strip_accents;
  $("#st-folders").checked = st.folders;
}

function getStyle() {
  const pick = (select, other) => select.value === "other" ? other.value : select.value;
  const sep = pick($("#st-sep"), $("#st-sep-other"));
  return {
    case: $("#st-case").value,
    spaces: pick($("#st-spaces"), $("#st-spaces-other")),
    separator: sep === "keep" ? null : sep,
    strip_accents: $("#st-accents").checked,
    folders: $("#st-folders").checked,
  };
}

for (const [sel, other] of [["#st-spaces", "#st-spaces-other"], ["#st-sep", "#st-sep-other"]]) {
  $(sel).addEventListener("change", () => {
    $(other).hidden = $(sel).value !== "other";
    if (!$(other).hidden) $(other).focus();
  });
}
for (const id of ["#st-case", "#st-spaces", "#st-sep", "#st-accents", "#st-folders"]) $(id).addEventListener("change", previewTemplates);
for (const id of ["#st-spaces-other", "#st-sep-other"]) $(id).addEventListener("input", debounce(previewTemplates, 250));

// presets: templates + style, built-in or saved by you
function presetKey(p) { return (p.builtin ? "b:" : "u:") + p.name; }

function renderPresets(list) {
  con.presets = list;
  const opt = p => h("option", { value: presetKey(p) }, p.name);
  const mine = list.filter(p => !p.builtin);
  put($("#tpl-preset"),
    h("option", { value: "" }, "Choose…"),
    h("optgroup", { label: "Built-in" }, ...list.filter(p => p.builtin).map(opt)),
    ...(mine.length ? [h("optgroup", { label: "Yours" }, ...mine.map(opt))] : []));
  $("#preset-delete").hidden = true;
  if (con.loaded && con.step === 3) renderPresetCards();
}

function currentPreset() { return (con.presets || []).find(p => presetKey(p) === $("#tpl-preset").value); }

$("#tpl-preset").addEventListener("change", () => {
  const p = currentPreset();
  $("#preset-delete").hidden = !p || p.builtin;
  if (!p) return;
  applyPreset(p);
});
// "First author" or "All authors" in file names: the author fields of the template are
// swapped, e.g. {author} and {all_authors}. A built-in preset takes the choice in use; one
// you saved says which it wants. Folders always go by the first author, so that the books
// of one author stay together.
function authorMode(t) {
  const has = names => names.some(k => t.includes(`{${k}}`));
  return has(Object.values(con.allAuthors)) ? "all" : has(Object.keys(con.allAuthors)) ? "first" : null;
}
function withAuthors(t, mode) {
  for (const [first, all] of Object.entries(con.allAuthors))
    t = mode === "all" ? t.replaceAll(`{${first}}`, `{${all}}`) : t.replaceAll(`{${all}}`, `{${first}}`);
  return t;
}
const presetName = p => p.builtin && con.authors ? withAuthors(p.name_template, con.authors) : p.name_template;
function markAuthors() {
  const mode = authorMode($("#tpl-name").value), before = con.authors;
  con.authors = mode || con.authors || "first";
  for (const b of $$("#name-authors button")) {
    b.disabled = !mode;
    b.classList.toggle("on", !!mode && b.dataset.authors === mode);
  }
  $("#name-authors-note").textContent = mode ? "“All authors” writes up to three, then “et al.”. Folders use the first author."
    : "The file name has no author part.";
  if (before && before !== con.authors && con.step === 3) renderPresetCards();  // their examples change too
}
$$("#name-authors button").forEach(b => b.addEventListener("click", () => {
  $("#tpl-name").value = withAuthors($("#tpl-name").value, b.dataset.authors);
  previewTemplates();
}));

function applyPreset(p) {
  $("#tpl-folder").value = p.folder;
  $("#tpl-name").value = presetName(p);
  setStyle(p.style);
  previewTemplates();
}

// preset cards, each with the name it gives the first book
async function renderPresetCards() {
  const list = con.presets || [];
  const box = $("#preset-cards");
  const cards = list.map(p => {
    const ex = h("span", { class: "ex" }, "…");
    const card = h("button", { type: "button", class: "preset-card", onclick: () => {
      $("#tpl-preset").value = presetKey(p);
      $("#preset-delete").hidden = p.builtin;
      applyPreset(p);
    } }, h("b", {}, p.name), ex);
    card.preset = p;
    return [card, ex, p];
  });
  put(box, ...cards.map(c => c[0]));
  markPreset();
  const scope = planScope();
  if (scope.file_ids) scope.file_ids = scope.file_ids.slice(0, 50);  // one example is enough
  await Promise.all(cards.map(async ([, ex, p]) => {
    const q = new URLSearchParams({ folder: p.folder, name: presetName(p), limit: 1, style: JSON.stringify(p.style) });
    if (scope.kind !== "all") q.set("scope", JSON.stringify(scope));
    try {
      const d = await api("/api/organize/preview?" + q);
      ex.textContent = d.examples.length ? d.examples[0].new : "";
    } catch (e) { ex.textContent = ""; }
  }));
}
function markPreset() {
  const style = JSON.stringify(getStyle());
  for (const c of $$("#preset-cards .preset-card")) {
    const p = c.preset;
    c.classList.toggle("on", p.folder === $("#tpl-folder").value && presetName(p) === $("#tpl-name").value && JSON.stringify(p.style) === style);
  }
  for (const b of $$("#folder-pick button")) b.classList.toggle("on", b.dataset.folder === $("#tpl-folder").value.trim());
}
$$("#folder-pick button").forEach(b => b.addEventListener("click", () => {
  $("#tpl-folder").value = b.dataset.folder;
  previewTemplates();
}));

// the file name template as pieces with friendly names
const FIELD_LABEL = {
  author: "Author", author_sort: "Surname, First", surname: "Surname", authors: "All surnames",
  all_authors: "All authors", all_authors_sort: "All authors, surname first", title: "Title",
  short_title: "Short title", year: "Year", publisher: "Publisher", isbn: "ISBN", language: "Language",
  format: "Format", category: "Category", category_top: "Top category", category_last: "Last category",
};
const fieldText = t => t.replace(/\{([a-z_]+)\}/g, (m, k) => FIELD_LABEL[k] || k);
function tplTokens(t) { return t.match(/\[[^\]]*\]|\{[a-z_]+\}|[^\[{]+|[\[{]/g) || []; }
function renderPieces() {
  const toks = tplTokens($("#tpl-name").value);
  const isPart = x => x.startsWith("{") || x.startsWith("[");
  const remove = i => {
    const t = toks.slice();
    if (toks.filter(isPart).length < 2) return toast("A name needs at least one part.", true);
    const sep = i > 0 && !isPart(t[i - 1]) ? i - 1 : (i + 1 < t.length && !isPart(t[i + 1]) ? i + 1 : -1);
    t.splice(i, 1);
    if (sep >= 0) t.splice(sep > i ? sep - 1 : sep, 1);
    $("#tpl-name").value = t.join("").trim();
    previewTemplates();
  };
  const add = h("details", { class: "more add-part" },
    h("summary", { class: "piece add" }, "+ add part"),
    h("div", { class: "menu" }, ...Object.keys(FIELD_LABEL).filter(k => !k.startsWith("category") && !$("#tpl-name").value.includes(`{${k}}`)).map(k => h("button", { type: "button", onclick: e => {
      const cur = $("#tpl-name").value.trim();
      const part = k === "year" ? "[ ({year})]" : `{${k}}`;
      $("#tpl-name").value = cur + (cur && k !== "year" ? " - " : "") + part;
      e.target.closest("details").open = false;
      previewTemplates();
    } }, FIELD_LABEL[k]))));
  put($("#name-pieces"), ...toks.map((x, i) => isPart(x)
    ? h("button", { type: "button", class: "piece" + (x.startsWith("[") ? " optional" : ""), title: x.startsWith("[") ? "Left out when empty. Click to remove." : "Click to remove",
      onclick: () => remove(i) }, fieldText(x.startsWith("[") ? x.slice(1, -1) : x).trim())
    : h("span", { class: "sep" }, x)), h("span", { class: "piece ext" }, ".epub"), add);
}

// The library as a folder tree: the folders it has now, with the ones that get books
// highlighted (and marked "New" when the copy creates them) and each book beside its
// current name. con.folders: what is on the disk; con.names: where the books go.
const TREE_ROWS = 1500;
function buildTree() {
  const node = (name, path) => ({ name, path, dirs: new Map(), books: 0, to: 0, files: [], onDisk: false, below: 0 });
  const root = node($("#plan-dest").value.trim().split(/[\\/]/).filter(Boolean).pop() || "Library", "");
  const at = path => {
    let n = root;
    for (const part of path ? path.split("/") : []) {
      const key = part.toLowerCase();  // folder names differing only in case are one folder on Windows
      if (!n.dirs.has(key)) n.dirs.set(key, node(part, n.path ? n.path + "/" + part : part));
      n = n.dirs.get(key);
    }
    return n;
  };
  for (const f of con.folders.folders) { const n = at(f.path); n.onDisk = true; n.books = f.books; }
  for (const f of con.names.folders) at(f.path).to += f.books;
  for (const f of con.names.files) at(f.new.split("/").slice(0, -1).join("/")).files.push(f);
  const sum = n => (n.below = n.to + [...n.dirs.values()].reduce((t, d) => t + sum(d), 0));
  sum(root);
  return root;
}

function renderTree(keepScroll = true) {
  const box = $("#tpl-tree");
  if (!con.folders || !con.names) return;
  const root = buildTree(), all = $("#tree-all").checked, rows = [], disk = con.folders;
  const known = disk.reachable && !disk.truncated;  // otherwise a folder not seen may still exist
  const many = con.names.folders.length > 40;
  const at = box.scrollTop;
  const icon = file => h("span", { class: "ico " + (file ? "file" : "dir"), "aria-hidden": "true" });
  // the page's security policy blocks style attributes, so the indent is set from here
  const row = (depth, cls, onclick, ...cells) => {
    const el = h("div", { class: "tree-row " + cls, onclick }, ...cells);
    el.style.setProperty("--d", depth);
    rows.push(el);
  };
  const draw = (n, depth) => {
    if (!all && !n.below) return;
    const inner = n.dirs.size + n.files.length > 0;
    const open = con.open.has(n.path) ? con.open.get(n.path) : depth === 0 || (n.below > 0 && !(many && depth > 0));
    const flip = () => { con.open.set(n.path, !open); renderTree(); };
    row(depth, "dir" + (n.to ? " dest" : n.below ? "" : " idle"), inner ? flip : null,
      h("span", { class: "nm" },
        inner ? h("button", { type: "button", class: "twist" + (open ? " open" : ""), "aria-expanded": String(open), "aria-label": `${open ? "Close" : "Open"} ${n.name}`,
          onclick: e => { e.stopPropagation(); flip(); } }) : h("span", { class: "twist" }),
        icon(false), h("span", { class: "txt", title: n.path || $("#plan-dest").value }, n.name),
        known && !n.onDisk ? h("span", { class: "pill new", title: "This folder does not exist yet: the copy creates it" }, "New") : null,
        n.to ? h("span", { class: "pill go" }, `${plural(n.to, "book")} ${n.to === 1 ? "goes" : "go"} here`) : null),
      h("span", { class: "now" }, n.books ? `${plural(n.books, "book")} now` : ""));
    if (!open) return;
    for (const f of n.files) {
      const cut = f.current.lastIndexOf("/"), name = f.new.split("/").pop();
      row(depth + 1, "file", null,
        h("span", { class: "nm" }, h("span", { class: "twist" }), icon(true), h("span", { class: "txt", title: name }, name),
          f.rename ? h("span", { class: "pill", title: "Already in the library: its file is moved or renamed, no new copy" }, name === f.current.slice(cut + 1) ? "moved" : "renamed") : null),
        h("span", { class: "now", title: f.current }, h("b", {}, f.current.slice(cut + 1)), " ", f.current.slice(0, Math.max(cut, 0))));
    }
    if (n.to > n.files.length) row(depth + 1, "file more", null,
      h("span", { class: "nm" }, h("span", { class: "twist" }), n.files.length ? `… and ${n.to - n.files.length} more` : plural(n.to, "book")));
    for (const d of [...n.dirs.values()].sort((a, b) => a.name.localeCompare(b.name))) draw(d, depth + 1);
  };
  draw(root, 0);
  put(box, ...rows.slice(0, TREE_ROWS), rows.length > TREE_ROWS ? h("p", { class: "sub" }, "The list is long: close some folders to see the rest.") : null);
  const first = $(".tree-row.dest", box);
  box.scrollTop = keepScroll ? at : first ? Math.max(0, first.offsetTop - box.offsetTop - 60) : 0;
  $("#tree-note").textContent = !disk.reachable ? "The library's drive is not connected, so its folders cannot be shown."
    : disk.truncated ? "This library has too many folders to read them all here: some are not shown." : "";
}
$("#tree-all").addEventListener("change", () => renderTree(false));

$("#preset-save").addEventListener("click", async () => {
  const p = currentPreset();
  const name = await promptBox("The folder and file name templates and the style are saved together.", p && !p.builtin ? p.name : "", { title: "Save as preset", placeholder: "Preset name", ok: "Save" });
  if (!name || !name.trim()) return;
  try {
    const d = await api("/api/organize/presets", { name, folder: $("#tpl-folder").value, name_template: $("#tpl-name").value, style: getStyle() });
    renderPresets(d.presets);
    const saved = d.presets.find(x => !x.builtin && x.name.toLowerCase() === name.trim().replace(/\s+/g, " ").toLowerCase());
    if (saved) { $("#tpl-preset").value = presetKey(saved); $("#preset-delete").hidden = false; }
    toast(`Preset “${name.trim()}” saved.`);
  } catch (err) { toast(err.message, true); }
});

$("#preset-delete").addEventListener("click", async () => {
  const p = currentPreset();
  if (!p || p.builtin || !await confirmBox("Books already in the library keep their names.", { title: `Delete the preset “${p.name}”?`, ok: "Delete", danger: true })) return;
  try {
    renderPresets((await api("/api/organize/presets/delete", { name: p.name })).presets);
    toast("Preset deleted.");
  } catch (err) { toast(err.message, true); }
});

let namesCall = 0;
async function previewTemplates() {
  renderPieces();
  markAuthors();
  markPreset();
  if (con.step !== 3 || noSelection()) return;
  const call = ++namesCall, dest = $("#plan-dest").value.trim(), first = !con.folders;
  try {
    const [names, folders] = await Promise.all([
      api("/api/organize/names", { dest, scope: planScope(), skip_undecided: $("#plan-skip").checked,
        folder: $("#tpl-folder").value, name: $("#tpl-name").value, style: getStyle() }),
      con.folders || api("/api/organize/folders?" + new URLSearchParams({ dest }))]);
    if (call !== namesCall) return;  // a newer choice is on its way
    con.names = names;
    con.folders = folders;
    if (first) con.open.clear();
    $("#tpl-error").hidden = true;
    const n = names.folders.length;
    $("#tpl-examples-head").textContent = [
      names.copying ? `${plural(names.copying, "book")} to copy` : null,
      names.renaming ? `${names.renaming} already in the library to move or rename` : null,
      names.copying || names.renaming ? `into ${plural(n, "folder")}` : "Nothing to copy or update",
      names.staying ? `${names.staying} already in the library` : null].filter(Boolean).join(" · ");
    renderTree(!first);
  } catch (e) {
    if (call !== namesCall) return;
    $("#tpl-error").textContent = e.message;
    $("#tpl-error").hidden = false;
  }
}

async function saveTemplates(quiet = false) {
  const d = await api("/api/organize/templates", { folder: $("#tpl-folder").value, name: $("#tpl-name").value, style: getStyle() });
  $("#tpl-folder").value = d.folder_template;
  $("#tpl-name").value = d.name_template;
  setStyle(d.style);
  if (!quiet) toast("Templates saved.");
}
$("#tpl-form").addEventListener("submit", async e => {
  e.preventDefault();
  try { await saveTemplates(); } catch (err) { toast(err.message, true); }
});
$("#tpl-reset").addEventListener("click", () => {
  $("#tpl-folder").value = con.defaults.folder_template;
  $("#tpl-name").value = con.defaults.name_template;
  setStyle(con.plainStyle);
  $("#tpl-preset").value = "";
  $("#preset-delete").hidden = true;
  previewTemplates();
});

$("#plan-browse").addEventListener("click", () => openBrowser($("#plan-dest")));

$("#plan-btn").addEventListener("click", () => makePlan());

async function makePlan() {
  if (noSelection()) return dropPlan();
  const btn = $("#plan-btn");
  $("#plan-done").hidden = true;
  btn.disabled = true;
  btn.textContent = "Preparing…";
  try {
    await saveTemplates(true);
    con.planScope = planScope();
    con.plan = await api("/api/organize/plan", { dest: $("#plan-dest").value.trim(), skip_undecided: $("#plan-skip").checked, scope: con.planScope });
    $("#plan-dest").value = con.dest = con.plan.summary.dest;
    $("#plan-where").textContent = `into ${con.plan.summary.dest}`;
    renderPlan();
    loadReport();
  } catch (err) { toast(err.message, true); }
  finally { btn.disabled = false; btn.textContent = "Refresh"; }
}

// what happens to a book that is in the library already: "moved", "renamed" or both
function moveWord(i) {
  const split = p => [p.slice(0, Math.max(p.lastIndexOf("/"), 0)), p.slice(p.lastIndexOf("/") + 1)];
  const [fromDir, fromName] = split(i.current), [toDir, toName] = split(i.target);
  return fromDir === toDir ? "renamed" : fromName === toName ? "moved" : "moved and renamed";
}

function renderPlan() {
  const { summary: s, items } = con.plan;
  $("#plan-out").hidden = false;
  const todo = s.copy + s.rename + s.adopt;
  const kpi = (n, label, cls) => h("div", { class: "kpi" + (cls ? " " + cls : "") }, h("b", {}, n), h("span", {}, label));
  put($("#plan-kpis"),
    kpi(s.books, s.scope ? `books in ${s.scope}` : "books in total"),
    kpi(s.copy + s.adopt, "to copy"),
    s.rename ? kpi(s.rename, "already in the library, to update") : null,
    s.unavailable ? kpi(s.unavailable, "not reachable now", "bad") : null,
    kpi(size(s.bytes_to_copy), "size to copy"),
    kpi(s.free_bytes == null ? "?" : size(s.free_bytes), "free on the disk", s.enough_space ? "" : "bad"));
  const notes = [];
  if (s.rename) notes.push(["", `${plural(s.rename, "book")} ${s.rename === 1 ? "is" : "are"} already in the library under another name or folder: ${s.rename === 1 ? "its file is" : "their files are"} moved or renamed there. No new copy is made.`]);
  if (s.present) notes.push(["", `${plural(s.present, "book")} ${s.present === 1 ? "is" : "are"} in the library already and ${s.present === 1 ? "stays" : "stay"} as ${s.present === 1 ? "it is" : "they are"}.`]);
  if (!s.library) notes.push(["", "This folder is not a library yet: it is created on the first run."]);
  if (!s.enough_space) notes.push(["bad", "Not enough free space for this run."]);
  if (s.skipped_discarded) notes.push(["", `${plural(s.skipped_discarded, "version")} you marked to discard ${s.skipped_discarded === 1 ? "is" : "are"} left out.`]);
  if (s.skipped_undecided) notes.push(["warn", `${plural(s.skipped_undecided, "version")} in undecided duplicate groups ${s.skipped_undecided === 1 ? "is" : "are"} left out.`,
    ["Decide them", () => { setDupeStatusQuiet("pending"); show("dupes"); }],
    ["Copy them too", () => { $("#plan-skip").checked = false; makePlan(); }]]);
  else if (s.undecided) notes.push(["warn", `${plural(s.undecided, "book")} ${s.undecided === 1 ? "is" : "are"} in duplicate groups you have not decided: every version is copied.`,
    ["Decide them", () => { setDupeStatusQuiet("pending"); show("dupes"); }],
    ["Leave them out", () => { $("#plan-skip").checked = true; makePlan(); }]]);
  if (s.review) notes.push(["warn", `${plural(s.review, "book")} use${s.review === 1 ? "s" : ""} a category still waiting for review.`, ["Review them", reviewCats]]);
  if (s.unavailable) notes.push(["warn", `${plural(s.unavailable, "book")} cannot be read now: the drive is not connected, or the file was moved or changed since the last scan . Connect the drive or scan it again, then Refresh.`,
    ["See why", () => { con.filter = "unavailable"; renderPlan(); $("#plan-filter").scrollIntoView({ block: "nearest" }); }],
    ["Open Drives & scan", () => show("drives")]]);
  if (s.refreshed) notes.push(["", `${plural(s.refreshed, "file")} changed since the last scan (e.g. opened in Calibre) and ${s.refreshed === 1 ? "was" : "were"} read again; category, title and lists were kept.`]);
  if (s.renamed_for_conflict) notes.push(["", `${plural(s.renamed_for_conflict, "name")} got a number because another book or file had the same name.`]);
  if (s.extras) notes.push(["", `${plural(s.extras, "file")} in the library ${s.extras === 1 ? "is" : "are"} no longer wanted (discarded since). ${s.extras === 1 ? "It is" : "They are"} left there.`]);
  put($("#plan-notes"), ...notes.map(([cls, t, ...actions]) => h("li", { class: cls }, t,
    actions.map(([label, go]) => h("button", { type: "button", class: "link", onclick: go }, label)))));

  const counts = { todo, copy: s.copy + s.adopt, rename: s.rename, unavailable: s.unavailable, present: s.present, all: items.length };
  const labels = { todo: "To do", copy: "Copy", rename: "Update", unavailable: "Not reachable", present: "In library", all: "All" };
  if (!counts[con.filter] && con.filter !== "todo") con.filter = "todo";
  put($("#plan-filter"), ...Object.keys(labels).filter(k => k === "todo" || k === "all" || counts[k]).map(k =>
    h("button", { class: con.filter === k ? "on" : "", onclick: () => { con.filter = k; renderPlan(); } }, `${labels[k]} (${counts[k]})`)));
  const match = {
    todo: i => ["copy", "rename", "adopt"].includes(i.action), copy: i => i.action === "copy" || i.action === "adopt",
    rename: i => i.action === "rename", unavailable: i => i.action === "unavailable", present: i => i.action === "present", all: () => true,
  }[con.filter];
  const rows = items.filter(match);
  const LIMIT = 500;
  $("#plan-shown").textContent = rows.length > LIMIT ? `showing the first ${LIMIT} of ${rows.length}` : "";
  put($("#plan-list"), ...rows.slice(0, LIMIT).map(i => h("tr", {},
    h("td", {}, h("span", { class: "badge " + i.action }, ACTION_LABEL[i.action])),
    h("td", { class: "path sub", title: i.action === "rename" ? i.current : (i.source_path || i.source) }, i.action === "rename" ? i.current : i.source),
    h("td", { class: "path", title: i.target }, i.target,
      i.action === "rename" ? h("div", { class: "sub" }, `Already in the library: will be ${moveWord(i)}, no new copy`) : null),
    h("td", { class: "num" }, size(i.size)),
    h("td", { class: "sub" + (i.action === "unavailable" ? " why" : ""), title: i.notes.join("; ") }, [
      i.undecided ? "undecided duplicate" : null, i.review ? "category to review" : null, ...i.notes].filter(Boolean).join("; ")))));
  if (!rows.length) put($("#plan-list"), h("tr", {}, h("td", { colspan: 5, class: "sub" }, todo ? "Nothing here." : "Nothing to do: the library is up to date.")));
  $("#plan-run").disabled = !todo || !s.enough_space;
  $("#plan-run").textContent = !todo ? "Nothing to do" : todo === s.rename ? `Update library (${todo})` : `Start copying (${todo})`;
}

$("#plan-run").addEventListener("click", async () => {
  const s = con.plan.summary;
  const n = s.copy + s.adopt, only = !n && s.rename;  // only: nothing new, just books that are there already
  const title = only ? `Update ${plural(s.rename, "book")} already in the library?`
    : `Copy ${plural(n, "book")}${s.scope ? " of " + s.scope : ""} (${size(s.bytes_to_copy)})` + (s.rename ? ` and update ${s.rename} already in the library` : "") + "?";
  const moved = s.rename ? `${only ? "Their files are" : "The files of those already there are"} moved or renamed, with no new copy.\n\n` : "";
  if (await confirmBox(`Into ${s.dest}.\n\n${moved}Your original files are not touched. You can stop at any time and run again to resume.`, { title, ok: only ? "Update library" : "Start copying" })) {
    con.run = { dest: s.dest, skip_undecided: $("#plan-skip").checked, scope: con.planScope };
    startJob("/api/consolidate", con.run);
  }
});

// After a copy, the books that are now in the library leave the selection, so
// the next copy starts clean. What could not be copied stays selected.
async function finishCopy(st) {
  const run = con.run;
  con.run = null;
  stale.shas.clear();  // the copy updated the books it covered; the panel still tells for the others
  renderNotice();
  const here = () => VIEW === "consolidate" && con.step === 4;
  if (run.scope.kind !== "selection") { if (here()) makePlan(); return; }
  let left = [];
  try {
    const d = await api("/api/organize/books", { ...run, limit: 100000 });
    left = d.books.filter(b => b.state === "copy");
  } catch (e) { return toast(e.message, true); }  // keep the selection when in doubt
  const still = new Set(left.flatMap(b => b.file_ids));
  dropFromCopy(run.scope.file_ids.filter(id => !still.has(id)));
  if (VIEW === "library") loadLibrary();
  if (!here()) return dropPlan();
  if (noSelection()) {
    dropPlan();
    $("#plan-done").hidden = false;
    loadReport();
  } else if (planScope().kind === "selection" && left.length) makePlan();
  else dropPlan();
}
$("#plan-more").addEventListener("click", () => show("library"));

async function loadReport() {
  const dest = $("#plan-dest").value.trim();
  if (!dest) return;
  try {
    con.report = await api("/api/consolidate/report?" + new URLSearchParams({ dest }));
  } catch (e) { $("#report-panel").hidden = true; $("#wiz-history").hidden = true; return; }
  const r = con.report;
  $("#wiz-history").hidden = !r.library;
  $("#report-panel").hidden = !r.library || !con.history;
  if (!r.library) return;
  $("#report-count").textContent = `${plural(r.count, "file")} · ${size(r.bytes)}`;
  $("#report-rest").textContent = r.not_in_library ? `${plural(r.not_in_library, "book")} on other drives ${r.not_in_library === 1 ? "is" : "are"} not in the library yet.` : "";
  $("#report-csv").disabled = !r.count;
  const LIMIT = 500;
  put($("#report-list"), ...r.files.slice(0, LIMIT).map(f => h("tr", {},
    h("td", {}, f.volume), h("td", { class: "path", title: f.full_path || f.rel_path }, f.rel_path),
    h("td", { class: "num" }, size(f.size)), h("td", { class: "sub" }, f.reason),
    h("td", { class: "path sub", title: f.library_file }, f.library_file))),
    r.files.length > LIMIT ? h("tr", {}, h("td", { colspan: 5, class: "sub" }, `… and ${r.files.length - LIMIT} more in the downloaded list.`)) : null);
  if (!r.count) put($("#report-list"), h("tr", {}, h("td", { colspan: 5, class: "sub" }, "Nothing yet.")));
  const undoable = r.history.find(x => !x.undone_at && !x.purged);
  put($("#run-list"), ...r.history.map(x => h("tr", {},
    h("td", {}, x.id), h("td", {}, (x.started_at || "").replace("T", " ").slice(0, 16)),
    x.set_aside ? h("td", { class: "sub" }, `${plural(x.set_aside, "repeated file")} set aside`)
      : h("td", { class: "sub", title: `${x.folder_template} | ${x.name_template} | ${x.style}` }, `${x.folder_template || "(root)"} / ${x.name_template}` + (x.style && x.style !== "as written" ? ` · ${x.style}` : "")),
    h("td", { class: "num" }, x.copied), h("td", { class: "num" }, x.renamed), h("td", { class: "num" }, x.failed),
    h("td", {}, x.undone_at ? h("span", { class: "badge muted" }, "undone")
      : x.purged ? h("span", { class: "badge muted" }, "deleted for good")
      : x === undoable ? h("button", { class: "danger job-btn", title: x.set_aside ? "Put these files back where they were" : "Remove the copies this run made from the library and put renamed books back", onclick: () => undoRun(x) }, "Undo") : ""))));
}

async function undoRun(run) {
  const msg = run.set_aside ? `The ${plural(run.set_aside, "file")} it set aside ${run.set_aside === 1 ? "goes" : "go"} back to where ${run.set_aside === 1 ? "it was" : "they were"} in the library.` : `The ${plural(run.copied, "file")} it copied into the library are removed (only if unchanged) and books it renamed get their old names back.\n\nFiles outside the library are not touched.`;
  if (await confirmBox(msg, { title: `Undo run ${run.id}?`, ok: "Undo run", danger: true })) startJob("/api/consolidate/undo", { dest: con.report.dest, run_id: run.id });
}

$("#report-csv").addEventListener("click", () => {
  const cols = ["volume", "rel_path", "full_path", "size", "title", "reason", "library_file"];
  const esc = v => { const t = v == null ? "" : String(v); return /[",\n\r]/.test(t) ? `"${t.replace(/"/g, '""')}"` : t; };
  const lines = [["drive", "path", "full_path", "size", "title", "reason", "library_file"].join(","),
    ...con.report.files.map(f => cols.map(c => esc(f[c])).join(","))];
  const blob = new Blob(["﻿" + lines.join("\r\n")], { type: "text/csv;charset=utf-8" });
  const a = h("a", { href: URL.createObjectURL(blob), download: "deletable.csv" });
  document.body.append(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
});

// ------------------------------------------------------------------ background jobs (scan, categorize, lookup)

let polling = null;
let JOB_STARTED_HERE = false;
let POLLED_RUNNING = false;  // a job was running when last asked
async function startJob(path, body) {
  try {
    await api(path, body);
    JOB_STARTED_HERE = true;
    JOB_SEEN = true;
    pollJob();
    return true;
  } catch (e) { toast(e.message, true); return false; }
}
const startScan = (folder, name) => startJob("/api/scan", { folder, name });

function jobLines(st) {
  const c = st.counts || {};
  const r = st.result || {};
  if (st.kind === "scan") {
    if (st.running) return [`Scanning … ${st.processed} files`, `new ${c.added || 0} · changed ${c.updated || 0} · unchanged ${(c.unchanged || 0) + (c.refreshed || 0)} · errors ${c.error || 0}`];
    return [`Scan of “${r.volume}” finished.`, `added ${r.added} · updated ${r.updated} · moved ${r.moved} · missing ${r.missing} · unchanged ${r.unchanged} · errors ${r.errors.length}`,
      ...(r.calibre || []).map(p => `Calibre library left out: ${p} (see the Calibre page).`)];
  }
  if (st.kind === "lookup") {
    if (st.running) return [`Looking up online … ${st.processed} books`, `found ${c.found || 0} · not found ${c.not_found || 0} · errors ${c.error || 0}`];
    return ["Online lookup finished" + (r.sources ? ` (${r.sources.join(", ")}).` : "."),
      `looked up ${r.looked_up} · found ${r.found} · not found ${r.not_found} · errors ${r.errors} · ${r.filled} empty fields filled`,
      ...(r.skipped || []).map(s => `Skipped for the rest of the run: ${s}`),
      ...(r.later ? [r.later] : []),
      ...(r.stopped ? [`Stopped: ${r.stopped}`] : [])];
  }
  if (st.kind === "categorize") {
    if (st.running) return ["Categorizing …"];
    return ["Categorizing finished.", `from file subjects ${r.embedded} · online ${r.online} · folders ${r.folder} · title keywords ${r.keyword} · kept ${r.kept} · set by you ${r.manual} · uncategorized ${r.uncategorized}`,
      ...(r.review ? [`${r.review} of them are guesses waiting in “To review”.`] : [])];
  }
  if (st.kind === "consolidate") {
    if (st.running) return [`Copying to the library … ${st.processed} books`, `copied ${c.copied || 0} · moved or renamed ${c.renamed || 0} · in library already ${(c.present || 0) + (c.adopted || 0)} · not reachable ${c.unavailable || 0} · errors ${c.error || 0}`];
    return [`Run ${r.run_id} finished.`, `copied and verified ${r.copied} · moved or renamed ${r.renamed} · in library already ${r.present + r.adopted} · not reachable ${r.unavailable} · failed ${r.failed}`,
      `${plural(r.deletable, "file")} on other drives (${size(r.deletable_bytes)}) now ${r.deletable === 1 ? "has" : "have"} a verified copy in the library: see History (also saved as ${r.report_file}).`,
      ...(r.errors || []).slice(0, 10).map(([p, e]) => `Failed: ${p}: ${e}`)];
  }
  if (st.kind === "update") {
    if (st.running) return [`Updating the library … ${st.processed} books`];
    return [r.renamed ? `${r.renamed === 1 ? "1 library copy" : `${r.renamed} library copies`} updated.` : "Nothing to update in the library.", `moved or renamed ${r.renamed} · failed ${r.failed}`,
      ...(r.errors || []).slice(0, 10).map(([p, e]) => `Failed: ${p}: ${e}`)];
  }
  if (st.kind === "calibre") {
    if (st.running) return [`Exporting for Calibre … ${plural(c.exported || 0, "book")}`];
    return [`${plural(r.books, "book")} ready for Calibre.`, `${plural(r.files, "file")} · ${size(r.bytes)} · in ${r.folder}`,
      ...(r.unavailable ? [`${plural(r.unavailable, "book")} left out or incomplete, because a file cannot be read now (is its drive connected?): ${r.unavailable_titles.slice(0, 5).join(", ")}${r.unavailable > 5 ? "…" : ""}`] : []),
      ...r.errors.slice(0, 5).map(([t, m]) => `Failed: ${t}: ${m}`)];
  }
  if (st.kind === "backup") return st.running ? ["Saving a backup …"] : [`Backup saved (${size(r.size)}).`, r.file];
  if (st.kind === "restore") {
    return st.running ? ["Restoring …"] : [`Backup of ${when(r.created_at)} restored: ${backupHolds(r)}.`,
      ...(r.before ? ["What was here before was saved too: in the list below, it is marked “saved before a restore”."] : [])];
  }
  if (st.kind === "repeats") {
    const n = r.groups ? r.groups.filter(g => !g.kept).length : 0;
    return [st.running ? `Checking the library … ${st.processed} files read` : `Library checked: ${n ? `${plural(n, "book")} more than once` : "no repeated files"}.`];
  }
  if (st.kind === "aside") return [st.running ? `Setting files aside … ${c["set aside"] || 0}` : `${plural(r.removed || 0, "file")} set aside.`];
  if (st.kind === "purge") return [st.running ? `Deleting … ${st.processed} files` : `${plural(r.deleted || 0, "file")} deleted for good.`];
  if (st.kind === "undo") {
    if (st.running) return [`Undoing … ${st.processed} files`];
    return [`Run ${r.run_id} undone.`, `removed ${r.removed} copies · put back ${r.restored} files · left ${r.skipped}`,
      ...(r.notes || []).slice(0, 10).map(([p, n]) => `${p}: ${n}`)];
  }
  return [st.label || ""];
}

function renderJob(st) {
  for (const box of $$(".job-status")) {
    const mine = box.dataset.kinds.split(",").includes(st.kind);
    if (!mine) {
      // another kind of job: only say it is busy
      box.hidden = !st.running;
      box.className = "job-status scan-status";
      if (st.running) put(box, h("b", {}, `Busy: ${st.label} …`));
      continue;
    }
    box.hidden = !(st.running || st.result || st.error);
    if (st.stopped) {
      box.className = "job-status scan-status";
      put(box, h("b", {}, "Stopped: "), st.error);
      continue;
    }
    if (st.error) {
      box.className = "job-status scan-status err";
      put(box, h("b", {}, "Failed: "), st.error);
      continue;
    }
    if (box.hidden) continue;
    const [head, ...rest] = jobLines(st);
    box.className = "job-status scan-status" + (st.running ? "" : " ok");
    const errors = st.kind === "scan" && st.result ? st.result.errors.slice(0, 10).map(([p, e]) => `${p}: ${e}`) : [];
    put(box, h("b", {}, head),
      st.running && st.stopping ? h("span", { class: "sub" }, " stopping …") : null,
      st.running && !st.stopping ? h("button", { class: "link danger-link job-stop", onclick: stopJob }, "Stop") : null,
      ...rest.map(t => h("div", {}, t)),
      st.running ? h("ul", {}, (st.recent || []).slice(-6).map(([ev, item]) => h("li", {}, `${ev}: ${item}`))) : null,
      errors.length ? h("ul", {}, errors.map(e => h("li", {}, e))) : null);
  }
  POLLED_RUNNING = !!st.running;
  for (const b of $$(".job-btn")) b.disabled = POLLED_RUNNING || (b.id === "cal-export" && !cal.picked.size);
  renderPill(st);
}

// The pill at the top shows a running job on every page; click it to go to its page.
const JOB_VIEW = { scan: "drives", lookup: "categories", categorize: "categories", consolidate: "consolidate", undo: "consolidate", update: "consolidate", repeats: "dupes", aside: "dupes", purge: "dupes", calibre: "calibre", backup: "settings", restore: "settings" };
let pillTimer = null;
let JOB_SEEN = false;  // a job ran while this page was open (old results are not shown at load)
function renderPill(st) {
  const pill = $("#jobpill");
  clearTimeout(pillTimer);
  pill.onclick = () => show(JOB_VIEW[st.kind] || "home");
  if (st.running) {
    JOB_SEEN = true;
    pill.className = "jobpill";
    pill.title = "Open the page of this task";
    put(pill, h("span", { class: "spin" }), h("span", { class: "label" }, jobLines(st)[0]),
      st.stopping ? h("span", { class: "sub" }, "stopping …")
        : h("span", { class: "link danger-link", role: "button", tabindex: "0", title: "Stop this task",
          onclick: e => { e.stopPropagation(); stopJob(); },
          onkeydown: e => { if (e.key === "Enter") { e.stopPropagation(); e.preventDefault(); stopJob(); } } }, "Stop"));
    pill.hidden = false;
  } else if (JOB_SEEN && (st.result || st.error)) {
    const head = st.error ? (st.stopped ? "Stopped: " : "Failed: ") + st.error : jobLines(st)[0];
    pill.className = "jobpill done";
    put(pill, h("span", { class: st.error ? "err" : "ok" }, st.error ? "!" : "✓"), h("span", { class: "label" }, head));
    pill.hidden = false;
    pillTimer = setTimeout(() => (pill.hidden = true), 12000);
  } else {
    pill.hidden = true;
  }
}

async function stopJob() {
  try { await api("/api/job/stop", { wait: 0 }); pollJob(); }
  catch (e) { toast(e.message, true); }
}

async function pollJob() {
  clearTimeout(polling);
  const st = await api("/api/job");
  renderJob(st);
  if (!st.running && st.kind === "consolidate" && con.run) await finishCopy(st);
  if (!st.running && st.kind === "calibre" && cal.waiting) await finishExport(st);
  if (!st.running && st.kind === "backup" && VIEW === "settings") loadBackups();
  if (!st.running && st.kind === "restore" && st.result && JOB_STARTED_HERE) {
    // everything on the page came from the old catalog: start it again, and say there how it went
    try { sessionStorage.setItem("shelfwise-restored", "1"); } catch (e) { /* storage off */ }
    return location.reload();
  }
  if (!st.running && st.kind === "update" && UPDATING.shas.length) finishUpdate(st);
  if (!st.running && ["repeats", "aside", "purge"].includes(st.kind)) finishRepeats(st);
  if (!st.running && ["scan", "consolidate", "undo", "update"].includes(st.kind)) forgetRepeats();
  if (st.running) polling = setTimeout(pollJob, 700);
  else if (st.result) {
    await loadSummary();
    if (VIEW === "home") loadHome();
    if (VIEW === "dupes" && st.kind === "scan") loadDupes();
    if (!$("#view-drives").hidden) loadDrives();
    if (!$("#view-categories").hidden) loadCategories();
    if (st.kind === "categorize" && CHAIN_LOOKUP) {
      const body = CHAIN_LOOKUP;
      CHAIN_LOOKUP = null;
      return startJob("/api/lookup", body);
    }
    if (st.kind === "undo" && JOB_STARTED_HERE && !$("#view-consolidate").hidden) {
      JOB_STARTED_HERE = false;
      loadReport();
      if (con.step === 4) makePlan();
    }
    if (st.kind === "lookup" && JOB_STARTED_HERE) {
      JOB_STARTED_HERE = false;
      if (!$("#view-library").hidden) loadLibrary();
      if (LOOKUP_DRAWER && !$("#drawer").hidden) openDrawer(LOOKUP_DRAWER);
      LOOKUP_DRAWER = null;
      const r = st.result || {};
      if ($("#view-categories").hidden && r.looked_up !== undefined)
        toast(`Online lookup finished: ${r.found} found, ${r.not_found} not found` + (r.errors ? `, ${r.errors} errors (last: ${r.last_error})` : "") + ".", !!r.errors && !r.found);
    }
    CATS = [];
  }
}

combo($("#scan-name"), () => (SUMMARY ? SUMMARY.volumes : []).map(v => ({ value: v.name, label: v.name })));
$("#scan-form").addEventListener("submit", e => {
  e.preventDefault();
  startScan($("#scan-folder").value.trim(), $("#scan-name").value.trim());
});

// folder browser
let browsePath = null;
async function browseTo(path) {
  try {
    const d = await api("/api/browse?" + new URLSearchParams(path ? { path } : {}));
    browsePath = d.path;
    put($("#browser-roots"), ...d.roots.map(r => h("button", { type: "button", class: "secondary", onclick: () => browseTo(r) }, r)));
    $("#browser-path").textContent = d.path || "Pick a starting point above.";
    put($("#browser-dirs"), 
      d.parent ? h("li", { class: "up", onclick: () => browseTo(d.parent) }, "⬑ ..") : "",
      ...d.dirs.map(name => h("li", { onclick: () => browseTo(joinPath(d.path, name)) }, "📁 " + name)));
    $("#browser-choose").disabled = !d.path;
  } catch (e) { toast(e.message, true); }
}
function joinPath(base, name) {
  const sep = base.includes("\\") && !base.includes("/") ? "\\" : "/";
  return base.endsWith(sep) ? base + name : base + sep + name;
}
let browseInput = null;
function openBrowser(input) {
  browseInput = input;
  $("#browser").showModal();
  browseTo(input.value.trim() || null);
}
$("#browse-btn").addEventListener("click", () => openBrowser($("#scan-folder")));
$("#browser").addEventListener("close", () => {
  if ($("#browser").returnValue !== "ok" || !browsePath || !browseInput) return;
  const own = browseInput.dataset.subfolder;  // made inside the chosen folder
  browseInput.value = own && !browsePath.endsWith(own) ? joinPath(browsePath, own) : browsePath;
  browseInput.dispatchEvent(new Event("change"));
});

// ------------------------------------------------------------------ Calibre
// Its own page: choose books, export them to a folder, then what to do in Calibre.

const cal = { books: [], lists: [], shown: [], picked: new Set(), at: "", look: "list", rows: 0 };
try { cal.look = localStorage.getItem("shelfwise-cal-look") === "grid" ? "grid" : "list"; } catch (e) { /* storage off */ }
const CAL_ROWS = 200;  // books drawn at once; the search and the selection cover every book
const calError = msg => { $("#cal-error").hidden = !msg; $("#cal-error").textContent = msg || ""; };

async function loadCalibre() {
  try {
    const [c, b] = await Promise.all([api("/api/calibre"), api("/api/calibre/books")]);
    cal.books = b.books;
    cal.lists = b.lists;
    const ids = new Set(b.books.map(x => x.id));
    cal.picked = new Set([...cal.picked].filter(id => ids.has(id)));
    if (!$("#cal-folder").value) $("#cal-folder").value = c.folder;
    $("#cal-scans").checked = c.scan_calibre;
    $("#cal-gone").hidden = ids.size > 0;
    $("#cal-pick").hidden = !ids.size;
    $("#cal-gone").textContent = c.library ? `There are no books to show from your library folder, ${c.library}. If it is on an external disk, connect it and open this page again.`
      : "You have no library folder yet. Copy books to one first, in Copy to library.";
    showExport(c);
    renderCalibre();
  } catch (e) { toast(e.message, true); }
}
function showExport(c) {
  $("#cal-add").hidden = $("#cal-replaces").hidden = !c.exported;
  $("#cal-where").textContent = c.folder;
}

// what the column on the left can show: "" (all), "picked", "list:<id>", "cat:<path>", "none"
function calFilter(at) {
  const i = at.indexOf(":"), value = at.slice(i + 1);
  if (at === "picked") return b => cal.picked.has(b.id);
  if (at === "none") return b => !b.category;
  if (at.startsWith("list:")) return b => b.lists.includes(value);
  if (at.startsWith("cat:")) return b => b.category === value || b.category.startsWith(value + "/");
  return () => true;
}
function renderCalFacets() {
  const count = at => cal.books.filter(calFilter(at)).length;
  const item = (at, label, cls = "") => h("button", { type: "button", class: "facet " + cls + (cal.at === at ? " on" : ""), title: label,
    onclick: () => { cal.at = at; renderCalibre(); } }, h("span", { class: "name" }, label), h("span", { class: "n" }, count(at)));
  const paths = new Set();  // every category with books here, and the levels above it
  for (const b of cal.books) b.category.split("/").reduce((up, p) => { const path = up ? up + "/" + p : p; if (p) paths.add(path); return path; }, "");
  const tree = [...paths].sort((x, y) => plain(x.replaceAll("/", "\u0001")).localeCompare(plain(y.replaceAll("/", "\u0001"))));
  put($("#cal-facets"),
    item("", "Whole library"), item("picked", "Selected"),
    h("div", { class: "facet-head" }, "Your lists"), ...cal.lists.map(l => item("list:" + l.id, l.name)),
    cal.lists.length ? null : h("div", { class: "facet-note" }, "None yet. Make one in Lists."),
    h("div", { class: "facet-head" }, "Categories"),
    ...tree.map(p => item("cat:" + p, p.split("/").pop(), "depth-" + Math.min(p.split("/").length - 1, 3))),
    count("none") ? item("none", "No category", "warn") : null);
}

const CAL_SORT = {
  title: b => plain(b.title), authors: b => b.authors ? plain(b.authors) : "\uffff", category: b => b.category ? plain(b.category) : "\uffff",
};
function renderCalibre(keep = false) {
  const words = plain($("#cal-q").value).split(/\s+/).filter(Boolean), sort = $("#cal-sort").value;
  cal.shown = cal.books.filter(calFilter(cal.at)).filter(b => { const t = plain(`${b.title} ${b.authors} ${b.category}`); return words.every(w => t.includes(w)); });
  if (sort === "new") cal.shown.sort((x, y) => y.copied_at.localeCompare(x.copied_at));
  else cal.shown.sort((x, y) => CAL_SORT[sort](x).localeCompare(CAL_SORT[sort](y)));
  if (!keep) { cal.rows = CAL_ROWS; $("#cal-books").scrollTop = 0; }
  $$("#cal-look button").forEach(b => mark(b, b.dataset.look === cal.look));
  const grid = cal.look === "grid", some = cal.shown.slice(0, cal.rows);
  $("#cal-table").hidden = grid;
  $("#cal-grid").hidden = !grid;
  $("#cal-none").hidden = cal.shown.length > 0;
  const list = cal.at.startsWith("list:") && cal.lists.find(l => "list:" + l.id === cal.at), empty = list && !cal.books.some(calFilter(cal.at));
  $("#cal-partial").hidden = !list || !list.partial || empty;
  $("#cal-none").textContent = empty ? (list.partial ? "None of the books in this list are in your library folder. Copy them first, in Copy to library." : "This list is empty. Add books to it in All books.")
    : cal.at === "picked" && !words.length ? "Nothing selected yet. Choose a list or a category, and tick books." : "No books match.";
  put($("#cal-grid"), ...(grid ? some.map(calCard) : []));
  put($("#cal-list"), ...(grid ? [] : some.map(calRow)));
  $("#cal-more").hidden = cal.shown.length <= cal.rows;
  $("#cal-more").textContent = `Show more (${cal.shown.length - cal.rows} not shown)`;
  countCalibre();
}
// a click anywhere on a book ticks it
function calPickable(b, el, box) {
  const paint = () => { box.checked = cal.picked.has(b.id); el.classList.toggle("selected", box.checked); };
  el.addEventListener("click", e => {
    if (e.target.tagName === "LABEL") return;  // it clicks its box, which comes here too
    cal.picked.has(b.id) ? cal.picked.delete(b.id) : cal.picked.add(b.id);
    paint();
    countCalibre();
  });
  paint();
  return el;
}
const calBox = b => h("input", { type: "checkbox", "aria-label": `Select ${b.title}` });
const calNote = b => b.undecided ? h("span", { title: "The library has more than one version of it: choose in Duplicates" }, " · more than one version") : null;
function calRow(b) {
  const box = calBox(b);
  return calPickable(b, h("tr", {}, h("td", { class: "pick" }, box),
    h("td", { title: b.title }, withCover(b.id, b.title, h("div", { class: "cal-title" }, b.title), h("div", { class: "sub" }, b.authors || "—", calNote(b)))),
    h("td", { class: "sub", title: b.category }, b.category.replaceAll("/", "/\u200b") || "—"), h("td", {}, b.formats.map(fmtBadge)), h("td", { class: "num" }, size(b.size))), box);
}
function calCard(b) {
  const box = calBox(b);
  return calPickable(b, h("li", { class: "card", title: [b.title, b.authors, b.category].filter(Boolean).join("\n") }, coverOf(b.id, b.title),
    h("div", { class: "txt" }, h("div", { class: "ttl" }, h("span", { class: "t1" }, b.title)), h("div", { class: "t2" }, b.authors || "—")),
    h("div", { class: "tags" }, h("label", { class: "pick" }, box), b.formats.map(fmtBadge))), box);
}
function countCalibre() {
  const n = cal.picked.size, chosen = cal.books.filter(b => cal.picked.has(b.id));
  const every = cal.shown.length > 0 && cal.shown.every(b => cal.picked.has(b.id));
  renderCalFacets();
  $("#cal-listed").textContent = `${plural(cal.shown.length, "book")} · ${plural(cal.shown.reduce((s, b) => s + b.formats.length, 0), "file")}`;
  $("#cal-every").textContent = every ? "Unselect these" : `Select ${cal.shown.length === 1 ? "this book" : `all${cal.shown.length ? " " + cal.shown.length : ""}`}`;
  $("#cal-every").disabled = !cal.shown.length;
  $("#cal-clear-sel").hidden = !n;
  $("#cal-export").disabled = !n || POLLED_RUNNING;
  $("#cal-export").textContent = n ? `Export ${plural(n, "book")}` : "Export";
  $("#cal-count").textContent = n ? `${plural(chosen.reduce((s, b) => s + b.formats.length, 0), "file")} · ${size(chosen.reduce((s, b) => s + b.size, 0))}` : "Select books above first.";
}
$("#cal-every").addEventListener("click", () => {
  const every = cal.shown.every(b => cal.picked.has(b.id));
  for (const b of cal.shown) every ? cal.picked.delete(b.id) : cal.picked.add(b.id);
  renderCalibre(true);
});
$("#cal-clear-sel").addEventListener("click", () => { cal.picked.clear(); renderCalibre(true); });
$("#cal-more").addEventListener("click", () => { cal.rows += CAL_ROWS; renderCalibre(true); });
$("#cal-q").addEventListener("input", debounce(() => renderCalibre(), 200));
$("#cal-sort").addEventListener("change", () => renderCalibre());
$$("#cal-look button").forEach(b => b.addEventListener("click", () => {
  cal.look = b.dataset.look;
  try { localStorage.setItem("shelfwise-cal-look", cal.look); } catch (e) { /* storage off */ }
  renderCalibre();
}));

$("#cal-form").addEventListener("submit", async e => {
  e.preventDefault();
  calError("");
  if (!cal.picked.size) return;
  try {
    await api("/api/calibre/export", { folder: $("#cal-folder").value.trim(), picked: [...cal.picked] });
  } catch (err) { return calError(err.message); }
  cal.waiting = true;
  JOB_SEEN = true;
  pollJob();
});
async function finishExport(st) {
  cal.waiting = false;
  if (st.result) { cal.picked.clear(); if (cal.at === "picked") cal.at = ""; }
  if (VIEW !== "calibre") return;
  renderCalibre();
  showExport(await api("/api/calibre"));
}
$("#cal-clear").addEventListener("click", async () => {
  try {
    const r = await api("/api/calibre/clear", {});
    toast(`${plural(r.deleted, "exported file")} deleted.` + (r.kept ? ` ${plural(r.kept, "file")} changed since the export or in use: kept.` : ""));
    $("#view-calibre .job-status").hidden = true;
    showExport(await api("/api/calibre"));
  } catch (e) { toast(e.message, true); }
});
$("#cal-open").addEventListener("click", () => api("/api/calibre/open", {}).catch(e => toast(e.message, true)));
$("#cal-help").addEventListener("click", () => $("#page-help").click());
$("#cal-browse").addEventListener("click", () => openBrowser($("#cal-folder")));
$("#cal-scans").addEventListener("change", async e => {
  try {
    await api("/api/calibre/settings", { scan_calibre: e.target.checked });
    toast(e.target.checked ? "The next scans also read Calibre libraries." : "The next scans leave Calibre libraries out.");
  } catch (err) { e.target.checked = !e.target.checked; toast(err.message, true); }
});

// ------------------------------------------------------------------ settings

async function loadSettings() {
  const [cat, o] = await Promise.all([loadCategoryList(), api("/api/organize")]);
  renderGoogleKey(cat.lookup.google_key);
  loadRules();
  loadBackups();
  const mine = o.presets.filter(p => !p.builtin);
  put($("#preset-list"), ...(mine.length ? mine.map(p => h("li", {},
    h("b", {}, p.name),
    h("code", { class: "sub" }, [p.folder, p.name_template].filter(Boolean).join(" / ")),
    h("button", { type: "button", class: "link danger-link", onclick: async () => {
      if (!await confirmBox("Books already in the library keep their names.", { title: `Delete the preset “${p.name}”?`, ok: "Delete", danger: true })) return;
      try { await api("/api/organize/presets/delete", { name: p.name }); con.loaded = false; toast("Preset deleted."); loadSettings(); }
      catch (e) { toast(e.message, true); }
    } }, "delete"))) : [h("li", { class: "sub" }, "None yet. In Copy to library, use “Save as preset…”.")]));
  put($("#catalog-info"),
    h("dt", {}, "Catalog file"), h("dd", {}, h("code", {}, SUMMARY.catalog || "")),
    h("dt", {}, "Contents"), h("dd", {}, `${plural(SUMMARY.books, "book")} · ${plural(SUMMARY.files, "file")} on ${plural(SUMMARY.volumes.length, "drive")}`),
    h("dt", {}, "Version"), h("dd", {}, "Shelfwise " + $(".version").textContent.replace(/^v/, "")));
}

// ------------------------------------------------------------------ backups

const when = iso => iso ? new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "?";
const backupHolds = b => [`${plural(b.files, "file")} on ${plural(b.drives, "drive")}`, b.lists ? plural(b.lists, "list") : ""].filter(Boolean).join(", ");
async function loadBackups(folder = $("#backup-folder").value.trim()) {
  const b = await api("/api/backup?" + new URLSearchParams({ folder }));
  if (!$("#backup-folder").value) $("#backup-folder").value = b.folder;
  $("#backup-same").hidden = !b.same_disk;
  renderAuto(b.auto);
  const row = (x, note) => h("li", {},
    h("b", {}, when(x.created_at)),
    h("span", { class: "sub", title: x.file }, [note, backupHolds(x), size(x.size), x.computer && `from ${x.computer}`].filter(Boolean).join(" · ")),
    x.newer ? h("span", { class: "sub" }, `needs Shelfwise ${x.version}`)
      : h("button", { type: "button", class: "link", onclick: () => restoreBackup(x) }, "Restore…"));
  const rows = [...b.backups.map(x => row(x, x.auto ? "automatic" : "")), ...b.before.map(x => row(x, "saved before a restore"))];
  put($("#backup-list"), ...(rows.length ? rows : [h("li", { class: "sub" },
    !b.folder ? "Choose the folder where your backups are." : b.reachable ? "None in this folder yet." : "This folder is not there now. If it is on an external disk, connect it.")]));
}
function renderAuto(a) {
  for (const x of $$("#backup-every button")) {
    x.classList.toggle("on", x.dataset.every === a.every);
    x.setAttribute("aria-checked", x.dataset.every === a.every);
  }
  const last = a.last ? `Last backup ${ago(a.last)}. ` : "";
  $("#backup-auto-state").textContent = a.every === "off" ? `${last}Only when you press Back up now.`
    : a.error ? `The last automatic backup failed: ${a.error}`
      : !a.folder ? "Starts after your first backup, or when you choose here with a folder above."
        : `${last}${!a.due ? "" : a.ready ? "The next one starts within a minute. " : "The next one waits for the folder to be there: connect its disk. "}The newest ${a.keep} automatic backups are kept. Those you make yourself are never deleted.`;
}
for (const x of $$("#backup-every button")) x.addEventListener("click", async () => {
  try {
    renderAuto(await api("/api/backup/auto", { every: x.dataset.every, folder: $("#backup-folder").value.trim() }));
    toast(x.dataset.every === "off" ? "Automatic backups are off." : `Shelfwise backs up every ${x.dataset.every}.`);
  } catch (e) { toast(e.message, true); }
});
async function restoreBackup(x) {
  const now = SUMMARY.files || SUMMARY.volumes.length;
  if (!await confirmBox(`It has ${backupHolds(x)}. ` + (now
    ? "It replaces the catalog and the lists on this computer, so anything you did in Shelfwise after that date goes away.\n\nWhat is here now is saved first, so you can go back to it."
    : "This computer has nothing in Shelfwise yet, so nothing is lost.") + "\n\nYour ebook files are not touched.",
  { title: `Restore the backup of ${when(x.created_at)}?`, ok: "Restore", danger: !!now })) return;
  startJob("/api/backup/restore", { file: x.file });
}
$("#backup-form").addEventListener("submit", e => {
  e.preventDefault();
  startJob("/api/backup", { folder: $("#backup-folder").value.trim(), covers: $("#backup-covers").checked });
});
$("#backup-folder").addEventListener("change", () => loadBackups());
$("#backup-browse").addEventListener("click", () => openBrowser($("#backup-folder")));
const openBackups = () => { show("settings"); setTimeout(() => $("#backup-panel").scrollIntoView({ behavior: "smooth" }), 300); };

// ------------------------------------------------------------------ help
// The text is in index.html. Here: the list of topics, the search, and the way from a page
// to its topic and back.

const topics = $$("#help-body .topic").map(el => ({
  el, title: $("h2", el).textContent, about: plain($$(":scope > h2, :scope > p", el).map(x => x.textContent).join(" ")),
  entries: $$("dl > div", el).map(row => ({ row, text: plain(row.textContent) })),
}));
for (const { el } of topics) {
  const { page } = el.dataset, title = $("h2", el);
  const head = h("div", { class: "topic-head" });
  title.replaceWith(head);
  put(head, title, page ? h("button", { type: "button", class: "link", onclick: () => show(page) }, `Open ${TITLES[page]}`) : null);
}
function openTopic(el) {
  for (const b of $$("#help-topics .facet")) b.classList.toggle("on", b.topic === el);
  el.scrollIntoView({ block: "start" });
}
function loadHelp() {
  const words = plain($("#help-q").value).split(/\s+/).filter(Boolean);
  const has = text => words.every(w => text.includes(w));
  let found = 0;
  for (const t of topics) {
    // entries that match; all of them when it is the topic itself that matches
    const hits = t.entries.filter(e => has(e.text)), whole = !hits.length && has(t.about);
    for (const e of t.entries) e.row.hidden = !(whole || hits.includes(e));
    t.n = whole ? t.entries.length : hits.length;
    t.el.hidden = !t.n;
    found += t.n;
  }
  $("#help-none").hidden = found > 0;
  $("#help-found").textContent = words.length ? plural(found, "result") : "";
  put($("#help-topics"), h("div", { class: "facet-head" }, "Topics"), ...topics.filter(t => t.n).map(t => {
    const b = h("button", { type: "button", class: "facet", onclick: () => openTopic(t.el) },
      h("span", { class: "name" }, t.title), words.length ? h("span", { class: "n" }, t.n) : null);
    b.topic = t.el;
    return b;
  }));
  highlightHelp(words);
}
// marks the words found, where the browser can do it without changing the page
function highlightHelp(words) {
  if (!window.Highlight || !CSS.highlights) return;
  CSS.highlights.delete("help");
  if (!words.length) return;
  const ranges = [], walk = document.createTreeWalker($("#help-body"), NodeFilter.SHOW_TEXT);
  while (walk.nextNode()) {
    const node = walk.currentNode, text = node.data.toLowerCase();
    for (const w of words) for (let at = text.indexOf(w); at >= 0; at = text.indexOf(w, at + w.length)) {
      const r = new Range();
      r.setStart(node, at);
      r.setEnd(node, at + w.length);
      ranges.push(r);
    }
  }
  CSS.highlights.set("help", new Highlight(...ranges));
}
$("#help-q").addEventListener("input", debounce(() => { scrollTo(0, 0); loadHelp(); }, 120));
$("#page-help").addEventListener("click", () => {
  const topic = $(`.topic[data-page="${VIEW}"]`);
  $("#help-q").value = "";
  show("help");
  openTopic(topic);
});

// ------------------------------------------------------------------ start

window.addEventListener("unhandledrejection", e => toast(e.reason?.message || String(e.reason), true));
loadSummary().then(() => {
  show(location.hash.slice(1) || "home");
  if (!CATINFO) loadCategoryList();  // review count in the sidebar
  api("/api/job").then(st => {
    if (st.running) return pollJob();
    try {
      if (!sessionStorage.getItem("shelfwise-restored")) return;
      sessionStorage.removeItem("shelfwise-restored");
    } catch (e) { return; }
    JOB_SEEN = true;
    if (st.kind === "restore") renderJob(st);
  });
});


// ------------------------------------------------------------------ quit

$("#quit").addEventListener("click", async () => {
  const job = await api("/api/job").catch(() => ({}));
  const ok = job.running
    ? await confirmBox("Everything done so far is kept; run it again later to finish.",
      { title: `${job.label[0].toUpperCase() + job.label.slice(1)} is still running. Stop it and quit?`, ok: "Stop and quit", danger: true })
    : await confirmBox("Open it again from its shortcut (or `shelfwise ui`) when you need it.", { title: "Quit Shelfwise?", ok: "Quit" });
  if (!ok) return;
  if (job.running) toast(`Stopping ${job.label} …`);
  try {
    await api("/api/quit", { force: !!job.running });
  } catch (err) { toast(err.message, true); return; }
  document.body.replaceChildren(h("div", { class: "stopped" },
    h("h1", {}, "Shelfwise stopped"),
    h("p", {}, "You can close this tab. Your catalog is saved.")));
});
