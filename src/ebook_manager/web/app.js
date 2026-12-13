"use strict";
// Ebook Manager UI. Plain JavaScript, no build step. All text from the catalog is
// inserted with textContent (never innerHTML) because it comes from files on disk.

const TOKEN = document.querySelector('meta[name="api-token"]').content;
// Bump together with API_LEVEL in server.py whenever the page needs new API data.
const API_LEVEL = 2;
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
function toast(msg, isError = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast" + (isError ? " err" : "");
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), isError ? 6000 : 3000);
}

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
    `${plural(SUMMARY.files, "file")} · ${size(SUMMARY.bytes)} · ${plural(SUMMARY.volumes.length, "drive")}`;
  $("#dupe-count").textContent = SUMMARY.dupe_pending || "";
  for (const sel of ["#lib-volume", "#dupe-volume"]) fillSelect($(sel), SUMMARY.volumes.map(v => v.name));
  fillSelect($("#lib-format"), SUMMARY.formats.map(f => f.format));
  const dl = $("#volume-names");
  put(dl, ...SUMMARY.volumes.map(v => h("option", { value: v.name })));
  return SUMMARY;
}

function fillSelect(sel, values) {
  const cur = sel.value;
  const first = sel.options[0];
  put(sel, first, ...values.map(v => h("option", { value: v }, v)));
  sel.value = values.includes(cur) ? cur : "";
}

// ------------------------------------------------------------------ navigation

const VIEWS = { library: loadLibrary, dupes: loadDupes, drives: loadDrives };
function show(view) {
  if (!VIEWS[view]) view = "library";
  for (const t of $$(".tab")) t.classList.toggle("on", t.dataset.view === view);
  for (const s of $$(".view")) s.hidden = s.id !== "view-" + view;
  if (location.hash !== "#" + view) history.replaceState(null, "", "#" + view);
  VIEWS[view]();
}
$$(".tab").forEach(t => t.addEventListener("click", () => show(t.dataset.view)));

// ------------------------------------------------------------------ library

const lib = { sort: "title", dir: "asc", offset: 0, limit: 100 };

async function loadLibrary() {
  const params = new URLSearchParams({
    q: $("#lib-q").value.trim(), volume: $("#lib-volume").value, format: $("#lib-format").value,
    missing: $("#lib-missing").checked ? "1" : "0", sort: lib.sort, dir: lib.dir,
    offset: lib.offset, limit: lib.limit,
  });
  const data = await api("/api/files?" + params);
  const tbody = $("#lib-table tbody");
  if (!data.items.length) {
    const msg = SUMMARY && SUMMARY.files === 0
      ? "The catalog is empty. Go to “Drives & scan” to scan your first folder."
      : "No files match.";
    put(tbody, h("tr", {}, h("td", { colspan: 7, class: "empty" }, msg)));
  } else {
    put(tbody, ...data.items.map(f => h("tr", { onclick: () => openDrawer(f.id) },
      h("td", { title: f.filename }, f.title || f.filename),
      h("td", {}, f.authors || h("span", { class: "sub" }, "—")),
      h("td", { class: "num" }, f.year || ""),
      h("td", {}, h("span", { class: "badge" }, f.format)),
      h("td", { class: "num" }, size(f.size)),
      h("td", {}, f.volume),
      h("td", { class: "num" }, f.copies > 1 ? h("span", { class: "badge warn" }, "×" + f.copies) : ""),
    )));
  }
  for (const th of $$("#lib-table th[data-sort]")) {
    th.classList.toggle("sorted", th.dataset.sort === lib.sort);
    th.classList.toggle("desc", th.dataset.sort === lib.sort && lib.dir === "desc");
  }
  const pager = $("#lib-pager");
  const end = Math.min(data.offset + data.items.length, data.total);
  put(pager, 
    data.total ? `${data.offset + 1}–${end} of ${data.total}` : "",
    h("button", { class: "secondary", disabled: data.offset === 0, onclick: () => { lib.offset = Math.max(0, lib.offset - lib.limit); loadLibrary(); } }, "Previous"),
    h("button", { class: "secondary", disabled: end >= data.total, onclick: () => { lib.offset += lib.limit; loadLibrary(); } }, "Next"),
  );
}
const reloadLibrary = () => { lib.offset = 0; loadLibrary(); };
$("#lib-q").addEventListener("input", debounce(reloadLibrary, 250));
for (const id of ["#lib-volume", "#lib-format", "#lib-missing"]) $(id).addEventListener("change", reloadLibrary);
for (const th of $$("#lib-table th[data-sort]")) {
  th.addEventListener("click", () => {
    if (lib.sort === th.dataset.sort) lib.dir = lib.dir === "asc" ? "desc" : "asc";
    else { lib.sort = th.dataset.sort; lib.dir = ["size", "year"].includes(lib.sort) ? "desc" : "asc"; }
    reloadLibrary();
  });
}

// ------------------------------------------------------------------ file drawer

async function openFile(id, reveal) {
  try { await api("/api/open", { id, reveal }); }
  catch (e) { toast(e.message, true); }
}

async function openDrawer(id) {
  const f = await api("/api/files/" + id);
  const rows = [
    ["Authors", f.authors], ["Year", f.year], ["Publisher", f.publisher], ["ISBN", f.isbn],
    ["Language", f.language], ["Pages", f.pages], ["Format", f.format], ["Size", size(f.size)],
    ["Drive", f.volume], ["Path", f.rel_path], ["Full path", f.full_path],
    ["Metadata", f.meta_source === "embedded" ? "from inside the file" : f.meta_source === "filename" ? "guessed from the file name" : "none found"],
    ["Read error", f.meta_error], ["SHA-256", f.sha256], ["First seen", f.first_seen], ["Last seen", f.last_seen],
    ["Status", f.missing ? "missing on last scan" : null],
  ].filter(([, v]) => v !== null && v !== undefined && v !== "");
  put($("#drawer-body"), 
    h("h2", {}, f.title || f.filename),
    h("div", { class: "actions" },
      h("button", { onclick: () => openFile(f.id, false) }, "Open"),
      h("button", { class: "secondary", onclick: () => openFile(f.id, true) }, "Show in folder")),
    h("dl", {}, rows.flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, v)])),
    f.copies.length ? h("div", {},
      h("h2", {}, "Identical copies"),
      h("ul", { class: "locations" }, f.copies.map(c => h("li", {},
        h("span", { class: "loc-drive" }, c.volume), h("span", { class: "path" }, c.rel_path))))) : null,
  );
  $("#drawer").hidden = false;
}
$("#drawer-close").addEventListener("click", () => ($("#drawer").hidden = true));
document.addEventListener("keydown", e => { if (e.key === "Escape") $("#drawer").hidden = true; });

// ------------------------------------------------------------------ duplicates

const dupes = { status: "pending" };
const REASON_LABEL = { exact: "identical files", isbn: "same ISBN", title: "same title & author", fuzzy: "similar title" };
const FIELDS = [
  ["Authors", v => v.best.authors], ["Year", v => v.best.year], ["Pages", v => v.best.pages],
  ["Size", v => size(v.best.size)], ["ISBN", v => v.best.isbn], ["Language", v => v.best.language],
  ["Publisher", v => v.best.publisher],
  ["Metadata", v => v.best.meta_source === "embedded" ? "embedded" : v.best.meta_source === "filename" ? "from file name" : "none"],
];

async function loadDupes() {
  const kinds = $$("#dupe-kinds input:checked").map(i => i.value);
  const list = $("#dupe-list");
  if (!kinds.length) { put(list, h("div", { class: "empty" }, "Select at least one kind of match.")); return; }
  const params = new URLSearchParams({ status: dupes.status, kinds: kinds.join(","), volume: $("#dupe-volume").value });
  const data = await api("/api/dupes?" + params);
  if (!data.groups.length) {
    const msg = dupes.status === "pending" ? "Nothing left to review. 🎉" : "No groups here.";
    put(list, h("div", { class: "empty" }, msg));
    return;
  }
  put(list, h("p", { class: "hint" }, plural(data.groups.length, "group")), ...data.groups.map(renderGroup));
}

function renderGroup(g) {
  const single = g.versions.length === 1;
  const differs = FIELDS.map(([, get]) => new Set(g.versions.map(v => String(get(v) ?? ""))).size > 1);
  const sameFolder = g.same_folder_formats || [];
  const card = h("article", { class: "group" + (sameFolder.length ? " same-folder" : "") });
  const versions = g.versions.map((v, i) => {
    const checked = v.decision === "keep" || (single && !v.decision);
    const box = h("input", { type: "checkbox", checked, value: v.sha256 });
    const el = h("div", { class: "version" + (checked ? " checked" : "") + (v.decision === "discard" ? " discard" : "") },
      h("div", { class: "head" },
        h("span", { class: "badge" }, v.best.format),
        v.decision ? h("span", { class: "badge " + v.decision }, v.decision) : null,
        h("label", {}, box, "Keep")),
      h("div", { class: "title" }, v.best.title || v.best.filename),
      h("dl", {}, FIELDS.flatMap(([k, get], fi) => {
        const val = get(v);
        return val ? [h("dt", {}, k), h("dd", { class: differs[fi] ? "diff" : null }, val)] : [];
      })),
      h("div", {}, h("b", {}, plural(v.files.length, "location")),
        h("ul", { class: "locations" }, v.files.map(f => h("li", {},
          h("span", { class: "loc-drive" }, f.volume),
          h("span", { class: "path", title: f.rel_path }, f.rel_path),
          h("button", { class: "link", onclick: () => openFile(f.id, false), title: "Open this file" }, "open"),
          h("button", { class: "link", onclick: () => openFile(f.id, true), title: "Show in its folder" }, "show"))))),
    );
    box.addEventListener("change", () => el.classList.toggle("checked", box.checked));
    return el;
  });

  async function act(path, shas, okMsg) {
    try {
      await api(path, { shas });
      toast(okMsg);
      await loadSummary();
      if (dupes.status === "pending" && path !== "/api/undecide") card.remove();
      else loadDupes();
    } catch (e) { toast(e.message, true); }
  }
  const allShas = g.versions.map(v => v.sha256);
  const save = () => {
    const keep = $$(".version input:checked", card).map(i => i.value);
    if (!keep.length) return toast("Tick at least one version to keep.", true);
    act("/api/keep", keep, `Saved: keep ${keep.length}, discard ${allShas.length - keep.length}.`);
  };

  put(card,
    h("header", {},
      h("h3", {}, g.title),
      ...g.reasons.map(r => h("span", { class: "badge muted" }, REASON_LABEL[r] + (r === "fuzzy" && g.fuzzy_score && g.reasons.length === 1 ? ` ${Math.round(g.fuzzy_score)}%` : ""))),
      sameFolder.length ? h("span", { class: "badge info" }, "formats side by side") : null,
      g.status === "decided" ? h("span", { class: "badge keep" }, "decided") : null),
    sameFolder.length ? h("div", { class: "notice" },
      h("b", {}, "Note: "),
      "this book is in several formats in the same folder, which is often intentional. ",
      h("span", { class: "sub" }, sameFolder.join(" · "))) : null,
    h("div", { class: "versions" }, versions),
    h("footer", {},
      single ? null : h("button", { class: "danger", onclick: () => act("/api/not-dupes", allShas, "Marked as different books.") }, "Not duplicates"),
      g.status === "decided" ? h("button", { class: "secondary", onclick: () => act("/api/undecide", allShas, "Decision cleared.") }, "Reset") : null,
      h("button", { onclick: save }, single ? "Mark as reviewed" : "Save choice")),
  );
  return card;
}

for (const b of $$("#dupe-status button")) {
  b.addEventListener("click", () => {
    dupes.status = b.dataset.status;
    $$("#dupe-status button").forEach(x => x.classList.toggle("on", x === b));
    loadDupes();
  });
}
$$("#dupe-kinds input").forEach(i => i.addEventListener("change", loadDupes));
$("#dupe-volume").addEventListener("change", loadDupes);

// ------------------------------------------------------------------ drives & scan

async function loadDrives() {
  const s = await loadSummary();
  const list = $("#drive-list");
  if (!s.volumes.length) { put(list, h("div", { class: "empty" }, "No drives yet. Scan a folder above.")); return; }
  put(list, ...s.volumes.map(v => h("div", { class: "drive" },
    h("h3", {}, v.name, h("span", { class: "badge " + (v.online ? "keep" : "muted") }, v.online ? "connected" : "not connected")),
    h("div", { class: "meta" }, `${plural(v.files - v.missing, "file")} · ${size(v.bytes)}` + (v.missing ? ` · ${v.missing} missing` : "")),
    h("div", { class: "meta" }, "Last scan: " + (v.last_scan_at ? new Date(v.last_scan_at).toLocaleString() : "never")),
    v.last_mount ? h("div", { class: "meta" }, "Mounted at: " + v.last_mount) : null,
    h("div", { class: "roots" }, v.roots.map(r => h("div", {},
      h("code", {}, "/" + r.root),
      h("button", { class: "secondary", disabled: !v.online || !r.folder, onclick: () => startScan(r.folder, v.name) }, "Rescan")))),
  )));
}

let polling = null;
async function startScan(folder, name) {
  try {
    await api("/api/scan", { folder, name });
    pollScan();
  } catch (e) { toast(e.message, true); }
}

function renderScan(st) {
  const box = $("#scan-status");
  box.hidden = false;
  $("#scan-btn").disabled = !!st.running;
  if (st.running) {
    box.className = "scan-status";
    const c = st.counts || {};
    put(box, 
      h("b", {}, `Scanning ${st.folder} … ${st.processed} files`),
      h("div", {}, `new ${c.added || 0} · changed ${c.updated || 0} · unchanged ${c.unchanged || 0} · errors ${c.error || 0}`),
      h("ul", {}, (st.recent || []).slice(-6).map(([ev, rel]) => h("li", {}, `${ev}: ${rel}`))));
  } else if (st.error) {
    box.className = "scan-status err";
    put(box, h("b", {}, "Scan failed: "), st.error);
  } else if (st.result) {
    const r = st.result;
    box.className = "scan-status ok";
    put(box, 
      h("b", {}, `Scan of “${r.volume}” finished.`),
      h("div", {}, `added ${r.added} · updated ${r.updated} · moved ${r.moved} · missing ${r.missing} · unchanged ${r.unchanged} · errors ${r.errors.length}`),
      r.errors.length ? h("ul", {}, r.errors.slice(0, 10).map(([p, e]) => h("li", {}, `${p}: ${e}`))) : null);
  } else {
    box.hidden = true;
  }
}

async function pollScan() {
  clearTimeout(polling);
  const st = await api("/api/scan");
  renderScan(st);
  if (st.running) polling = setTimeout(pollScan, 700);
  else if (st.result) loadDrives();
}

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
$("#browse-btn").addEventListener("click", () => {
  $("#browser").showModal();
  browseTo($("#scan-folder").value.trim() || null);
});
$("#browser").addEventListener("close", () => {
  if ($("#browser").returnValue === "ok" && browsePath) $("#scan-folder").value = browsePath;
});

// ------------------------------------------------------------------ start

window.addEventListener("unhandledrejection", e => toast(e.reason?.message || String(e.reason), true));
loadSummary().then(() => {
  show(location.hash.slice(1) || (SUMMARY.files ? "library" : "drives"));
  api("/api/scan").then(st => { if (st.running) pollScan(); });
});
