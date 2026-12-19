"use strict";
// Shelfwise UI. Plain JavaScript, no build step. All text from the catalog is
// inserted with textContent (never innerHTML) because it comes from files on disk.

const TOKEN = document.querySelector('meta[name="api-token"]').content;
// Bump together with API_LEVEL in server.py whenever the page needs new API data.
const API_LEVEL = 10;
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

const VIEWS = { library: loadLibrary, dupes: loadDupes, categories: loadCategories, lists: loadLists, consolidate: loadConsolidate, drives: loadDrives };
function show(view) {
  if (!VIEWS[view]) view = "library";
  for (const t of $$(".tab")) t.classList.toggle("on", t.dataset.view === view);
  for (const s of $$(".view")) s.hidden = s.id !== "view-" + view;
  if (location.hash !== "#" + view) history.replaceState(null, "", "#" + view);
  VIEWS[view]();
}
$$(".tab").forEach(t => t.addEventListener("click", () => show(t.dataset.view)));

// ------------------------------------------------------------------ categories (shared)

let CATS = [];  // [{path, books}]
async function loadCategoryList() {
  const d = await api("/api/categories");
  CATS = d.categories;
  put($("#category-names"), ...CATS.map(c => h("option", { value: c.path })));
  const sel = $("#lib-category");
  const cur = sel.value;
  put(sel, h("option", { value: "" }, "All categories"),
    h("option", { value: "__none__" }, `Uncategorized (${d.uncategorized})`),
    h("option", { value: "__review__" }, `To review (${d.review})`),
    ...CATS.filter(c => c.books || !c.path.includes("/")).map(c =>
      h("option", { value: c.path }, " ".repeat(c.path.split("/").length - 1) + c.path.split("/").pop() + (c.books ? ` (${c.books})` : ""))));
  sel.value = [...sel.options].some(o => o.value === cur) ? cur : "";
  return d;
}

const SOURCE_LABEL = {
  manual: "set by you", embedded: "from the file's subjects", online: "from online lookup",
  folder: "from the folder name", keyword: "from a keyword in the title",
};
function categoryCell(f) {
  if (!f.category) return h("span", { class: "sub" }, "—");
  const why = `${SOURCE_LABEL[f.category_source] || ""}${f.category_detail ? ": " + f.category_detail : ""}`;
  return h("span", { class: "cat src-" + f.category_source + (f.category_review ? " review" : ""),
    title: f.category_review ? `To review: ${why}` : why }, f.category);
}

// ------------------------------------------------------------------ library

const lib = { sort: "title", dir: "asc", offset: 0, limit: 100, selected: new Map() };  // id -> sha

async function loadLibrary() {
  if (!CATS.length) await loadCategoryList();
  const params = new URLSearchParams({
    q: $("#lib-q").value.trim(), volume: $("#lib-volume").value, format: $("#lib-format").value,
    category: $("#lib-category").value,
    copied: $("#lib-copied").value, missing: $("#lib-missing").checked ? "1" : "0", sort: lib.sort, dir: lib.dir,
    offset: lib.offset, limit: lib.limit,
  });
  const data = await api("/api/files?" + params);
  const tbody = $("#lib-table tbody");
  if (!data.items.length) {
    const msg = SUMMARY && SUMMARY.files === 0
      ? "The catalog is empty. Go to “Drives & scan” to scan your first folder."
      : "No files match.";
    put(tbody, h("tr", {}, h("td", { colspan: 9, class: "empty" }, msg)));
  } else {
    put(tbody, ...data.items.map(f => {
      const box = h("input", { type: "checkbox", checked: lib.selected.has(f.id), "aria-label": "Select" });
      box.addEventListener("click", e => e.stopPropagation());
      box.addEventListener("change", () => { box.checked ? lib.selected.set(f.id, f.sha256) : lib.selected.delete(f.id); renderBulk(); });
      return h("tr", { onclick: () => openDrawer(f.id), class: lib.selected.has(f.id) ? "selected" : null },
        h("td", { class: "pick" }, box),
        h("td", { title: f.filename },
          f.in_library ? h("span", { class: "in-lib", title: "Already copied to the library folder (" + new Date(f.in_library).toLocaleString() + ")" }, "✓") : null,
          f.title || f.filename),
        h("td", { title: f.authors || "" }, f.authors || h("span", { class: "sub" }, "—")),
        h("td", {}, categoryCell(f)),
        h("td", { class: "num" }, f.year || ""),
        h("td", {}, h("span", { class: "badge" }, f.format)),
        h("td", { class: "num" }, size(f.size)),
        h("td", { title: f.volume }, f.volume),
        h("td", { class: "num" }, f.copies > 1 ? h("span", { class: "badge warn" }, "×" + f.copies) : ""));
    }));
  }
  lib.pageIds = data.items.map(f => [f.id, f.sha256]);
  $("#lib-all").checked = data.items.length > 0 && data.items.every(f => lib.selected.has(f.id));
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
  renderBulk();
}

function renderBulk() {
  const n = lib.selected.size;
  $("#bulk").hidden = n === 0;
  $("#bulk-count").textContent = plural(n, "file") + " selected";
  if (n && !$("#bulk-list").options.length) fillListSelect();
}
$("#lib-all").addEventListener("change", e => {
  for (const [id, sha] of lib.pageIds || []) e.target.checked ? lib.selected.set(id, sha) : lib.selected.delete(id);
  loadLibrary();
});
async function bulk(path, body, msg) {
  try {
    await api(path, { file_ids: [...lib.selected.keys()], ...body });
    toast(msg);
    lib.selected.clear();
    await loadCategoryList();
    loadLibrary();
  } catch (e) { toast(e.message, true); }
}
$("#bulk-form").addEventListener("submit", e => {
  e.preventDefault();
  const category = $("#bulk-category").value.trim();
  if (!category) return toast("Type or pick a category.", true);
  bulk("/api/category/set", { category }, `Category set to ${category}.`);
});
$("#bulk-auto").addEventListener("click", () => bulk("/api/category/clear", {}, "Back to automatic suggestions."));
$("#bulk-none").addEventListener("click", () => { lib.selected.clear(); loadLibrary(); });
$("#bulk-filename").addEventListener("click", async () => {
  const n = lib.selected.size;
  if (!confirm(`Use the file name as the title of ${plural(n, "book")}? (and as the author, when the name has one, e.g. “Title - Author”). You can undo it per book in its details.`)) return;
  try {
    const r = await api("/api/book/use-filename", { file_ids: [...lib.selected.keys()] });
    toast(`${plural(r.changed, "book")} now use their file name` + (r.skipped ? `; ${r.skipped} skipped (no usable name).` : "."));
    lib.selected.clear(); loadLibrary();
  } catch (e) { toast(e.message, true); }
});
$("#bulk-author").addEventListener("click", () => {
  const a = prompt(`Author for ${plural(lib.selected.size, "book")} (several: separate with ;). Leave empty to forget authors you set before.`);
  if (a === null) return;
  bulk("/api/book/info", { authors: a }, a.trim() ? `Author set to ${a.trim()}.` : "Back to the files' own authors.");
});

const reloadLibrary = () => { lib.offset = 0; loadLibrary(); };
$("#lib-q").addEventListener("input", debounce(reloadLibrary, 250));
for (const id of ["#lib-volume", "#lib-format", "#lib-copied", "#lib-missing", "#lib-category"]) $(id).addEventListener("change", reloadLibrary);
for (const th of $$("#lib-table th[data-sort]")) {
  th.addEventListener("click", () => {
    if (lib.sort === th.dataset.sort) lib.dir = lib.dir === "asc" ? "desc" : "asc";
    else { lib.sort = th.dataset.sort; lib.dir = ["size", "year"].includes(lib.sort) ? "desc" : "asc"; }
    reloadLibrary();
  });
}
function showCategoryInLibrary(path) {
  $("#lib-q").value = "";
  show("library");
  loadCategoryList().then(() => { $("#lib-category").value = path; reloadLibrary(); });
}

// ------------------------------------------------------------------ reading lists
// Lists are stored apart from the catalog; nothing here changes books or files.

const lists = { all: [], current: null, shareTimer: null };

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

function askListName(text, value = "") {
  const name = prompt(text, value);
  return name === null ? null : name.trim();
}

async function addToList(target, body, what) {
  try {
    let l;
    if (target === "__new__") {
      const name = askListName("Name of the new list:");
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
  const l = await addToList($("#bulk-list").value, { file_ids: [...lib.selected.keys()] }, "Added");
  if (l) { lib.selected.clear(); loadLibrary(); }
});
$("#lib-to-list").addEventListener("click", async () => {
  const f = libraryFilter();
  const desc = [f.q && `“${f.q}”`, f.category && $("#lib-category").selectedOptions[0].textContent.trim(), f.volume, f.format].filter(Boolean).join(", ");
  const name = askListName("Save every book that matches the search and filters as a new list. Name:", desc);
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
  renderShare(d.share);
}

async function loadList() {
  const l = await api("/api/lists/" + encodeURIComponent(lists.current));
  $("#list-name").textContent = l.name;
  $("#list-count").textContent = plural(l.books, "book");
  $("#list-download").href = `/export/list/${encodeURIComponent(l.id)}.html`;
  put($("#list-books"), l.items.length ? l.items.map(b => h("tr", {},
      h("td", { title: b.title }, b.title),
      h("td", { title: b.authors }, b.authors || h("span", { class: "sub" }, "—")),
      h("td", {}, b.category || h("span", { class: "sub" }, "—")),
      h("td", { class: "num" }, b.year || ""),
      h("td", {}, h("span", { class: "badge" }, b.format)),
      h("td", {}, h("button", { class: "link danger-link", title: "Remove from this list (the book stays in the catalog)",
        onclick: () => listAction("/api/lists/remove", { shas: [b.sha256] }, "Removed from the list.") }, "Remove"))))
    : h("tr", {}, h("td", { colspan: 6, class: "empty" }, "This list is empty. Add books from the Library.")));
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
$("#list-rename").addEventListener("click", () => {
  const name = askListName("New name:", $("#list-name").textContent);
  if (name) listAction("/api/lists/rename", { name }, "List renamed.");
});
$("#list-delete").addEventListener("click", () => {
  if (confirm(`Delete the list “${$("#list-name").textContent}”? Only the list goes; the books stay in the catalog.`))
    listAction("/api/lists/delete", {}, "List deleted.");
});

function renderShare(st) {
  clearInterval(lists.shareTimer);
  const on = st && st.running;
  $("#share-out").hidden = !on;
  $("#share-start").textContent = on ? "Show QR code for this list" : "Send to phone (QR code)";
  if (!on) return;
  $("#share-qr").src = st.qr || "";
  $("#share-qr").hidden = !st.qr;
  $("#share-url").textContent = st.url;
  const others = (st.addresses || []).filter(u => u !== st.url);
  $("#share-other").textContent = others.length ? "If that does not open, try: " + others.join("  ·  ") : "";
  let left = st.expires_in;
  const tick = () => {
    if (left <= 0) { clearInterval(lists.shareTimer); $("#share-out").hidden = true; $("#share-start").textContent = "Send to phone (QR code)"; return; }
    $("#share-left").textContent = `Stops by itself in ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
    left--;
  };
  tick();
  lists.shareTimer = setInterval(tick, 1000);
}
$("#share-start").addEventListener("click", async () => {
  try { renderShare(await api("/api/share/start", { id: lists.current })); }
  catch (e) { toast(e.message, true); }
});
$("#share-stop").addEventListener("click", async () => {
  try { renderShare(await api("/api/share/stop", {})); toast("Stopped sharing with the phone."); }
  catch (e) { toast(e.message, true); }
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
  const authors = h("input", { value: f.authors || "", placeholder: "Authors (several: separate with ;)", "aria-label": "Authors" });
  const g = f.filename_guess || {};
  const save = async (path, body, msg) => {
    try { await api(path, { shas: [f.sha256], ...body }); toast(msg); refresh(); }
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

async function openDrawer(id) {
  const f = await api("/api/files/" + id);
  const rows = [
    ["Authors", f.authors], ["Year", f.year], ["Publisher", f.publisher], ["ISBN", f.isbn],
    ["Language", f.language], ["Pages", f.pages], ["Format", f.format], ["Size", size(f.size)],
    ["Subjects", f.subjects], ["Online subjects", (f.online_subjects || []).join("; ")],
    ["Drive", f.volume], ["Path", f.rel_path], ["Full path", f.full_path],
    ["Metadata", META_LABEL[f.meta_source] || "none found"],
    ["Read error", f.meta_error], ["SHA-256", f.sha256], ["First seen", f.first_seen], ["Last seen", f.last_seen],
    ["Status", f.missing ? "missing on last scan" : null],
  ].filter(([, v]) => v !== null && v !== undefined && v !== "");
  const catInput = h("input", { list: "category-names", value: f.category || "", placeholder: "e.g. Development/Java" });
  const saveCat = async (path, body, msg) => {
    try { await api(path, { shas: [f.sha256], ...body }); toast(msg); await loadCategoryList(); openDrawer(id); if (!$("#view-library").hidden) loadLibrary(); }
    catch (e) { toast(e.message, true); }
  };
  put($("#drawer-body"),
    h("h2", {}, f.title || f.filename),
    bookInfoBox(f, () => { openDrawer(id); if (!$("#view-library").hidden) loadLibrary(); }),
    h("div", { class: "actions" },
      h("button", { onclick: () => openFile(f.id, false) }, "Open"),
      h("button", { class: "secondary", onclick: () => openFile(f.id, true) }, "Show in folder")),
    h("div", { class: "cat-box" },
      h("div", {}, h("b", {}, "Category: "), f.category || "none",
        f.category_review ? h("span", { class: "badge review-badge" }, "to review") : null,
        f.category ? h("span", { class: "sub" }, ` · ${SOURCE_LABEL[f.category_source]}${f.category_detail ? " (" + f.category_detail + ")" : ""}`) : null),
      f.online_match ? h("div", { class: "sub" }, "Online lookup found: ", onlineMatchText(f.online_match)) : null,
      f.online_status && f.online_status !== "found" ? h("div", { class: "sub" },
        f.online_status === "not_found" ? "Online lookup: not found."
          : "Online lookup failed last time" + (f.online_error ? `: ${f.online_error}` : ".")) : null,
      h("div", { class: "row" }, h("button", { type: "button", class: "link", onclick: () => lookupOne(f) },
        f.online_status ? "Look up online again" : "Look up online")),
      f.category_review ? h("div", { class: "row" },
        h("button", { type: "button", onclick: () => saveCat("/api/review/accept", {}, "Category accepted.") }, "Accept"),
        h("button", { type: "button", class: "secondary", onclick: () => saveCat("/api/review/reject", {}, "Suggestion rejected.") }, "Reject")) : null,
      h("form", { class: "row", onsubmit: e => { e.preventDefault(); const c = catInput.value.trim(); if (c) saveCat("/api/category/set", { category: c }, "Category saved."); } },
        catInput, h("button", {}, "Set"),
        f.category_source === "manual" ? h("button", { type: "button", class: "secondary", onclick: () => saveCat("/api/category/clear", {}, "Back to automatic.") }, "Use automatic") : null)),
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
  ["Metadata", v => META_SHORT[v.best.meta_source] || "none"],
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

// ------------------------------------------------------------------ categories view

async function loadCategories() {
  const d = await loadCategoryList();
  const src = d.by_source;
  put($("#cat-summary"),
    h("div", { class: "kpis" },
      kpi(d.books, "books"),
      kpi(d.books - d.uncategorized, "categorized"),
      kpi(d.uncategorized, "uncategorized", () => showCategoryInLibrary("__none__")),
      kpi(src.manual || 0, "set by you"),
      kpi(d.review, "to review", () => $("#review-panel").scrollIntoView({ behavior: "smooth" }))),
    h("div", { class: "sub" }, "Automatic: " + [
      ["embedded", "from file subjects"], ["online", "online"], ["folder", "folder names"], ["keyword", "title keywords"],
    ].map(([k, l]) => `${src[k] || 0} ${l}`).join(" · ")));
  const lk = d.lookup;
  LOOKUP_PENDING = lk.pending;
  updateLookupButton();
  $("#lookup-done").textContent = Object.keys(lk.done).length
    ? "Already looked up: " + Object.entries(lk.done).map(([k, v]) => `${v} ${k.replace("_", " ")}`).join(" · ")
    : "";
  $("#google-key-state").textContent = {
    env: "Google Books: on (key from SHELFWISE_GOOGLE_API_KEY)",
    settings: "Google Books: on (key saved)",
  }[lk.google_key] || "Google Books: off (optional API key)";
  $("#google-key-clear").hidden = lk.google_key !== "settings";
  $("#google-key-form").hidden = lk.google_key === "env";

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
  loadRules();
  loadReview();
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
  $("#review-all").checked = REVIEW.length > 0 && reviewSel.size === REVIEW.length;
  put($("#review-list"), ...REVIEW.map(i => {
    return h("tr", {},
      h("td", {}, h("input", { type: "checkbox", checked: reviewSel.has(i.sha256),
        onchange: e => { e.target.checked ? reviewSel.add(i.sha256) : reviewSel.delete(i.sha256); $("#review-all").checked = reviewSel.size === REVIEW.length; } })),
      h("td", {}, h("button", { class: "link", onclick: () => openDrawer(i.id) }, i.title || i.filename),
        i.authors ? h("div", { class: "sub" }, i.authors) : null),
      h("td", {}, h("span", { class: "cat" }, i.category)),
      h("td", { class: "sub" }, `${SOURCE_LABEL[i.source] || i.source}${i.detail ? ": " + i.detail : ""}`),
      h("td", { class: "sub" }, i.online ? onlineMatchText(i.online) : "—"),
      h("td", { class: "review-actions" },
        h("button", { onclick: () => reviewAction("/api/review/accept", [i.sha256], "Accepted.") }, "Accept"),
        h("button", { class: "secondary", onclick: () => reviewAction("/api/review/reject", [i.sha256], "Rejected.") }, "Reject")));
  }));
}
async function reviewAction(path, shas, msg, extra = {}) {
  if (!shas.length) return toast("Select at least one book.", true);
  try {
    await api(path, { shas, ...extra });
    shas.forEach(s => reviewSel.delete(s));
    toast(msg); CATS = []; loadCategories();
  } catch (e) { toast(e.message, true); }
}
$("#review-all").addEventListener("change", e => {
  reviewSel.clear();
  if (e.target.checked) REVIEW.forEach(i => reviewSel.add(i.sha256));
  $$("#review-list input[type=checkbox]").forEach(c => (c.checked = e.target.checked));
});
$("#review-accept").addEventListener("click", () => reviewAction("/api/review/accept", [...reviewSel], "Accepted."));
$("#review-reject").addEventListener("click", () => reviewAction("/api/review/reject", [...reviewSel], "Rejected; the next best suggestion, if any, is shown."));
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
  try { await api(path, body); toast(msg); CATS = []; loadCategories(); }
  catch (e) { toast(e.message, true); }
}
function renameCategory(path) {
  const name = prompt(`Rename “${path}” to:`, path);
  if (name && name.trim() !== path) catAction("/api/categories/rename", { old: path, new: name.trim() }, "Category renamed.");
}
function removeCategory(path, books) {
  const msg = `Remove “${path}”, its sub-categories and their keyword rules?` + (books ? ` ${books} book(s) will become uncategorized.` : "");
  if (confirm(msg)) catAction("/api/categories/remove", { path }, "Category removed.");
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
    h("td", {}, h("select", { class: "weight w" + r.priority, onchange: e => saveRule(r, { priority: +e.target.value }) },
      [[1, "specific"], [0, "normal"], [-1, "generic"]].map(([v, l]) => h("option", { value: v, selected: v === r.priority }, l)))),
    h("td", {}, h("button", { class: "link", title: "Edit the words that cancel this rule",
      onclick: () => { const u = prompt(`Words that cancel “${r.keyword}” (comma separated):`, (r.unless || "").replace(/; /g, ", ")); if (u !== null) saveRule(r, { unless: u }); } },
      r.unless ? r.unless.replace(/; /g, ", ") : "add")),
    h("td", { class: "num" }, h("button", { class: "link danger-link", onclick: () => catAction("/api/rules/remove", { id: r.id }, "Rule removed.") }, "remove")))),
    rows.length > 400 ? h("tr", {}, h("td", { colspan: 5, class: "sub" }, `… ${rows.length - 400} more, use the filter`)) : null);
  $("#rule-count").textContent = plural(RULES.length, "rule");
}
function saveRule(r, change) {
  catAction("/api/rules/add", { keyword: r.keyword, category: r.category, priority: r.priority, unless: r.unless || "", ...change },
    "Rule saved. Run “Suggest categories” with “Recalculate” to apply it.");
}
$("#rule-filter").addEventListener("input", debounce(renderRules, 150));
$("#rule-add").addEventListener("submit", e => {
  e.preventDefault();
  const keyword = $("#rule-keyword").value.trim(), category = $("#rule-category").value.trim();
  if (!keyword || !category) return toast("Fill in the keyword and the category.", true);
  catAction("/api/rules/add", { keyword, category, priority: +$("#rule-weight").value, unless: $("#rule-unless").value },
    "Rule added. Run “Suggest categories” to apply it.");
  $("#rule-keyword").value = ""; $("#rule-unless").value = "";
});
$("#rule-reset").addEventListener("click", () => {
  if (confirm("Replace all keyword rules with the defaults? Your own rules will be removed.")) catAction("/api/rules/reset", {}, "Rules reset.");
});
$("#categorize-btn").addEventListener("click", () => startJob("/api/categorize", { recompute: $("#categorize-recompute").checked }));
$("#google-key-form").addEventListener("submit", ev => {
  ev.preventDefault();
  const key = $("#google-key-input").value.trim();
  if (!key) return;
  $("#google-key-input").value = "";
  catAction("/api/settings/google-key", { key }, "Google API key saved.");
});
$("#google-key-clear").addEventListener("click", () => catAction("/api/settings/google-key", { key: "" }, "Google API key removed."));
let LOOKUP_PENDING = null;
const lookupChoice = () => ({ scope: $("input[name=lookup-scope]:checked").value, again: $("#lookup-again").value });
function updateLookupButton() {
  if (!LOOKUP_PENDING) return;
  const { scope, again } = lookupChoice();
  const n = LOOKUP_PENDING[scope][again];
  $("#lookup-btn").textContent = n ? `Look up ${plural(n, "book")} online` : "Nothing to look up";
  $("#lookup-btn").dataset.count = n;
}
$$("input[name=lookup-scope]").forEach(i => i.addEventListener("change", updateLookupButton));
$("#lookup-again").addEventListener("change", updateLookupButton);
function confirmLookup(n) {
  return n <= 100 || confirm(`Look up ${n} books online? It takes about ${Math.ceil(n * 0.6 / 60)} minute(s); you can keep using the app.`);
}
$("#lookup-btn").addEventListener("click", () => {
  const n = +($("#lookup-btn").dataset.count || 0);
  if (!n) return toast("Nothing to look up with this choice. Pick “ask again for…” to repeat books already looked up.", true);
  if (confirmLookup(n)) startJob("/api/lookup", lookupChoice());
});
let LOOKUP_DRAWER = null;  // file id whose drawer reopens when its lookup ends
async function lookupOne(f) {
  LOOKUP_DRAWER = f.id;
  await startJob("/api/lookup", { file_ids: [f.id] });
  toast("Looking up this book online…");
}
$("#bulk-lookup").addEventListener("click", () => {
  const ids = [...lib.selected.keys()];
  if (!ids.length || !confirmLookup(ids.length)) return;
  lib.selected.clear();
  startJob("/api/lookup", { file_ids: ids });
  toast(`Looking up ${plural(ids.length, "book")} online; follow the progress in Categories.`);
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
    v.last_mount ? h("div", { class: "meta" }, "Mounted at: " + v.last_mount) : null,
    h("div", { class: "roots" }, v.roots.map(r => h("div", {},
      h("code", {}, "/" + r.root),
      h("button", { class: "secondary", disabled: !v.online || !r.folder, onclick: () => startScan(r.folder, v.name) }, "Rescan")))),
    h("div", { class: "drive-actions" },
      h("button", { class: "link", onclick: () => renameDrive(v) }, "Rename"),
      h("button", { class: "link danger-link", onclick: () => removeDrive(v) }, "Remove from catalog")),
  )));
}

async function renameDrive(v) {
  const name = prompt(`New name for the drive “${v.name}” (no rescan needed):`, v.name);
  if (name === null || name.trim() === v.name) return;
  try {
    const r = await api("/api/volumes/rename", { name: v.name, new_name: name });
    toast(`Drive renamed to “${r.name}”.`);
    loadDrives();
  } catch (e) { toast(e.message, true); }
}

async function removeDrive(v) {
  if (!confirm(`Remove the drive “${v.name}” and its ${plural(v.files, "file record")} from the catalog?\n\n` +
    "Your ebook files are not touched, and a copy of the catalog is saved first. Categories, duplicate choices and lists are kept, " +
    "and the books come back if you scan the drive again.")) return;
  try {
    const r = await api("/api/volumes/remove", { name: v.name });
    toast(`Removed “${r.name}” (${plural(r.files, "file record")}).`);
    lib.selected.clear();
    loadDrives();
  } catch (e) { toast(e.message, true); }
}


// ------------------------------------------------------------------ consolidate (rename + copy to the library)

const ACTION_LABEL = { copy: "Copy", rename: "Rename", adopt: "Check", unavailable: "Not reachable", present: "Already there" };
const con = { loaded: false, plan: null, filter: "todo", report: null, lastInput: null };

async function fillScope() {
  const sel = $("#plan-scope");
  const cur = con.scopeWanted || sel.value;
  con.scopeWanted = null;
  const [ls, cs] = await Promise.all([api("/api/lists"), loadCategoryList()]);
  const group = (label, opts) => opts.length ? h("optgroup", { label }, ...opts) : null;
  put(sel,
    h("option", { value: "all" }, "All books"),
    con.selection && con.selection.length ? h("option", { value: "selection" }, `Selected in the Library (${plural(con.selection.length, "file")})`) : null,
    group("Lists", ls.lists.map(l => h("option", { value: "list:" + l.id }, `${l.name} (${plural(l.books, "book")})`))),
    group("Categories", [h("option", { value: "category:__none__" }, `Uncategorized (${cs.uncategorized})`),
      ...CATS.filter(c => c.books).map(c => h("option", { value: "category:" + c.path }, `${c.path} (${c.books})`))]),
    group("Drives", (SUMMARY ? SUMMARY.volumes : []).map(v => h("option", { value: "drive:" + v.name }, v.name))));
  sel.value = [...sel.options].some(o => o.value === cur) ? cur : "all";
}

function planScope() {
  const v = $("#plan-scope").value;
  if (v === "all") return { kind: "all" };
  if (v === "selection") return { kind: "selection", file_ids: con.selection || [] };
  const i = v.indexOf(":");
  return { kind: v.slice(0, i), value: v.slice(i + 1) };
}

$("#plan-scope").addEventListener("change", () => { $("#plan-out").hidden = true; con.plan = null; previewTemplates(); });

$("#bulk-consolidate").addEventListener("click", () => {
  con.selection = [...lib.selected.keys()];
  con.scopeWanted = "selection";
  con.autoPlan = true;  // preview the selection straight away
  $("#plan-out").hidden = true;
  show("consolidate");
});

async function loadConsolidate() {
  const scopeReady = fillScope().then(previewTemplates);
  if (!con.loaded) {
    const d = await api("/api/organize");
    $("#tpl-folder").value = d.folder_template;
    $("#tpl-name").value = d.name_template;
    setStyle(d.style);
    con.defaults = d.defaults;
    con.plainStyle = d.plain_style;
    renderPresets(d.presets);
    if (d.dest && !$("#plan-dest").value) $("#plan-dest").value = d.dest;
    put($("#tpl-fields"), ...Object.entries(d.fields).map(([k, help]) =>
      h("button", { type: "button", title: help, onclick: () => insertField(k) }, `{${k}}`)));
    con.loaded = true;
  }
  previewTemplates();
  if ($("#plan-dest").value.trim()) loadReport();
  if (con.autoPlan) {
    con.autoPlan = false;
    await scopeReady;
    $("#plan-form").scrollIntoView({ behavior: "smooth", block: "start" });
    if ($("#plan-dest").value.trim()) {
      await makePlan();
      $("#plan-out").scrollIntoView({ behavior: "smooth", block: "start" });
    } else {
      $("#plan-dest").focus();
      toast("Choose the library folder, then press Preview to see the selected books.");
    }
  }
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
}

function currentPreset() { return (con.presets || []).find(p => presetKey(p) === $("#tpl-preset").value); }

$("#tpl-preset").addEventListener("change", () => {
  const p = currentPreset();
  $("#preset-delete").hidden = !p || p.builtin;
  if (!p) return;
  $("#tpl-folder").value = p.folder;
  $("#tpl-name").value = p.name_template;
  setStyle(p.style);
  previewTemplates();
});

$("#preset-save").addEventListener("click", async () => {
  const p = currentPreset();
  const name = prompt("Name for this preset (templates and style):", p && !p.builtin ? p.name : "");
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
  if (!p || p.builtin || !confirm(`Delete the preset “${p.name}”?`)) return;
  try {
    renderPresets((await api("/api/organize/presets/delete", { name: p.name })).presets);
    toast("Preset deleted.");
  } catch (err) { toast(err.message, true); }
});

async function previewTemplates() {
  const scope = planScope();
  const params = new URLSearchParams({ folder: $("#tpl-folder").value, name: $("#tpl-name").value,
    limit: scope.kind === "all" ? 8 : 50, style: JSON.stringify(getStyle()) });
  if (scope.kind !== "all") params.set("scope", JSON.stringify(scope));
  try {
    const d = await api("/api/organize/preview?" + params);
    $("#tpl-error").hidden = true;
    $("#tpl-examples-head").textContent = d.scope
      ? `${d.scope[0].toUpperCase() + d.scope.slice(1)}: ${plural(d.books, "book")}` + (d.books > d.examples.length ? `, first ${d.examples.length} shown` : "")
      : "Examples";
    put($("#tpl-examples"), ...d.examples.map(r => h("tr", {}, h("td", { class: "sub", title: r.current }, r.current), h("td", { title: r.new }, r.new))));
    if (!d.examples.length) put($("#tpl-examples"), h("tr", {}, h("td", { colspan: 2, class: "sub" }, "Scan some books first.")));
  } catch (e) {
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

$("#plan-form").addEventListener("submit", async e => {
  e.preventDefault();
  await makePlan();
});

async function makePlan() {
  const btn = $("#plan-btn");
  btn.disabled = true;
  btn.textContent = "Preparing…";
  try {
    await saveTemplates(true);
    con.planScope = planScope();
    con.plan = await api("/api/organize/plan", { dest: $("#plan-dest").value.trim(), skip_undecided: $("#plan-skip").checked, scope: con.planScope });
    $("#plan-dest").value = con.plan.summary.dest;
    renderPlan();
    loadReport();
  } catch (err) { toast(err.message, true); }
  finally { btn.disabled = false; btn.textContent = "Preview"; }
}

function renderPlan() {
  const { summary: s, items } = con.plan;
  $("#plan-out").hidden = false;
  const todo = s.copy + s.rename + s.adopt;
  const kpi = (n, label, cls) => h("div", { class: "kpi" + (cls ? " " + cls : "") }, h("b", {}, n), h("span", {}, label));
  put($("#plan-kpis"),
    kpi(s.books, s.scope ? `books in ${s.scope}` : "books in the library"),
    kpi(s.copy + s.adopt, "to copy"),
    kpi(s.rename, "to rename in the library"),
    kpi(s.present, "already there"),
    s.unavailable ? kpi(s.unavailable, "not reachable now", "bad") : null,
    kpi(size(s.bytes_to_copy), "size to copy"),
    kpi(s.free_bytes == null ? "?" : size(s.free_bytes), "free on the disk", s.enough_space ? "" : "bad"));
  const notes = [];
  if (!s.library) notes.push(["", "This folder is not a library yet: it is created on the first run."]);
  if (!s.enough_space) notes.push(["bad", "Not enough free space for this run."]);
  if (s.skipped_discarded) notes.push(["", `${plural(s.skipped_discarded, "version")} you marked to discard ${s.skipped_discarded === 1 ? "is" : "are"} left out.`]);
  if (s.skipped_undecided) notes.push(["warn", `${plural(s.skipped_undecided, "version")} in undecided duplicate groups ${s.skipped_undecided === 1 ? "is" : "are"} left out.`]);
  else if (s.undecided) notes.push(["warn", `${plural(s.undecided, "book")} ${s.undecided === 1 ? "is" : "are"} in duplicate groups you have not decided: every version is copied. Decide them in Duplicates, or tick “Leave out…”.`]);
  if (s.review) notes.push(["warn", `${plural(s.review, "book")} use${s.review === 1 ? "s" : ""} a category still waiting for review (Categories → To review).`]);
  if (s.unavailable) notes.push(["warn", `${plural(s.unavailable, "book")} cannot be read now because ${s.unavailable === 1 ? "its drive is" : "their drives are"} not connected; run again later to add ${s.unavailable === 1 ? "it" : "them"}.`]);
  if (s.renamed_for_conflict) notes.push(["", `${plural(s.renamed_for_conflict, "name")} got a number because another book or file had the same name.`]);
  if (s.extras) notes.push(["", `${plural(s.extras, "file")} in the library ${s.extras === 1 ? "is" : "are"} no longer wanted (discarded since). ${s.extras === 1 ? "It is" : "They are"} left there.`]);
  put($("#plan-notes"), ...notes.map(([cls, t]) => h("li", { class: cls }, t)));

  const counts = { todo, copy: s.copy + s.adopt, rename: s.rename, unavailable: s.unavailable, present: s.present, all: items.length };
  const labels = { todo: "To do", copy: "Copy", rename: "Rename", unavailable: "Not reachable", present: "Already there", all: "All" };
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
    h("td", { class: "path", title: i.target }, i.target),
    h("td", { class: "num" }, size(i.size)),
    h("td", { class: "sub", title: i.notes.join("; ") }, [
      i.undecided ? "undecided duplicate" : null, i.review ? "category to review" : null, ...i.notes].filter(Boolean).join("; ")))));
  if (!rows.length) put($("#plan-list"), h("tr", {}, h("td", { colspan: 5, class: "sub" }, todo ? "Nothing here." : "Nothing to do: the library is up to date.")));
  $("#plan-run").disabled = !todo || !s.enough_space;
  $("#plan-run").textContent = todo ? `Start copying (${todo})` : "Nothing to do";
}

$("#plan-run").addEventListener("click", () => {
  const s = con.plan.summary;
  const msg = `Copy ${plural(s.copy + s.adopt, "book")}${s.scope ? " of " + s.scope : ""} (${size(s.bytes_to_copy)})` + (s.rename ? ` and rename ${s.rename} inside the library` : "") +
    ` into ${s.dest}?\n\nYour original files are not touched. You can stop the app at any time and run again to resume.`;
  if (confirm(msg)) startJob("/api/consolidate", { dest: s.dest, skip_undecided: $("#plan-skip").checked, scope: con.planScope });
});

async function loadReport() {
  const dest = $("#plan-dest").value.trim();
  if (!dest) return;
  try {
    con.report = await api("/api/consolidate/report?" + new URLSearchParams({ dest }));
  } catch (e) { $("#report-panel").hidden = true; return; }
  const r = con.report;
  $("#report-panel").hidden = !r.library;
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
  const undoable = r.history.find(x => !x.undone_at);
  put($("#run-list"), ...r.history.map(x => h("tr", {},
    h("td", {}, x.id), h("td", {}, (x.started_at || "").replace("T", " ").slice(0, 16)),
    h("td", { class: "sub", title: `${x.folder_template} | ${x.name_template} | ${x.style}` }, `${x.folder_template || "(root)"} / ${x.name_template}` + (x.style && x.style !== "as written" ? ` · ${x.style}` : "")),
    h("td", { class: "num" }, x.copied), h("td", { class: "num" }, x.renamed), h("td", { class: "num" }, x.failed),
    h("td", {}, x.undone_at ? h("span", { class: "badge muted" }, "undone")
      : x === undoable ? h("button", { class: "danger job-btn", title: "Remove the copies this run made from the library and put renamed books back", onclick: () => undoRun(x) }, "Undo") : ""))));
}

function undoRun(run) {
  const msg = `Undo run ${run.id}? The ${run.copied} file(s) it copied into the library are removed (only if unchanged) and books it renamed get their old names back.\n\nFiles outside the library are not touched.`;
  if (confirm(msg)) startJob("/api/consolidate/undo", { dest: con.report.dest, run_id: run.id });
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
async function startJob(path, body) {
  try {
    await api(path, body);
    JOB_STARTED_HERE = true;
    pollJob();
  } catch (e) { toast(e.message, true); }
}
const startScan = (folder, name) => startJob("/api/scan", { folder, name });

function jobLines(st) {
  const c = st.counts || {};
  const r = st.result || {};
  if (st.kind === "scan") {
    if (st.running) return [`Scanning … ${st.processed} files`, `new ${c.added || 0} · changed ${c.updated || 0} · unchanged ${(c.unchanged || 0) + (c.refreshed || 0)} · errors ${c.error || 0}`];
    return [`Scan of “${r.volume}” finished.`, `added ${r.added} · updated ${r.updated} · moved ${r.moved} · missing ${r.missing} · unchanged ${r.unchanged} · errors ${r.errors.length}`];
  }
  if (st.kind === "lookup") {
    if (st.running) return [`Looking up online … ${st.processed} books`, `found ${c.found || 0} · not found ${c.not_found || 0} · errors ${c.error || 0}`];
    return ["Online lookup finished" + (r.sources ? ` (${r.sources.join(", ")}).` : "."),
      `looked up ${r.looked_up} · found ${r.found} · not found ${r.not_found} · errors ${r.errors} · ${r.filled} empty fields filled`,
      ...(r.skipped || []).map(s => `Skipped for the rest of the run: ${s}`),
      ...(r.stopped ? [`Stopped: ${r.stopped}`] : [])];
  }
  if (st.kind === "categorize") {
    if (st.running) return ["Categorizing …"];
    return ["Categorizing finished.", `from file subjects ${r.embedded} · online ${r.online} · folders ${r.folder} · title keywords ${r.keyword} · kept ${r.kept} · set by you ${r.manual} · uncategorized ${r.uncategorized}`,
      ...(r.review ? [`${r.review} of them are guesses waiting in “To review”.`] : [])];
  }
  if (st.kind === "consolidate") {
    if (st.running) return [`Copying to the library … ${st.processed} books`, `copied ${c.copied || 0} · renamed ${c.renamed || 0} · already there ${(c.present || 0) + (c.adopted || 0)} · not reachable ${c.unavailable || 0} · errors ${c.error || 0}`];
    return [`Run ${r.run_id} finished.`, `copied and verified ${r.copied} · renamed ${r.renamed} · already there ${r.present + r.adopted} · not reachable ${r.unavailable} · failed ${r.failed}`,
      `${plural(r.deletable, "file")} on other drives (${size(r.deletable_bytes)}) now ${r.deletable === 1 ? "has" : "have"} a verified copy in the library: see the list below (also saved as ${r.report_file}).`,
      ...(r.errors || []).slice(0, 10).map(([p, e]) => `Failed: ${p}: ${e}`)];
  }
  if (st.kind === "undo") {
    if (st.running) return [`Undoing … ${st.processed} files`];
    return [`Run ${r.run_id} undone.`, `removed ${r.removed} copies · restored ${r.restored} names · left ${r.skipped}`,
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
  for (const b of $$(".job-btn")) b.disabled = !!st.running;
}

async function stopJob() {
  try { await api("/api/job/stop", { wait: 0 }); pollJob(); }
  catch (e) { toast(e.message, true); }
}

async function pollJob() {
  clearTimeout(polling);
  const st = await api("/api/job");
  renderJob(st);
  if (st.running) polling = setTimeout(pollJob, 700);
  else if (st.result) {
    await loadSummary();
    if (!$("#view-drives").hidden) loadDrives();
    if (!$("#view-categories").hidden) loadCategories();
    if ((st.kind === "consolidate" || st.kind === "undo") && JOB_STARTED_HERE && !$("#view-consolidate").hidden) {
      JOB_STARTED_HERE = false;
      makePlan();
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
  if ($("#browser").returnValue === "ok" && browsePath && browseInput) browseInput.value = browsePath;
});

// ------------------------------------------------------------------ start

window.addEventListener("unhandledrejection", e => toast(e.reason?.message || String(e.reason), true));
loadSummary().then(() => {
  show(location.hash.slice(1) || (SUMMARY.files ? "library" : "drives"));
  api("/api/job").then(st => { if (st.running) pollJob(); });
});


// ------------------------------------------------------------------ quit

$("#quit").addEventListener("click", async () => {
  const job = await api("/api/job").catch(() => ({}));
  const msg = job.running
    ? `${job.label[0].toUpperCase() + job.label.slice(1)} is still running. Stop it and quit Shelfwise?\n\nEverything done so far is kept; run it again later to finish.`
    : "Stop Shelfwise? Open it again from its shortcut (or `shelfwise ui`) when you need it.";
  if (!confirm(msg)) return;
  if (job.running) toast(`Stopping ${job.label} …`);
  try {
    await api("/api/quit", { force: !!job.running });
  } catch (err) { toast(err.message, true); return; }
  document.body.replaceChildren(h("div", { class: "stopped" },
    h("h1", {}, "Shelfwise stopped"),
    h("p", {}, "You can close this tab. Your catalog is saved.")));
});
