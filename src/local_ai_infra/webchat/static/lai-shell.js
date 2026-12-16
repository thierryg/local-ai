/* local-ai web-OS shell, shared by the web chat and the admin console (identical copies:
 * webchat/static/lai-shell.js, webadmin/static/js/lai-shell.js). Progressive enhancement:
 * every page works without it (the bell is a link to the notifications page, the forms
 * post normally).
 *
 * - Notification shade: [data-shade-toggle] / [data-shade-open] open #lai-shade (slides
 *   down from the top); Esc, a click outside or the toggle close it; focus moves into the
 *   panel and back to the opener.
 * - Drawer: [data-drawer-toggle][aria-controls] opens a side panel on narrow screens (same
 *   keyboard rules).
 * - Live data: <body data-shell-url data-shell-poll> is fetched every N seconds (paused
 *   while the tab is hidden; in the console the dashboard's auto-refresh choice "off" stops
 *   it too). The answer is server-rendered HTML (translated, escaped); elements with an id
 *   in it replace the same ids in the page (parsed with DOMParser: inert, no script runs).
 * - Toasts: a notice id not seen yet in this tab slides in at the top (#lai-toasts,
 *   aria-live), built from <template id="lai-toast-tpl">.
 * - Status: connection dot (online / offline), clock (display time zone), fullscreen button
 *   (shown only when the Fullscreen API is available).
 * No inline script, no eval, no string of its own (all text comes from the page):
 * compatible with the CSP (script-src 'self').
 */
(function () {
  "use strict";
  var root = document.documentElement;
  root.classList.add("lai-js");

  var SEEN_KEY = "lai-seen-notices";
  var lastOpener = null;

  function $(id) { return document.getElementById(id); }
  function focusables(el) {
    return el.querySelectorAll("a[href], button:not([disabled]), select, input:not([type=hidden]), [tabindex]:not([tabindex='-1'])");
  }

  // -- panels (shade, drawer) --------------------------------------------------------------
  function setOpen(panel, opener, open) {
    if (!panel) { return; }
    if (open) {
      panel.hidden = false;
      panel.classList.add("open");
      document.body.classList.add(panel.id === "lai-shade" ? "shade-open" : "drawer-open");
      lastOpener = opener || document.activeElement;
      var first = focusables(panel)[0];
      if (first) { first.focus({ preventScroll: true }); }
    } else {
      panel.classList.remove("open");
      document.body.classList.remove(panel.id === "lai-shade" ? "shade-open" : "drawer-open");
      if (panel.id === "lai-shade") { panel.hidden = true; }
      if (lastOpener && lastOpener.focus) { lastOpener.focus({ preventScroll: true }); }
    }
    document.querySelectorAll("[aria-controls='" + panel.id + "']").forEach(function (b) {
      b.setAttribute("aria-expanded", open ? "true" : "false");
    });
  }
  function isOpen(panel) { return panel && panel.classList.contains("open"); }
  function closeAll() {
    var shade = $("lai-shade");
    if (isOpen(shade)) { setOpen(shade, null, false); }
    document.querySelectorAll("[data-drawer].open").forEach(function (d) { setOpen(d, null, false); });
  }

  document.addEventListener("click", function (event) {
    var target = event.target.closest ? event.target : null;
    if (!target) { return; }
    var shadeButton = target.closest("[data-shade-toggle], [data-shade-open]");
    var shade = $("lai-shade");
    if (shadeButton && shade) {
      event.preventDefault();
      var open = shadeButton.hasAttribute("data-shade-open") ? true : !isOpen(shade);
      setOpen(shade, shadeButton, open);
      if (open) { poll(); }
      return;
    }
    var drawerButton = target.closest("[data-drawer-toggle]");
    if (drawerButton) {
      var drawer = $(drawerButton.getAttribute("aria-controls"));
      if (drawer) {
        event.preventDefault();
        setOpen(drawer, drawerButton, !isOpen(drawer));
      }
      return;
    }
    if (target.closest("[data-shade-close]")) { setOpen(shade, null, false); return; }
    if (target.closest("[data-toast-close]")) {
      var toast = target.closest(".lai-toast");
      if (toast) { toast.remove(); }
      return;
    }
    // A click outside an open panel closes it.
    if (isOpen(shade) && !target.closest("#lai-shade")) { setOpen(shade, null, false); }
    document.querySelectorAll("[data-drawer].open").forEach(function (d) {
      if (!target.closest("#" + d.id)) { setOpen(d, null, false); }
    });
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") { closeAll(); }
  });
  // Leaving the narrow layout closes the drawer (it is a plain sidebar there).
  var narrow = window.matchMedia ? window.matchMedia("(max-width: 768px)") : null;
  if (narrow && narrow.addEventListener) {
    narrow.addEventListener("change", function () {
      document.querySelectorAll("[data-drawer].open").forEach(function (d) { setOpen(d, null, false); });
    });
  }

  // -- toasts ----------------------------------------------------------------------------------
  function seen() {
    try { return JSON.parse(window.sessionStorage.getItem(SEEN_KEY) || "[]"); } catch (e) { return []; }
  }
  function remember(ids) {
    try { window.sessionStorage.setItem(SEEN_KEY, JSON.stringify(ids.slice(-200))); } catch (e) { /* private mode */ }
  }
  function armToast(toast) {
    var delay = toast.classList.contains("lai-toast-crit") ? 12000 : 7000;
    window.setTimeout(function () {
      toast.classList.add("leaving");
      window.setTimeout(function () { toast.remove(); }, 400);
    }, delay);
  }
  function toastFor(item) {
    var box = $("lai-toasts");
    var tpl = $("lai-toast-tpl");
    if (!box || !tpl || !tpl.content) { return; }
    var toast = tpl.content.firstElementChild.cloneNode(true);
    var level = item.getAttribute("data-level") || "info";
    toast.classList.add("lai-toast-" + level);
    var text = item.querySelector(".lai-notice-text");
    toast.querySelector(".lai-toast-text").textContent = text ? text.textContent : "";
    var link = item.querySelector("a[href]");
    var action = toast.querySelector(".lai-toast-link");
    if (link && action) { action.setAttribute("href", link.getAttribute("href")); } else if (action) { action.remove(); }
    box.appendChild(toast);
    armToast(toast);
  }
  function announce(list) {
    if (!list) { return; }
    var known = seen();
    var fresh = [];
    list.querySelectorAll("[data-notice-id]").forEach(function (item) {
      var id = item.getAttribute("data-notice-id");
      if (known.indexOf(id) < 0) { fresh.push(item); known.push(id); }
    });
    remember(known);
    if (isOpen($("lai-shade"))) { return; }
    fresh.slice(0, 3).forEach(toastFor);
  }

  // -- live data -------------------------------------------------------------------------------
  var body = document.body;
  var url = body ? body.getAttribute("data-shell-url") : null;
  var base = body ? parseInt(body.getAttribute("data-shell-poll") || "15", 10) : 15;
  var timer = null;

  function setConnection(ok) {
    document.querySelectorAll("[data-connection]").forEach(function (el) {
      el.setAttribute("data-connection", ok ? "online" : "offline");
    });
  }
  function swap(html) {
    var doc = new DOMParser().parseFromString(html, "text/html");
    doc.querySelectorAll("[id]").forEach(function (fresh) {
      var current = document.getElementById(fresh.id);
      if (current && fresh.id.indexOf("lai-live-") === 0) {
        current.replaceWith(document.importNode(fresh, true));
      }
    });
    var model = $("model");
    if (model) { showModel(model.value); }
    announce($("lai-live-notices"));
  }
  function poll() {
    if (!url || document.visibilityState === "hidden") { return; }
    fetch(url, { credentials: "same-origin", headers: { "Accept": "text/html" }, cache: "no-store" })
      .then(function (response) {
        if (response.status === 401 || response.status === 403 || response.redirected) {
          setConnection(false);
          return null;
        }
        setConnection(response.ok);
        return response.ok ? response.text() : null;
      })
      .then(function (html) { if (html) { swap(html); } })
      .catch(function () { setConnection(false); });
  }
  function interval() {
    var seconds = base;
    try {
      var chosen = window.localStorage.getItem("lai-poll-seconds");
      if (chosen === "0") { return 0; }
      if (chosen && parseInt(chosen, 10) > seconds) { seconds = parseInt(chosen, 10); }
    } catch (e) { /* private mode */ }
    return seconds;
  }
  function schedule() {
    if (timer) { window.clearInterval(timer); timer = null; }
    var seconds = interval();
    if (url && seconds > 0) { timer = window.setInterval(poll, seconds * 1000); }
  }
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible") { poll(); }
  });
  window.addEventListener("online", function () { setConnection(true); poll(); });
  window.addEventListener("offline", function () { setConnection(false); });

  // The chat's model picker is mirrored in the status bar.
  function showModel(value) {
    document.querySelectorAll("[data-status-model]").forEach(function (el) {
      if (value) { el.textContent = value; }
    });
  }

  // -- clock -----------------------------------------------------------------------------------
  function tick() {
    document.querySelectorAll("[data-clock]").forEach(function (el) {
      var options = { hour: "2-digit", minute: "2-digit" };
      var zone = el.getAttribute("data-zone");
      if (zone) { options.timeZone = zone; }
      try {
        el.textContent = new Date().toLocaleTimeString(root.getAttribute("lang") || undefined, options);
      } catch (e) {
        delete options.timeZone;
        el.textContent = new Date().toLocaleTimeString(undefined, options);
      }
    });
  }

  // -- fullscreen ------------------------------------------------------------------------------
  function initFullscreen() {
    var buttons = document.querySelectorAll("[data-fullscreen]");
    if (!document.fullscreenEnabled || !root.requestFullscreen) { return; }
    buttons.forEach(function (button) {
      button.hidden = false;
      button.addEventListener("click", function () {
        if (document.fullscreenElement) { document.exitFullscreen(); } else { root.requestFullscreen(); }
      });
    });
    document.addEventListener("fullscreenchange", function () {
      buttons.forEach(function (b) { b.setAttribute("aria-pressed", document.fullscreenElement ? "true" : "false"); });
    });
  }

  // Flash messages of the page (server-rendered in the content, visible without script)
  // become toasts.
  function flashesToToasts() {
    var box = $("lai-toasts");
    var tpl = $("lai-toast-tpl");
    if (!box || !tpl || !tpl.content) { return; }
    document.querySelectorAll("[data-flashes]").forEach(function (group) {
      group.querySelectorAll(".notice").forEach(function (notice) {
        var toast = tpl.content.firstElementChild.cloneNode(true);
        var level = /notice-(ok|warn|error|info)/.exec(notice.className);
        toast.classList.add("lai-toast-" + (level ? { ok: "ok", warn: "warn", error: "crit", info: "info" }[level[1]] : "info"));
        toast.querySelector(".lai-toast-text").textContent = notice.textContent.trim();
        var link = toast.querySelector(".lai-toast-link");
        if (link) { link.remove(); }
        box.appendChild(toast);
        armToast(toast);
      });
      group.remove();
    });
  }

  function init() {
    flashesToToasts();
    setConnection(navigator.onLine !== false);
    tick();
    window.setInterval(tick, 20000);
    initFullscreen();
    var model = $("model");
    if (model) {
      showModel(model.value);
      model.addEventListener("change", function () { showModel(model.value); });
    }
    announce($("lai-live-notices"));
    poll();
    schedule();
    var pollSelect = document.querySelector("select[data-poll-interval]");
    if (pollSelect) { pollSelect.addEventListener("change", function () { window.setTimeout(schedule, 0); }); }
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
