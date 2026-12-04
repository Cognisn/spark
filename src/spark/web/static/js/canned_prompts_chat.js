// The "Canned prompts" drop-down under the chat prompt box (SC15).
//
// Opening it loads GET /api/canned-prompts (one request, instructions included) and lists the
// user's prompts in System, Mine and, on a server, Shared (by owner), with folders as nested
// groups and a filter by title. Choosing a prompt puts its instructions into the prompt box and
// never sends: Return or the send button sends as usual. When the box already holds text the
// drop-down asks whether to replace it or add to it, and does nothing until the user chooses.
(function () {
  "use strict";

  const toggle = document.getElementById("canned-toggle");
  const menu = document.getElementById("canned-menu");
  const filter = document.getElementById("canned-filter");
  const list = document.getElementById("canned-list");
  const ask = document.getElementById("canned-ask");
  const input = document.getElementById("chat-input");
  if (!toggle || !menu || !filter || !list || !ask || !input) return;

  const API = "/api/canned-prompts";
  const MANAGE = "/canned-prompts";
  let prompts = new Map();
  let pending = null;
  let loading = 0;

  function el(tag, attrs, text) {
    const node = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => node.setAttribute(k, v));
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function isOpen() {
    return !menu.hidden;
  }

  function open() {
    menu.hidden = false;
    toggle.setAttribute("aria-expanded", "true");
    filter.value = "";
    hideAsk();
    load();
    filter.focus();
  }

  function close(returnFocus) {
    menu.hidden = true;
    toggle.setAttribute("aria-expanded", "false");
    hideAsk();
    if (returnFocus) toggle.focus();
  }

  function items() {
    return Array.from(list.querySelectorAll("[data-canned-prompt]")).filter(
      (b) => !b.closest("[hidden]"),
    );
  }

  // -- Drawing the list -------------------------------------------------------------

  function promptButton(prompt) {
    const button = el(
      "button",
      {
        type: "button",
        role: "menuitem",
        class: "canned-item",
        "data-canned-prompt": String(prompt.id),
      },
      prompt.title,
    );
    prompts.set(prompt.id, prompt);
    return button;
  }

  function folderNode(folder) {
    const node = el("div", {
      class: "canned-folder",
      role: "group",
      "data-canned-folder": String(folder.id),
    });
    const name = el("div", { class: "canned-folder-name" }, folder.name);
    name.id = "canned-folder-" + folder.id;
    node.setAttribute("aria-labelledby", name.id);
    node.appendChild(name);
    (folder.folders || []).forEach((child) =>
      node.appendChild(folderNode(child)),
    );
    (folder.prompts || []).forEach((p) => node.appendChild(promptButton(p)));
    return node;
  }

  function groupNode(key, heading, body) {
    const node = el("div", {
      class: "canned-group",
      role: "group",
      "data-canned-group": key,
    });
    const title = el("div", { class: "canned-group-name" }, heading);
    title.id = "canned-group-" + key;
    node.setAttribute("aria-labelledby", title.id);
    node.appendChild(title);
    body(node);
    return node;
  }

  function hasAny(group) {
    return (
      group && ((group.prompts || []).length || (group.folders || []).length)
    );
  }

  function draw(data) {
    prompts = new Map();
    list.textContent = "";
    const groups = [];
    [
      ["system", "System", data.system],
      ["mine", "Mine", data.mine],
    ].forEach(([key, heading, group]) => {
      if (!hasAny(group)) return;
      groups.push(
        groupNode(key, heading, (node) => {
          (group.folders || []).forEach((f) => node.appendChild(folderNode(f)));
          (group.prompts || []).forEach((p) =>
            node.appendChild(promptButton(p)),
          );
        }),
      );
    });
    const owners = ((data.shared || {}).owners || []).filter(
      (o) => (o.prompts || []).length,
    );
    if (owners.length) {
      groups.push(
        groupNode("shared", "Shared", (node) => {
          owners.forEach((owner) => {
            node.appendChild(
              el(
                "div",
                { class: "canned-owner-name" },
                "From " + (owner.owner || "another user"),
              ),
            );
            owner.prompts.forEach((p) => node.appendChild(promptButton(p)));
          });
        }),
      );
    }
    groups.forEach((g) => list.appendChild(g));
    document.getElementById("canned-empty").hidden = groups.length > 0;
    applyFilter();
  }

  function applyFilter() {
    const needle = filter.value.trim().toLowerCase();
    let shown = 0;
    list.querySelectorAll("[data-canned-prompt]").forEach((button) => {
      const match =
        !needle || button.textContent.toLowerCase().includes(needle);
      button.hidden = !match;
      if (match) shown += 1;
    });
    // A folder or group with nothing left to show goes with it
    Array.from(list.querySelectorAll("[data-canned-folder]"))
      .reverse()
      .forEach((folder) => {
        folder.hidden = !folder.querySelector(
          "[data-canned-prompt]:not([hidden])",
        );
      });
    list.querySelectorAll("[data-canned-group]").forEach((group) => {
      group.hidden = !group.querySelector("[data-canned-prompt]:not([hidden])");
    });
    document.getElementById("canned-nomatch").hidden = !(
      needle &&
      !shown &&
      list.children.length
    );
  }

  function showState(name) {
    ["canned-loading", "canned-error", "canned-empty"].forEach((id) => {
      document.getElementById(id).hidden = id !== name;
    });
  }

  async function load() {
    const mine = ++loading;
    list.textContent = "";
    document.getElementById("canned-nomatch").hidden = true;
    showState("canned-loading");
    try {
      const response = await fetch(API, {
        credentials: "same-origin",
        cache: "no-store",
      });
      if (!response.ok) throw new Error("status " + response.status);
      const data = await response.json();
      if (mine !== loading) return;
      showState("");
      draw(data);
    } catch (error) {
      if (mine !== loading) return;
      showState("canned-error");
    }
  }

  // -- Choosing ---------------------------------------------------------------------

  function hideAsk() {
    pending = null;
    ask.hidden = true;
  }

  function put(text, mode) {
    const current = input.value;
    let next = text;
    if (mode === "add" && current.trim())
      next = current.replace(/\s+$/, "") + "\n\n" + text;
    input.value = next; // the value setter fits the box (chat.js)
    close(false);
    input.focus();
    input.setSelectionRange(next.length, next.length);
    input.scrollTop = input.scrollHeight;
  }

  function choose(id) {
    const prompt = prompts.get(Number(id));
    if (!prompt) return;
    if (!input.value.trim()) return put(prompt.instructions, "replace");
    pending = prompt;
    ask.hidden = false;
    const first = ask.querySelector('[data-canned-action="add"]');
    if (first) first.focus();
  }

  ask.addEventListener("click", (event) => {
    const button = event.target.closest("[data-canned-action]");
    if (!button || !pending) return;
    const prompt = pending;
    const action = button.dataset.cannedAction;
    hideAsk();
    if (action === "cancel") {
      const back = list.querySelector(
        '[data-canned-prompt="' + prompt.id + '"]',
      );
      if (back) back.focus();
      return;
    }
    put(prompt.instructions, action);
  });

  list.addEventListener("click", (event) => {
    const button = event.target.closest("[data-canned-prompt]");
    if (button) choose(button.dataset.cannedPrompt);
  });

  // -- Keyboard ---------------------------------------------------------------------

  function move(from, step) {
    const all = [filter].concat(items());
    const at = all.indexOf(from);
    const next =
      all[Math.max(0, Math.min(all.length - 1, (at < 0 ? 0 : at) + step))];
    if (next) next.focus();
  }

  toggle.addEventListener("keydown", (event) => {
    if (
      event.key === "Enter" ||
      event.key === " " ||
      event.key === "Spacebar"
    ) {
      event.preventDefault();
      isOpen() ? close(true) : open();
    } else if (event.key === "ArrowDown" && !isOpen()) {
      event.preventDefault();
      open();
    }
  });
  toggle.addEventListener("click", (event) => {
    // A keyboard press is handled above; this is the pointer
    if (event.detail === 0 && event.isTrusted) return;
    isOpen() ? close(false) : open();
  });

  menu.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      close(true);
    } else if (event.key === "ArrowDown") {
      event.preventDefault();
      move(document.activeElement, 1);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      move(document.activeElement, -1);
    } else if (
      (event.key === "Enter" || event.key === " ") &&
      event.target.matches("[data-canned-prompt]")
    ) {
      event.preventDefault();
      choose(event.target.dataset.cannedPrompt);
    }
  });

  filter.addEventListener("input", applyFilter);

  document.addEventListener("click", (event) => {
    if (isOpen() && !event.target.closest("#canned-picker")) close(false);
  });
})();
