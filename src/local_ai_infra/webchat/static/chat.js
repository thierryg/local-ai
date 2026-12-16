/* local-ai chat: streaming client of the built-in chat UI.
 *
 * No framework, no inline script (CSP script-src 'self'). Model output is inserted with
 * textContent while it streams; the final HTML comes from the server's safe renderer
 * (every character escaped server-side, see webchat/render.py).
 * Strings are translated with t('English text'): the page carries the translations of the
 * current language in <script type="application/json" id="lai-i18n"> (data, not executed). */
"use strict";

(function () {
  let MESSAGES = {};
  try {
    const blob = document.getElementById("lai-i18n");
    MESSAGES = blob ? JSON.parse(blob.textContent || "{}") : {};
  } catch (e) { MESSAGES = {}; }
  function t(key, params) {
    const text = Object.prototype.hasOwnProperty.call(MESSAGES, key) ? MESSAGES[key] : key;
    return text.replace(/%\((\w+)\)s/g, (all, name) =>
      (params && Object.prototype.hasOwnProperty.call(params, name) ? String(params[name]) : all));
  }
  const browserTime = document.body.dataset.timeDisplay === "browser";
  const lang = document.documentElement.getAttribute("lang") || undefined;
  const csrf = document.querySelector('meta[name="csrf-token"]');
  const historyEnabled = document.body.dataset.history === "1";

  function copyText(text, button) {
    const done = () => {
      const label = button.textContent;
      button.textContent = t("Copied");
      setTimeout(() => { button.textContent = label; }, 1200);
    };
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(done, () => {});
    }
  }

  function addCodeCopyButtons(root) {
    root.querySelectorAll("div.code").forEach((block) => {
      if (block.querySelector("button.copy")) return;
      const button = document.createElement("button");
      button.type = "button";
      button.className = "copy small";
      button.textContent = t("Copy");
      button.addEventListener("click", () => {
        copyText(block.querySelector("code").textContent, button);
      });
      block.prepend(button);
    });
  }

  document.addEventListener("click", (event) => {
    const target = event.target.closest("button[data-copy], button[data-copy-message]");
    if (!target) return;
    if (target.dataset.copy) {
      const source = document.getElementById(target.dataset.copy);
      if (source) copyText(source.textContent, target);
    } else {
      const body = target.closest("article").querySelector(".body");
      copyText(body.innerText, target);
    }
  });
  addCodeCopyButtons(document);

  /* Timestamps: the server renders them in its display time zone (ISO 8601 UTC in the
   * tooltip); with time.display = browser they are shown in the browser's time zone. */
  function localDay(date) {
    const pad = (n) => String(n).padStart(2, "0");
    return date.getFullYear() + "-" + pad(date.getMonth() + 1) + "-" + pad(date.getDate());
  }
  function localizeTimes(root) {
    if (!browserTime) return;
    root.querySelectorAll("time[datetime]").forEach((node) => {
      const date = new Date(node.getAttribute("datetime"));
      if (isNaN(date)) return;
      node.textContent = date.toLocaleString(lang,
        { dateStyle: "short", timeStyle: "short" });
      node.title = node.getAttribute("datetime").replace("T", " ").replace("Z", " UTC");
    });
  }
  /* Regroup the conversation list by the browser's local day (browser time display only;
   * the server groups by day in its display time zone). */
  function regroup() {
    if (!browserTime) return;
    const list = document.getElementById("conversations");
    if (!list) return;
    const items = Array.from(list.querySelectorAll("li[data-updated]"));
    if (!items.length) return;
    list.querySelectorAll("h3.day, ul").forEach((node) => node.remove());
    let currentDay = null;
    let ul = null;
    for (const li of items) {
      const date = new Date(li.dataset.updated);
      const day = localDay(date);
      if (day !== currentDay) {
        const h = document.createElement("h3");
        h.className = "day";
        h.dataset.day = day;
        h.textContent = date.toLocaleDateString(lang, { dateStyle: "short" });
        ul = document.createElement("ul");
        list.append(h, ul);
        currentDay = day;
      }
      ul.append(li);
    }
  }
  regroup();
  localizeTimes(document);

  const form = document.getElementById("composer");
  if (!form || !csrf) return;
  const messages = document.getElementById("messages");
  const content = document.getElementById("content");
  const model = document.getElementById("model");
  const send = document.getElementById("send");
  const stop = document.getElementById("stop");
  const status = document.getElementById("status");
  const turns = [];  // earlier turns, only used when the server keeps no history
  let controller = null;

  const saved = window.localStorage ? localStorage.getItem("lai-chat-model") : null;
  if (saved && !form.dataset.conversation) {
    for (const option of model.options) if (option.value === saved) model.value = saved;
  }

  function article(role, label) {
    const empty = document.getElementById("empty");
    if (empty) empty.remove();
    const node = document.createElement("article");
    node.className = "msg " + role;
    const header = document.createElement("header");
    header.textContent = label + " ";
    const copy = document.createElement("button");
    copy.type = "button";
    copy.className = "copy small";
    copy.dataset.copyMessage = "";
    copy.textContent = t("Copy");
    header.append(copy);
    const body = document.createElement("div");
    body.className = "body";
    node.append(header, body);
    messages.append(node);
    return node;
  }

  function note(node, text, cls) {
    const p = document.createElement("p");
    p.className = cls + " small";
    p.textContent = text;
    node.append(p);
  }

  function addToSidebar(id, title, started, startedText) {
    const list = document.getElementById("conversations");
    if (!list) return;
    list.querySelectorAll("li.active").forEach((li) => li.classList.remove("active"));
    const li = document.createElement("li");
    li.className = "active";
    li.dataset.updated = started;
    const a = document.createElement("a");
    a.href = "/c/" + id;
    const span = document.createElement("span");
    span.className = "title";
    span.textContent = title;
    const times = document.createElement("span");
    times.className = "times small muted";
    const time = document.createElement("time");
    time.setAttribute("datetime", started);
    time.title = started.replace("T", " ").replace("Z", " UTC");
    time.textContent = startedText || started;
    const parts = t("started %(when)s").split("%(when)s");
    times.append(parts[0], time, parts.length > 1 ? parts[1] : "");
    a.append(span, times);
    li.append(a);
    const empty = list.querySelector("p");
    if (empty) empty.remove();
    const first = list.querySelector("ul");
    if (first) first.prepend(li);
    else { const ul = document.createElement("ul"); ul.append(li); list.append(ul); }
    regroup();
    localizeTimes(li);
  }

  function busy(on) {
    send.disabled = on;
    stop.hidden = !on;
    status.textContent = on ? t("Answering...") : "";
  }

  async function submit() {
    const question = content.value;
    if (!question.trim() || controller) return;
    if (window.localStorage) localStorage.setItem("lai-chat-model", model.value);
    const user = article("user", t("You"));
    user.querySelector(".body").textContent = question;
    user.querySelector(".body").classList.add("plain");
    const answer = article("assistant", model.value);
    const body = answer.querySelector(".body");
    body.classList.add("streaming");
    content.value = "";
    busy(true);
    controller = new AbortController();
    const payload = { content: question, model: model.value,
                      conversation_id: form.dataset.conversation || null };
    if (!historyEnabled) payload.history = turns;
    let text = "";
    let failed = false;
    try {
      const response = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf.content,
                   "X-Requested-With": "fetch" },
        body: JSON.stringify(payload),
        signal: controller.signal,
        credentials: "same-origin",
      });
      if (response.status === 401) { window.location.reload(); return; }
      if (!response.ok || !response.body) {
        let message = t("The server answered with HTTP status %(status)s.", { status: response.status });
        try { message = (await response.json()).error || message; } catch (e) { /* keep */ }
        throw new Error(message);
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let cut;
        while ((cut = buffer.indexOf("\n\n")) >= 0) {
          const block = buffer.slice(0, cut);
          buffer = buffer.slice(cut + 2);
          let event = "message";
          let data = "";
          for (const line of block.split("\n")) {
            if (line.startsWith("event: ")) event = line.slice(7);
            else if (line.startsWith("data: ")) data += line.slice(6);
          }
          const msg = data ? JSON.parse(data) : {};
          if (event === "meta") {
            if (msg.created && historyEnabled) {
              history.replaceState(null, "", "/c/" + msg.conversation_id);
              addToSidebar(msg.conversation_id, msg.title, msg.started, msg.started_text);
            }
            form.dataset.conversation = msg.conversation_id;
          } else if (event === "delta") {
            text += msg.text;
            body.textContent = text;
            answer.scrollIntoView({ block: "end" });
          } else if (event === "error") {
            failed = true;
            note(answer, msg.message, "error");
          } else if (event === "done") {
            body.innerHTML = msg.html;  // produced by the server's escaping renderer
            addCodeCopyButtons(answer);
          }
        }
      }
    } catch (err) {
      if (err.name === "AbortError") note(answer, t("Stopped."), "muted");
      else {
        failed = true;
        const shown = err instanceof TypeError ? t("The connection to the server failed.") : "";
        note(answer, shown || String(err.message || err), "error");
      }
    } finally {
      body.classList.remove("streaming");
      controller = null;
      busy(false);
      if (!historyEnabled) {
        turns.push({ role: "user", content: question });
        if (text && !failed) turns.push({ role: "assistant", content: text });
      }
      content.focus();
    }
  }

  form.addEventListener("submit", (event) => { event.preventDefault(); submit(); });
  content.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      submit();
    }
  });
  stop.addEventListener("click", () => { if (controller) controller.abort(); });
  messages.lastElementChild && messages.lastElementChild.scrollIntoView({ block: "end" });
})();
