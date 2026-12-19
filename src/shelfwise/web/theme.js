"use strict";
// Loaded in <head> so the chosen theme applies before the page is drawn (no flash).
// "auto" follows Windows/macOS; the choice is kept in this browser only.
(() => {
  let t = "auto";
  try { t = localStorage.getItem("shelfwise-theme") || "auto"; } catch (e) { /* storage off */ }
  if (t === "light" || t === "dark") document.documentElement.dataset.theme = t;
})();
