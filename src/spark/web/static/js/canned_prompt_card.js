/**
 * Spark: the card for a canned prompt the model proposes (SC16, SC17).
 *
 * propose_canned_prompt answers with a card line ("[spark-canned-prompt] {folder_id,
 * folder, new_folder}") and writes nothing. The title and instructions are the call's own
 * input, which the page has from the tool call (its params while streaming, its input in
 * the history); the line carries only the folder SPARK matched or the new folder it offers.
 *
 * The card shows the title, the folder and the instructions, all editable, with Save and
 * Dismiss. Save is the ordinary create route, as the signed-in user, with the page's CSRF
 * token (csrf.js): POST /api/canned-prompts/folders first when the card offers a new
 * folder, then POST /api/canned-prompts. Dismiss records nothing; the card closes. The
 * model is never told which was chosen. A card drawn again from the history shows Saved
 * when a prompt of the user's own has the same title and instructions.
 *
 * Everything the card shows is set as text or as a field's value, never as markup.
 * chat.js calls SparkCannedPromptCard.fill(slot, input, resultText). The logic part (no
 * DOM) exports itself under Node for tests.
 */
(function (root) {
  "use strict";

  const MARKER = "[spark-canned-prompt]";
  const TOOL = "propose_canned_prompt";
  const API = "/api/canned-prompts";
  const STYLES = "/static/css/canned_prompt_card.css";
  const TOP = "";
  const NEW = "new";
  const LIMITS = { title: 200, instructions: 20000, folder_name: 100 };

  // -- Logic ----------------------------------------------------------------------

  /** The folder a proposal's result line carries, or null when there is no card. */
  function parse(text) {
    const lines = String(text || "").split("\n");
    for (const line of lines) {
      if (!line.startsWith(MARKER)) continue;
      try {
        const data = JSON.parse(line.slice(MARKER.length).trim());
        if (!data || typeof data !== "object" || Array.isArray(data))
          return null;
        const id = data.folder_id;
        return {
          folder_id: Number.isInteger(id) && id > 0 ? id : null,
          folder: typeof data.folder === "string" ? data.folder : null,
          new_folder:
            typeof data.new_folder === "string" && data.new_folder.trim()
              ? data.new_folder.trim()
              : null,
        };
      } catch (err) {
        return null;
      }
    }
    return null;
  }

  /** The draft the card starts from: the call's input and the folder from its result. */
  function draft(input, ref) {
    const given = input && typeof input === "object" ? input : {};
    return {
      title: String(given.title || "").trim(),
      instructions: String(given.instructions || ""),
      folder_id: ref ? ref.folder_id : null,
      new_folder: ref ? ref.new_folder : null,
    };
  }

  /** Each of the user's own folders with its path ("Work/Reports"), sorted by path. */
  function folderOptions(mine) {
    const out = [];
    function walk(folders, prefix) {
      (folders || []).forEach((f) => {
        const path = prefix ? `${prefix}/${f.name}` : String(f.name || "");
        out.push({ id: f.id, path });
        walk(f.folders, path);
      });
    }
    walk(mine && mine.folders, "");
    return out.sort((a, b) =>
      a.path.localeCompare(b.path, undefined, { sensitivity: "base" }),
    );
  }

  /** Whether one of the user's own prompts already holds this title and these instructions. */
  function alreadySaved(mine, title, instructions) {
    const found = [];
    (function walk(section) {
      if (!section) return;
      (section.prompts || []).forEach((p) => found.push(p));
      (section.folders || []).forEach(walk);
    })(mine);
    return found.some(
      (p) => p.title === title && p.instructions === instructions,
    );
  }

  /** What is wrong with the edited fields, or '' when they can be saved. */
  function problem(fields, limits) {
    const max = Object.assign({}, LIMITS, limits || {});
    const title = String(fields.title || "").trim();
    if (!title) return "Give the prompt a title.";
    if (title.length > max.title)
      return `A title is at most ${max.title} characters.`;
    const text = String(fields.instructions || "");
    if (!text.trim()) return "Write the prompt's instructions.";
    if (text.length > max.instructions) {
      return `Instructions are at most ${max.instructions.toLocaleString("en-AU")} characters.`;
    }
    if (fields.folder === NEW) {
      const name = String(fields.new_folder || "").trim();
      if (!name) return "Give the new folder a name.";
      if (name.length > max.folder_name)
        return `A folder name is at most ${max.folder_name} characters.`;
    }
    return "";
  }

  const logic = {
    MARKER,
    TOOL,
    NEW,
    TOP,
    parse,
    draft,
    folderOptions,
    alreadySaved,
    problem,
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = logic;
    return;
  }

  // -- The page -------------------------------------------------------------------

  let counter = 0;

  function ensureStyles() {
    if (document.getElementById("canned-prompt-card-css")) return;
    const link = document.createElement("link");
    link.id = "canned-prompt-card-css";
    link.rel = "stylesheet";
    link.href = STYLES;
    document.head.appendChild(link);
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function field(card, labelText, control) {
    const id = `${card.id}-${control.name}`;
    control.id = id;
    const wrap = el("div", "canned-card-field");
    const label = el("label", "canned-card-label", labelText);
    label.htmlFor = id;
    wrap.appendChild(label);
    wrap.appendChild(control);
    return wrap;
  }

  function done(card, state, text, link) {
    card.dataset.state = state;
    const form = card.querySelector("form");
    if (form) form.remove();
    const note = card.querySelector(".canned-card-state");
    note.textContent = text;
    if (link) {
      const a = el("a", "canned-card-link", "Open canned prompts");
      a.href = "/canned-prompts";
      note.appendChild(document.createTextNode(" "));
      note.appendChild(a);
    }
  }

  async function getJson(url) {
    const resp = await fetch(url, { headers: { Accept: "application/json" } });
    if (!resp.ok) throw new Error(String(resp.status));
    return resp.json();
  }

  async function post(url, body) {
    const resp = await fetch(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify(body),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(String(data.error || "That did not work."));
    return data;
  }

  function form(card, start, listing) {
    const limits = (listing && listing.limits) || LIMITS;
    const options = folderOptions(listing && listing.mine);
    const box = el("form", "canned-card-form");
    box.noValidate = true;

    const title = el("input", "form-control form-control-sm");
    title.name = "title";
    title.value = start.title;
    title.maxLength = limits.title;
    title.autocomplete = "off";
    box.appendChild(field(card, "Title", title));

    const folder = el("select", "form-select form-select-sm");
    folder.name = "folder";
    const top = el("option", "", "No folder (top level)");
    top.value = TOP;
    folder.appendChild(top);
    options.forEach((o) => {
      const option = el("option", "", o.path);
      option.value = String(o.id);
      folder.appendChild(option);
    });
    const fresh = el(
      "option",
      "",
      start.new_folder ? `New folder: ${start.new_folder}` : "New folder",
    );
    fresh.value = NEW;
    folder.appendChild(fresh);
    if (start.new_folder) folder.value = NEW;
    else if (start.folder_id && options.some((o) => o.id === start.folder_id))
      folder.value = String(start.folder_id);
    else folder.value = TOP;
    box.appendChild(field(card, "Folder", folder));

    const newName = el("input", "form-control form-control-sm");
    newName.name = "new_folder";
    newName.value = start.new_folder || "";
    newName.maxLength = limits.folder_name;
    newName.autocomplete = "off";
    const newRow = field(card, "New folder name", newName);
    newRow.classList.add("canned-card-new-folder");
    newRow.hidden = folder.value !== NEW;
    box.appendChild(newRow);
    folder.addEventListener("change", () => {
      newRow.hidden = folder.value !== NEW;
    });

    const text = el("textarea", "form-control form-control-sm");
    text.name = "instructions";
    text.rows = 6;
    text.value = start.instructions;
    text.maxLength = limits.instructions;
    box.appendChild(field(card, "Instructions", text));

    const message = el("div", "canned-card-message");
    message.setAttribute("role", "alert");
    box.appendChild(message);

    const row = el("div", "canned-card-actions");
    const save = el("button", "btn btn-sm btn-primary", "Save");
    save.type = "submit";
    save.dataset.action = "save";
    const dismiss = el("button", "btn btn-sm btn-outline-secondary", "Dismiss");
    dismiss.type = "button";
    dismiss.dataset.action = "dismiss";
    row.appendChild(save);
    row.appendChild(dismiss);
    box.appendChild(row);

    dismiss.addEventListener("click", () => {
      done(card, "dismissed", "Dismissed. Nothing was saved.");
    });
    box.addEventListener("submit", async (event) => {
      event.preventDefault();
      const fields = {
        title: title.value,
        instructions: text.value,
        folder: folder.value,
        new_folder: newName.value,
      };
      const wrong = problem(fields, limits);
      if (wrong) {
        message.textContent = wrong;
        return;
      }
      message.textContent = "";
      box.querySelectorAll("button, input, select, textarea").forEach((c) => {
        c.disabled = true;
      });
      try {
        let folderId = null;
        if (folder.value === NEW) {
          const made = await post(`${API}/folders`, {
            name: newName.value.trim(),
          });
          folderId = made.id;
        } else if (folder.value !== TOP) {
          folderId = Number(folder.value);
        }
        await post(API, {
          title: title.value.trim(),
          instructions: text.value,
          folder_id: folderId,
        });
        done(card, "saved", "Saved to My Canned Prompts.", true);
      } catch (err) {
        box.querySelectorAll("button, input, select, textarea").forEach((c) => {
          c.disabled = false;
        });
        message.textContent = `Not saved: ${err && err.message ? err.message : "that did not work."}`;
      }
    });
    return box;
  }

  /**
   * Fill ``slot`` (a message wrapper chat.js placed) with the card for one proposal:
   * ``input`` is the tool call's input, ``text`` its result.
   */
  async function fill(slot, input, text) {
    const ref = parse(text);
    const start = draft(input, ref);
    if (!slot || !ref || !start.title) {
      if (slot && slot.parentNode) slot.parentNode.removeChild(slot);
      return null;
    }
    ensureStyles();
    counter += 1;
    const card = el("section", "canned-card");
    card.id = `canned-card-${counter}`;
    card.dataset.state = "pending";
    card.setAttribute("aria-label", "Proposed canned prompt");
    const header = el("div", "canned-card-header");
    header.appendChild(el("i", "bi bi-bookmark-plus canned-card-icon"));
    header.appendChild(
      el("span", "canned-card-title", "Proposed canned prompt"),
    );
    card.appendChild(header);
    const state = el(
      "div",
      "canned-card-state",
      "Nothing is saved unless you press Save.",
    );
    state.setAttribute("role", "status");
    card.appendChild(state);
    slot.appendChild(card);
    let listing = null;
    try {
      listing = await getJson(API);
    } catch (err) {
      listing = null;
    }
    if (
      listing &&
      alreadySaved(listing.mine, start.title, start.instructions)
    ) {
      card.appendChild(el("div", "canned-card-saved-title", start.title));
      done(card, "saved", "Saved to My Canned Prompts.", true);
      return card;
    }
    card.appendChild(form(card, start, listing));
    return card;
  }

  root.SparkCannedPromptCard = Object.assign({}, logic, { fill });
})(typeof window !== "undefined" ? window : this);
