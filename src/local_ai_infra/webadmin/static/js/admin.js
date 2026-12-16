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
 * - [data-theme-toggle] cycles system / light / dark (stored in localStorage, applied as
 *   <html data-theme>); [data-nav-toggle] shows/hides the sidebar on narrow screens;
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

  // -- theme, sidebar ------------------------------------------------------------------
  var THEMES = ["system", "light", "dark"];
  function storedTheme() {
    try { return window.localStorage.getItem("lai-theme") || "system"; } catch (e) { return "system"; }
  }
  function applyTheme(theme) {
    if (theme === "light" || theme === "dark") {
      document.documentElement.setAttribute("data-theme", theme);
    } else {
      document.documentElement.removeAttribute("data-theme");
    }
    document.querySelectorAll("[data-theme-label]").forEach(function (el) {
      var names = { system: t("system"), light: t("light"), dark: t("dark") };
      el.textContent = t("Theme: %(theme)s", { theme: names[theme] || theme });
    });
  }
  applyTheme(storedTheme());
  function collapsedGroups() {
    try { return JSON.parse(window.localStorage.getItem("lai-nav-collapsed") || "[]"); } catch (e) { return []; }
  }
  function initChrome() {
    applyTheme(storedTheme());
    var toggle = document.querySelector("[data-theme-toggle]");
    if (toggle) {
      toggle.addEventListener("click", function () {
        var next = THEMES[(THEMES.indexOf(storedTheme()) + 1) % THEMES.length];
        try { window.localStorage.setItem("lai-theme", next); } catch (e) { /* private mode */ }
        applyTheme(next);
      });
    }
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
    var navToggle = document.querySelector("[data-nav-toggle]");
    var nav = document.getElementById("sidenav");
    if (navToggle && nav) {
      var narrow = window.matchMedia("(max-width: 900px)");
      var sync = function () {
        if (narrow.matches) {
          nav.classList.remove("open");
          navToggle.setAttribute("aria-expanded", "false");
        } else {
          navToggle.setAttribute("aria-expanded", "true");
        }
      };
      sync();
      if (narrow.addEventListener) { narrow.addEventListener("change", sync); }
      navToggle.addEventListener("click", function () {
        var open = nav.classList.toggle("open");
        navToggle.setAttribute("aria-expanded", open ? "true" : "false");
      });
    }
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initChrome);
  } else {
    initChrome();
  }
})();
