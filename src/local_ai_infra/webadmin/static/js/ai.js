/* AI console pages: progressive enhancement only (every form works without JS).
 * - [data-tabs]: one parameter group visible at a time (all groups shown without JS).
 * - [data-playground] + [data-pg-stream]: streams the first model's answer from
 *   /admin/ai/playground/stream (NDJSON) and shows TTFT / tokens/s when done.
 * No inline script, no eval: compatible with the CSP (script-src 'self').
 */
(function () {
  "use strict";

  var t = window.laiT || function (k) { return k; };

  function initTabs() {
    document.querySelectorAll("[data-tabs]").forEach(function (bar) {
      var tabs = Array.prototype.slice.call(bar.querySelectorAll("[data-tab]"));
      if (!tabs.length) { return; }
      function show(id) {
        tabs.forEach(function (tab) {
          var on = tab.getAttribute("data-tab") === id;
          tab.setAttribute("aria-selected", on ? "true" : "false");
          tab.classList.toggle("active", on);
          var panel = document.querySelector("[data-tabpanel='" + tab.getAttribute("data-tab") + "']");
          if (panel) { panel.hidden = !on; }
        });
      }
      tabs.forEach(function (tab) {
        tab.addEventListener("click", function (event) {
          event.preventDefault();
          show(tab.getAttribute("data-tab"));
        });
      });
      var invalid = document.querySelector("[data-tabpanel] .invalid");
      var first = invalid ? invalid.closest("[data-tabpanel]").getAttribute("data-tabpanel")
        : tabs[0].getAttribute("data-tab");
      show(first);
    });
  }

  function initPlayground() {
    var form = document.querySelector("form[data-playground]");
    var button = form ? form.querySelector("[data-pg-stream]") : null;
    if (!form || !button || !window.fetch || !window.TextDecoder) { return; }
    var live = document.querySelector("[data-pg-live]");
    var out = live.querySelector("[data-pg-out]");
    var metrics = live.querySelector("[data-pg-metrics]");
    var status = form.querySelector("[data-pg-status]");
    button.addEventListener("click", function () {
      var data = new FormData(form);
      var first = data.getAll("models").filter(function (m) { return m; })[0];
      if (!first || !String(data.get("prompt") || "").trim()) {
        status.textContent = t("Choose a model and write a prompt.");
        return;
      }
      data.delete("models");
      data.append("models", first);
      live.hidden = false;
      live.querySelector("[data-pg-model]").textContent = first;
      out.textContent = "";
      metrics.textContent = "";
      status.textContent = t("Streaming…");
      button.disabled = true;
      fetch("/admin/ai/playground/stream", { method: "POST", body: data, credentials: "same-origin" })
        .then(function (response) {
          if (!response.ok || !response.body) {
            return response.text().then(function (text) { throw new Error("HTTP " + response.status + " " + text.slice(0, 200)); });
          }
          var reader = response.body.getReader();
          var decoder = new TextDecoder();
          var buffer = "";
          function handle(line) {
            if (!line.trim()) { return; }
            var event = JSON.parse(line);
            if (event.type === "delta") { out.textContent += event.text; }
            else if (event.type === "reasoning") { /* shown in the non-streaming view */ }
            else if (event.type === "error") { metrics.textContent = t("Error: %(message)s", {message: event.message}); }
            else if (event.type === "done") {
              var mt = event.metrics || {};
              if (mt.ok === false) { metrics.textContent = t("Error: HTTP %(status)s %(message)s", {status: mt.status, message: mt.error || ""}); return; }
              metrics.textContent = t("TTFT %(ttft)s · latency %(latency)s ms · %(tokens)s tokens · %(speed)s", {
                ttft: mt.ttft_ms === null ? "-" : mt.ttft_ms + " ms",
                latency: mt.latency_ms,
                tokens: mt.completion_tokens,
                speed: mt.tokens_per_s === null ? "-" : mt.tokens_per_s + " tok/s"
              });
            }
          }
          function pump() {
            return reader.read().then(function (chunk) {
              if (chunk.done) { handle(buffer); return; }
              buffer += decoder.decode(chunk.value, { stream: true });
              var lines = buffer.split("\n");
              buffer = lines.pop();
              lines.forEach(handle);
              return pump();
            });
          }
          return pump();
        })
        .then(function () { status.textContent = t("Done."); })
        .catch(function (err) { status.textContent = String(err.message || err); })
        .then(function () { button.disabled = false; });
    });
  }

  function init() { initTabs(); initPlayground(); }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
