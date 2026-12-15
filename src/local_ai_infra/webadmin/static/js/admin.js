/* local-ai admin console: progressive enhancement only (every action works without JS).
 * - Forms with data-confirm open an accessible <dialog>; on confirm the form is submitted
 *   with confirmed=1 (the server otherwise renders its own confirmation page).
 * - Buttons with data-copy="<element id>" copy that element's text to the clipboard.
 * - Elements with data-poll="<url>" are refreshed with htmx every N seconds, N chosen in a
 *   <select data-poll-interval> (off/2/5/15 s, remembered in localStorage); polling pauses
 *   while the tab is hidden (no hx-trigger filter: those need eval, forbidden by the CSP).
 * - <time datetime="..." data-local> elements get the browser's local time appended (the
 *   server renders UTC; certificates page).
 * No inline script, no eval: compatible with the CSP (script-src 'self').
 */
(function () {
  "use strict";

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
      button.textContent = "Copied";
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
    (root || document).querySelectorAll("time[data-local]:not([data-localized])").forEach(function (el) {
      var when = new Date(el.getAttribute("datetime"));
      if (isNaN(when.getTime())) { return; }
      el.setAttribute("data-localized", "1");
      var local = document.createElement("span");
      local.className = "small muted";
      local.textContent = " (" + when.toLocaleString() + " local)";
      el.insertAdjacentElement("afterend", local);
    });
  }
  document.addEventListener("htmx:afterSwap", function (event) { localizeTimes(event.target); });
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () { localizeTimes(); });
  } else {
    localizeTimes();
  }
})();
