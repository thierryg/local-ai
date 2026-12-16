/* local-ai admin console: progressive enhancement only (every action works without JS).
 * - Forms with data-confirm open an accessible <dialog>; on confirm the form is submitted
 *   with confirmed=1 (the server otherwise renders its own confirmation page).
 * - Buttons with data-copy="<element id>" copy that element's text to the clipboard.
 * - Elements with data-poll="<url>" are refreshed with htmx every N seconds, N chosen in a
 *   <select data-poll-interval> (off/2/5/15 s, remembered in localStorage); polling pauses
 *   while the tab is hidden (no hx-trigger filter: those need eval, forbidden by the CSP).
 * - <time datetime="..." data-local> elements show the browser's local time when the console
 *   is set to browser-side time display (time.display: browser); otherwise the server already
 *   rendered them in the server's display time zone (UTC value in the tooltip).
 * - Strings are translated with t('English text'): the page carries the current language's
 *   translations in <script type="application/json" id="lai-i18n"> (data, not executed).
 * - the sidebar drawer, notification shade and status bar are handled by lai-shell.js (the
 *   color theme is chosen server-side, <html data-theme>, no script needed);
 *   sidebar groups (<details data-nav-group>) remember their collapsed state.
 * No inline script, no eval: compatible with the CSP (script-src 'self').
 */
(function () {
  "use strict";

  var MESSAGES = {};
  try {
    var blob = document.getElementById("lai-i18n");
    MESSAGES = blob ? JSON.parse(blob.textContent || "{}") : {};
  } catch (e) { MESSAGES = {}; }
  function t(key, params) {
    var text = Object.prototype.hasOwnProperty.call(MESSAGES, key) ? MESSAGES[key] : key;
    return text.replace(/%\((\w+)\)s/g, function (all, name) {
      return params && Object.prototype.hasOwnProperty.call(params, name) ? String(params[name]) : all;
    });
  }
  window.laiT = t;

  function confirmSubmit(form) {
    var dialog = document.getElementById("confirm-dialog");
    var message = form.getAttribute("data-confirm");
    if (!dialog || typeof dialog.showModal !== "function") {
      return; // no <dialog> support: the server-side confirmation page is used
    }
    document.getElementById("confirm-message").textContent = message;
    var ok = document.getElementById("confirm-ok");
    ok.classList.toggle("danger", !!form.querySelector("button.danger"));
    dialog.returnValue = "";
    dialog.showModal();
    dialog.addEventListener("close", function onClose() {
      dialog.removeEventListener("close", onClose);
      if (dialog.returnValue !== "ok") { return; }
      var flag = form.querySelector("input[name=confirmed]");
      if (!flag) {
        flag = document.createElement("input");
        flag.type = "hidden";
        flag.name = "confirmed";
        form.appendChild(flag);
      }
      flag.value = "1";
      form.removeAttribute("data-confirm");
      form.submit();
    });
  }

  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (form instanceof HTMLFormElement && form.hasAttribute("data-confirm")) {
      event.preventDefault();
      confirmSubmit(form);
    }
  }, true);

  document.addEventListener("click", function (event) {
    var button = event.target.closest ? event.target.closest("[data-copy]") : null;
    if (!button) { return; }
    var source = document.getElementById(button.getAttribute("data-copy"));
    if (!source || !navigator.clipboard) { return; }
    navigator.clipboard.writeText(source.textContent.trim()).then(function () {
      var label = button.textContent;
      button.textContent = t("Copied");
      setTimeout(function () { button.textContent = label; }, 1500);
    });
  });

  var pollTimer = null;
  function pollOnce() {
    if (document.visibilityState !== "visible" || !window.htmx) { return; }
    document.querySelectorAll("[data-poll]").forEach(function (el) {
      window.htmx.ajax("GET", el.getAttribute("data-poll"), { target: el, swap: "innerHTML" });
    });
  }
  function setPolling(seconds) {
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
    if (seconds > 0) { pollTimer = setInterval(pollOnce, seconds * 1000); }
  }
  function initPolling() {
    var select = document.querySelector("select[data-poll-interval]");
    if (!select || !document.querySelector("[data-poll]")) { return; }
    var stored = null;
    try { stored = window.localStorage.getItem("lai-poll-seconds"); } catch (e) { stored = null; }
    var value = stored !== null ? stored : select.getAttribute("data-default") || "5";
    if (!select.querySelector("option[value='" + value + "']")) { value = "5"; }
    select.value = value;
    setPolling(parseInt(value, 10));
    select.addEventListener("change", function () {
      try { window.localStorage.setItem("lai-poll-seconds", select.value); } catch (e) { /* private mode */ }
      setPolling(parseInt(select.value, 10));
    });
    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "visible") { pollOnce(); }
    });
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initPolling);
  } else {
    initPolling();
  }

  function localizeTimes(root) {
    if (document.body.getAttribute("data-time-display") !== "browser") { return; }
    var lang = document.documentElement.getAttribute("lang") || undefined;
    (root || document).querySelectorAll("time[data-local]:not([data-localized])").forEach(function (el) {
      var when = new Date(el.getAttribute("datetime"));
      if (isNaN(when.getTime())) { return; }
      el.setAttribute("data-localized", "1");
      el.textContent = when.toLocaleString(lang) + " " + t("(local time)");
    });
  }
  document.addEventListener("htmx:afterSwap", function (event) { localizeTimes(event.target); });
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () { localizeTimes(); });
  } else {
    localizeTimes();
  }

  // -- sidebar (the theme is a server-side preference: <html data-theme>, /admin/theme) --
  function collapsedGroups() {
    try { return JSON.parse(window.localStorage.getItem("lai-nav-collapsed") || "[]"); } catch (e) { return []; }
  }
  function initChrome() {
    var collapsed = collapsedGroups();
    document.querySelectorAll("details[data-nav-group]").forEach(function (group) {
      var key = group.getAttribute("data-nav-group");
      var current = group.querySelector("summary.current");
      if (collapsed.indexOf(key) >= 0 && !current) { group.open = false; }
      group.addEventListener("toggle", function () {
        var list = collapsedGroups().filter(function (k) { return k !== key; });
        if (!group.open) { list.push(key); }
        try { window.localStorage.setItem("lai-nav-collapsed", JSON.stringify(list)); } catch (e) { /* private mode */ }
      });
    });
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initChrome);
  } else {
    initChrome();
  }
})();

/* Sortable tables: <table data-sortable>, headers <th data-sort="text|num"> (a header
   without data-sort is not sortable). A cell may carry data-sort-value (raw number, ISO
   date...) when its text is formatted ("7.6 B", "32 K"). Clicking a header cycles
   ascending / descending; empty values always sort last. Delegated on document, so tables
   swapped in by htmx (catalog search) keep working; the current order is re-applied
   after a swap. */
(function () {
  "use strict";
  var state = {}; // table id -> {col, dir}

  function cellValue(row, col, kind) {
    var cell = row.cells[col];
    if (!cell) return null;
    var raw = cell.hasAttribute("data-sort-value")
      ? cell.getAttribute("data-sort-value")
      : cell.textContent.trim();
    if (raw === "" || raw === "-") return null;
    if (kind === "num") {
      var n = parseFloat(raw);
      return isNaN(n) ? null : n;
    }
    return raw.toLowerCase();
  }

  function sortTable(table, col, dir) {
    var head = table.tHead && table.tHead.rows[0];
    var body = table.tBodies[0];
    if (!head || !body) return;
    var th = head.cells[col];
    var kind = th.getAttribute("data-sort") || "text";
    var rows = Array.prototype.slice.call(body.rows).filter(function (r) {
      return r.cells.length > 1; // keep the "no entry" placeholder row out
    });
    rows.sort(function (a, b) {
      var x = cellValue(a, col, kind), y = cellValue(b, col, kind);
      if (x === null && y === null) return 0;
      if (x === null) return 1;
      if (y === null) return -1;
      var c = kind === "num" ? x - y : x.localeCompare(y);
      return dir === "asc" ? c : -c;
    });
    rows.forEach(function (r) { body.appendChild(r); });
    Array.prototype.forEach.call(head.cells, function (cell, i) {
      if (cell.hasAttribute("data-sort")) {
        cell.setAttribute("aria-sort", i === col ? (dir === "asc" ? "ascending" : "descending") : "none");
      }
    });
  }

  function key(table) {
    return table.id || "table";
  }

  document.addEventListener("click", function (ev) {
    var th = ev.target.closest && ev.target.closest("table[data-sortable] th[data-sort]");
    if (!th) return;
    var table = th.closest("table");
    var col = th.cellIndex;
    var prev = state[key(table)];
    var dir = prev && prev.col === col && prev.dir === "asc" ? "desc" : "asc";
    state[key(table)] = { col: col, dir: dir };
    sortTable(table, col, dir);
  });

  document.addEventListener("keydown", function (ev) {
    if (ev.key !== "Enter" && ev.key !== " ") return;
    var th = ev.target.closest && ev.target.closest("table[data-sortable] th[data-sort]");
    if (!th) return;
    ev.preventDefault();
    th.click();
  });

  document.addEventListener("htmx:afterSwap", function (ev) {
    var tables = ev.target.querySelectorAll ? ev.target.querySelectorAll("table[data-sortable]") : [];
    Array.prototype.forEach.call(tables, function (table) {
      var s = state[key(table)];
      if (s) sortTable(table, s.col, s.dir);
    });
  });
})();
