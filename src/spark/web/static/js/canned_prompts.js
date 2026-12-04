// The canned prompts page (SC13, SC14): System, My Canned Prompts and Shared, folders as a
// tree, create and edit, move between folders, and the share and transfer dialogs of the
// skills page. Every decision is the server's; this page only offers what the list says
// the user may do (can_edit, can_manage, can_manage_system, sharing).

const CP_API = "/api/canned-prompts";
const CP_ROLE_WORDS = {
  reader: "Read-only",
  modifier: "Modifier",
  owner: "Owner",
};

let cpData = null;
let cpPrompts = {}; // id -> prompt entry
let cpFolders = {}; // id -> folder node (with its section)
let cpEditing = null; // { id } for an edit, { section } for a new prompt
let cpFolderEditing = null;
let cpMoving = null; // { kind: 'prompt' | 'folder', id, section }
let cpDeletingFolder = null;
let cpSharing = null;
let cpSharePeople = [];
let cpTransferring = null;
let cpFound = [];

document.addEventListener("DOMContentLoaded", () => {
  loadPrompts();
  loadSuggestPreference();
  const text = document.getElementById("cp-prompt-text");
  if (text) text.addEventListener("input", countInstructions);
});

// "Suggest canned prompts" (SC17): whether the assistant may offer to save a request the
// user keeps repeating. The user's own preference; an explicit request works either way.
async function loadSuggestPreference() {
  const box = document.getElementById("cp-suggest");
  if (!box) return;
  const result = await cpSend("GET", "/api/canned-prompts/preferences");
  if (!result.ok) return;
  box.checked = result.data.suggest === true;
  box.disabled = false;
  box.addEventListener("change", async () => {
    const wanted = box.checked;
    box.disabled = true;
    const saved = await cpChange("POST", "/api/canned-prompts/preferences", {
      suggest: wanted,
    });
    if (saved) {
      box.checked = saved.suggest === true;
      AppToast.success(
        "Saved",
        wanted ? "Canned prompt suggestions are on." : "Canned prompt suggestions are off.",
      );
    } else {
      box.checked = !wanted;
    }
    box.disabled = false;
  });
}

// Text for HTML and for quoted attributes alike (titles and names are the user's own).
function escapeHtml(text) {
  return (text === null || text === undefined ? "" : String(text))
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function cpBadge(text) {
  return `<span class="badge ms-2" style="background: var(--app-bg-secondary); color: var(--app-text-muted); border: 1px solid var(--app-border);">${escapeHtml(text)}</span>`;
}

function cpEmpty(text) {
  return `<p class="mb-0" style="color: var(--app-text-muted); font-size: 0.875rem;">${escapeHtml(text)}</p>`;
}

async function cpSend(method, url, body) {
  const options = { method, headers: { "Content-Type": "application/json" } };
  if (body !== undefined) options.body = JSON.stringify(body);
  const resp = await fetch(url, options);
  const data = await resp.json().catch(() => ({}));
  return { ok: resp.ok, status: resp.status, data };
}

async function cpChange(method, url, body) {
  const result = await cpSend(method, url, body);
  if (!result.ok)
    AppToast.danger(
      "Not done",
      result.data.error || "The change could not be made.",
    );
  return result.ok ? result.data : null;
}

function cpSharedWords(summary) {
  if (!summary) return "";
  const parts = [];
  if (summary.everyone)
    parts.push(`everyone (${CP_ROLE_WORDS[summary.everyone].toLowerCase()})`);
  if (summary.people)
    parts.push(summary.people === 1 ? "1 person" : `${summary.people} people`);
  return parts.length ? `Shared with ${parts.join(" and ")}` : "";
}

// May the user change this section's folders?
function cpManagesSection(section) {
  if (section === "mine") return true;
  return section === "system" && !!(cpData && cpData.can_manage_system);
}

function cpButton(onclick, icon, label, danger) {
  const style = danger ? ' style="color: var(--app-danger);"' : "";
  return `<button class="btn btn-app-ghost btn-sm ms-1"${style} onclick="${onclick}" title="${escapeHtml(label)}" aria-label="${escapeHtml(label)}"><i class="bi ${icon}" aria-hidden="true"></i></button>`;
}

function cpPromptRow(p) {
  cpPrompts[p.id] = p;
  const title = p.title;
  const actions = [];
  if (p.can_edit)
    actions.push(cpButton(`editPrompt(${p.id})`, "bi-pencil", `Edit ${title}`));
  if (p.can_manage)
    actions.push(
      cpButton(`movePrompt(${p.id})`, "bi-folder-symlink", `Move ${title}`),
    );
  if (p.section === "mine" && cpData.sharing) {
    actions.push(
      cpButton(`sharePrompt(${p.id})`, "bi-people", `Share ${title}`),
    );
    actions.push(
      cpButton(
        `transferPrompt(${p.id})`,
        "bi-box-arrow-right",
        `Transfer ${title}`,
      ),
    );
  }
  if (p.can_manage)
    actions.push(
      cpButton(`deletePrompt(${p.id})`, "bi-trash", `Delete ${title}`, true),
    );
  let meta = "";
  if (p.section === "shared")
    meta = cpBadge(CP_ROLE_WORDS[p.role] || "Read-only");
  if (p.section === "mine" && p.shared) {
    const words = cpSharedWords(p.shared);
    if (words) meta = cpBadge(words);
  }
  const preview =
    p.instructions.length > 160
      ? `${p.instructions.slice(0, 160)}...`
      : p.instructions;
  return `<li class="d-flex align-items-start py-1" data-prompt="${p.id}">
        <i class="bi bi-chat-square-text me-2 mt-1" aria-hidden="true"></i>
        <div class="flex-grow-1" style="min-width: 0;">
            <div><strong>${escapeHtml(title)}</strong>${meta}</div>
            <div style="color: var(--app-text-muted); font-size: 0.8125rem; white-space: pre-wrap; overflow-wrap: anywhere;">${escapeHtml(preview)}</div>
        </div>
        <div class="text-nowrap">${actions.join("")}</div>
    </li>`;
}

function cpFolderRow(folder, section, depth) {
  cpFolders[folder.id] = { ...folder, section, depth };
  const name = folder.name;
  const actions = [];
  if (cpManagesSection(section)) {
    if (depth < cpData.limits.folder_depth) {
      actions.push(
        cpButton(
          `newFolder('${section}', ${folder.id})`,
          "bi-folder-plus",
          `New folder in ${name}`,
        ),
      );
    }
    actions.push(
      cpButton(
        `newPrompt('${section}', ${folder.id})`,
        "bi-plus-lg",
        `New prompt in ${name}`,
      ),
    );
    actions.push(
      cpButton(`renameFolder(${folder.id})`, "bi-pencil", `Rename ${name}`),
    );
    actions.push(
      cpButton(`moveFolder(${folder.id})`, "bi-folder-symlink", `Move ${name}`),
    );
    actions.push(
      cpButton(
        `deleteFolder(${folder.id})`,
        "bi-trash",
        `Delete ${name}`,
        true,
      ),
    );
  }
  const inner =
    folder.folders.map((f) => cpFolderRow(f, section, depth + 1)).join("") +
    folder.prompts.map(cpPromptRow).join("");
  return `<li data-folder="${folder.id}">
        <details open>
            <summary class="d-flex align-items-center py-1">
                <i class="bi bi-folder me-2" aria-hidden="true"></i>
                <span class="flex-grow-1">${escapeHtml(name)}</span>
                <span class="text-nowrap">${actions.join("")}</span>
            </summary>
            <ul class="list-unstyled ms-4 mb-0">${inner || `<li>${cpEmpty("Empty folder.")}</li>`}</ul>
        </details>
    </li>`;
}

function cpTree(section, key, emptyText) {
  const body =
    section.folders.map((f) => cpFolderRow(f, key, 1)).join("") +
    section.prompts.map(cpPromptRow).join("");
  return body
    ? `<ul class="list-unstyled mb-0">${body}</ul>`
    : cpEmpty(emptyText);
}

function cpShared(shared) {
  if (!shared.owners.length)
    return cpEmpty("No canned prompts are shared with you.");
  return shared.owners
    .map(
      (owner) => `
        <div class="mb-2" data-owner="${escapeHtml(owner.owner_guid)}">
            <div style="color: var(--app-text-muted); font-size: 0.8125rem;">From ${escapeHtml(owner.owner || "another user")}</div>
            <ul class="list-unstyled ms-2 mb-0">${owner.prompts.map(cpPromptRow).join("")}</ul>
        </div>`,
    )
    .join("");
}

async function loadPrompts() {
  const resp = await fetch(CP_API, { headers: { Accept: "application/json" } });
  if (!resp.ok) {
    document.getElementById("cp-system").innerHTML = cpEmpty(
      "Canned prompts could not be loaded.",
    );
    return;
  }
  cpData = await resp.json();
  cpPrompts = {};
  cpFolders = {};
  const limits = cpData.limits;
  document.getElementById("cp-limits").textContent =
    `A title is at most ${limits.title} characters and instructions at most ${limits.instructions.toLocaleString("en-AU")}. Folders nest up to ${limits.folder_depth} levels deep.`;
  document
    .getElementById("cp-system-actions")
    .classList.toggle("d-none", !cpData.can_manage_system);
  document.getElementById("cp-system").innerHTML = cpTree(
    cpData.system,
    "system",
    "No System prompts.",
  );
  document.getElementById("cp-mine").innerHTML = cpTree(
    cpData.mine,
    "mine",
    "You have no canned prompts yet.",
  );
  const sharing = !!cpData.shared;
  document
    .getElementById("cp-shared-section")
    .classList.toggle("d-none", !sharing);
  document.getElementById("cp-shared").innerHTML = sharing
    ? cpShared(cpData.shared)
    : "";
}

function cpShow(id) {
  bootstrap.Modal.getOrCreateInstance(document.getElementById(id)).show();
}
function cpHide(id) {
  bootstrap.Modal.getOrCreateInstance(document.getElementById(id)).hide();
}

// The folders of one section as select options, indented by depth. ``skip`` leaves out a
// folder and everything below it (a folder never moves into itself).
function cpFolderOptions(section, selected, skip, maxDepth) {
  const options = [`<option value="">Top level</option>`];
  const walk = (folders, depth) => {
    for (const f of folders) {
      if (f.id === skip) continue;
      if (!maxDepth || depth <= maxDepth) {
        const pad = "  ".repeat(depth - 1);
        options.push(
          `<option value="${f.id}" ${f.id === selected ? "selected" : ""}>${pad}${escapeHtml(f.name)}</option>`,
        );
      }
      walk(f.folders, depth + 1);
    }
  };
  walk(cpData[section].folders, 1);
  return options.join("");
}

function countInstructions() {
  const text = document.getElementById("cp-prompt-text").value;
  const limit = cpData ? cpData.limits.instructions : 0;
  document.getElementById("cp-prompt-count").textContent =
    `${text.length.toLocaleString("en-AU")} of ${limit.toLocaleString("en-AU")} characters`;
}

// -- Prompts ---------------------------------------------------------------------------------

function newPrompt(section, folderId) {
  cpEditing = { section };
  document.getElementById("cp-prompt-title").textContent =
    section === "system" ? "New System prompt" : "New prompt";
  document.getElementById("cp-prompt-name").value = "";
  document.getElementById("cp-prompt-text").value = "";
  document.getElementById("cp-prompt-folder-row").classList.remove("d-none");
  document.getElementById("cp-prompt-folder").innerHTML = cpFolderOptions(
    section,
    folderId,
    null,
    0,
  );
  countInstructions();
  cpShow("cpPromptModal");
}

function editPrompt(id) {
  const p = cpPrompts[id];
  if (!p) return;
  cpEditing = { id };
  document.getElementById("cp-prompt-title").textContent = `Edit ${p.title}`;
  document.getElementById("cp-prompt-name").value = p.title;
  document.getElementById("cp-prompt-text").value = p.instructions;
  document.getElementById("cp-prompt-folder-row").classList.add("d-none");
  countInstructions();
  cpShow("cpPromptModal");
}

async function savePrompt() {
  const title = document.getElementById("cp-prompt-name").value;
  const instructions = document.getElementById("cp-prompt-text").value;
  let done;
  if (cpEditing && cpEditing.id) {
    done = await cpChange("PATCH", `${CP_API}/${cpEditing.id}`, {
      title,
      instructions,
    });
  } else {
    const folder = document.getElementById("cp-prompt-folder").value;
    done = await cpChange("POST", CP_API, {
      title,
      instructions,
      folder_id: folder ? Number(folder) : null,
      system: cpEditing && cpEditing.section === "system",
    });
  }
  if (done) {
    cpHide("cpPromptModal");
    loadPrompts();
  }
}

async function deletePrompt(id) {
  const p = cpPrompts[id];
  if (!p || !confirm(`Delete "${p.title}"?`)) return;
  if (await cpChange("DELETE", `${CP_API}/${id}`)) loadPrompts();
}

function movePrompt(id) {
  const p = cpPrompts[id];
  if (!p) return;
  cpMoving = { kind: "prompt", id, section: p.section };
  document.getElementById("cp-move-title").textContent = `Move ${p.title}`;
  document.getElementById("cp-move-target").innerHTML = cpFolderOptions(
    p.section,
    p.folder_id,
    null,
    0,
  );
  cpShow("cpMoveModal");
}

// -- Folders ---------------------------------------------------------------------------------

function newFolder(section, parentId) {
  cpFolderEditing = { section, parentId };
  document.getElementById("cp-folder-title").textContent =
    section === "system" ? "New System folder" : "New folder";
  document.getElementById("cp-folder-name").value = "";
  cpShow("cpFolderModal");
}

function renameFolder(id) {
  const f = cpFolders[id];
  if (!f) return;
  cpFolderEditing = { id };
  document.getElementById("cp-folder-title").textContent = `Rename ${f.name}`;
  document.getElementById("cp-folder-name").value = f.name;
  cpShow("cpFolderModal");
}

async function saveFolder() {
  const name = document.getElementById("cp-folder-name").value;
  let done;
  if (cpFolderEditing && cpFolderEditing.id) {
    done = await cpChange("PATCH", `${CP_API}/folders/${cpFolderEditing.id}`, {
      name,
    });
  } else {
    done = await cpChange("POST", `${CP_API}/folders`, {
      name,
      parent_id: cpFolderEditing ? cpFolderEditing.parentId : null,
      system: !!cpFolderEditing && cpFolderEditing.section === "system",
    });
  }
  if (done) {
    cpHide("cpFolderModal");
    loadPrompts();
  }
}

function moveFolder(id) {
  const f = cpFolders[id];
  if (!f) return;
  cpMoving = { kind: "folder", id, section: f.section };
  document.getElementById("cp-move-title").textContent = `Move ${f.name}`;
  document.getElementById("cp-move-target").innerHTML = cpFolderOptions(
    f.section,
    f.parent_id,
    id,
    cpData.limits.folder_depth - 1,
  );
  cpShow("cpMoveModal");
}

async function saveMove() {
  if (!cpMoving) return;
  const target = document.getElementById("cp-move-target").value;
  const value = target ? Number(target) : null;
  const done =
    cpMoving.kind === "prompt"
      ? await cpChange("POST", `${CP_API}/${cpMoving.id}/move`, {
          folder_id: value,
        })
      : await cpChange("POST", `${CP_API}/folders/${cpMoving.id}/move`, {
          parent_id: value,
        });
  if (done) {
    cpHide("cpMoveModal");
    loadPrompts();
  }
}

// Delete a folder: an empty one after a confirmation; one that holds prompts or folders
// asks (the server answers 409) whether to move them up a level or delete them all.
async function deleteFolder(id) {
  const f = cpFolders[id];
  if (!f) return;
  const empty = !f.folders.length && !f.prompts.length;
  if (empty && !confirm(`Delete the folder "${f.name}"?`)) return;
  const result = await cpSend("DELETE", `${CP_API}/folders/${id}`);
  if (result.ok) {
    loadPrompts();
    return;
  }
  if (result.status !== 409 || !result.data.choices) {
    AppToast.danger(
      "Not done",
      result.data.error || "The folder could not be deleted.",
    );
    return;
  }
  cpDeletingFolder = f;
  const parts = [];
  if (result.data.prompts)
    parts.push(
      result.data.prompts === 1 ? "1 prompt" : `${result.data.prompts} prompts`,
    );
  if (result.data.folders)
    parts.push(
      result.data.folders === 1 ? "1 folder" : `${result.data.folders} folders`,
    );
  document.getElementById("cp-folder-delete-name").textContent = f.name;
  document.getElementById("cp-folder-delete-holds").textContent =
    `This folder holds ${parts.join(" and ")}.`;
  cpShow("cpFolderDeleteModal");
}

async function confirmFolderDelete(contents) {
  if (!cpDeletingFolder) return;
  const url = `${CP_API}/folders/${cpDeletingFolder.id}?contents=${encodeURIComponent(contents)}`;
  if (await cpChange("DELETE", url)) {
    cpDeletingFolder = null;
    cpHide("cpFolderDeleteModal");
    loadPrompts();
  }
}

// -- Sharing and transfer (server) ------------------------------------------------------------

async function sharePrompt(id) {
  cpSharing = cpPrompts[id];
  if (!cpSharing) return;
  document.getElementById("cp-share-name").textContent = cpSharing.title;
  document.getElementById("cp-share-search").value = "";
  document.getElementById("cp-share-results").innerHTML = "";
  await loadShares();
  cpShow("cpShareModal");
}

async function loadShares() {
  const resp = await fetch(`${CP_API}/${cpSharing.id}/shares`, {
    headers: { Accept: "application/json" },
  });
  if (!resp.ok) return;
  const data = await resp.json();
  cpSharePeople = data.people;
  document.getElementById("cp-share-everyone").value = data.everyone || "";
  document.getElementById("cp-share-people").innerHTML = data.people
    .map(
      (p, i) => `
        <li class="d-flex align-items-center gap-2 mb-1">
            <span class="flex-grow-1">${escapeHtml(p.name)}</span>
            <select class="form-select form-select-sm" style="width: auto;" aria-label="Role of ${escapeHtml(p.name)}"
                    onchange="changeRole(${i}, this.value)">
                <option value="reader" ${p.role === "reader" ? "selected" : ""}>Read-only</option>
                <option value="modifier" ${p.role === "modifier" ? "selected" : ""}>Modifier</option>
            </select>
            <button class="btn btn-app-ghost btn-sm" style="color: var(--app-danger);" aria-label="Remove ${escapeHtml(p.name)}"
                    onclick="removeShare(${i})"><i class="bi bi-x-lg" aria-hidden="true"></i></button>
        </li>`,
    )
    .join("");
}

async function setEveryone(role) {
  const ok = role
    ? await cpChange("POST", `${CP_API}/${cpSharing.id}/share`, {
        everyone: true,
        role,
      })
    : await cpChange("POST", `${CP_API}/${cpSharing.id}/unshare`, {
        everyone: true,
      });
  if (ok) {
    loadShares();
    loadPrompts();
  }
}

async function changeRole(index, role) {
  const person = cpSharePeople[index];
  if (
    person &&
    (await cpChange("POST", `${CP_API}/${cpSharing.id}/share`, {
      user_guid: person.user_guid,
      role,
    }))
  )
    loadShares();
}

async function removeShare(index) {
  const person = cpSharePeople[index];
  if (
    person &&
    (await cpChange("POST", `${CP_API}/${cpSharing.id}/unshare`, {
      user_guid: person.user_guid,
    }))
  ) {
    loadShares();
    loadPrompts();
  }
}

// The people search of conversation sharing: active users by name or email.
let cpSearchTimer = null;
function searchPeople(query, purpose) {
  clearTimeout(cpSearchTimer);
  const list = document.getElementById(
    purpose === "share" ? "cp-share-results" : "cp-transfer-results",
  );
  if (query.trim().length < 2) {
    list.innerHTML = "";
    return;
  }
  cpSearchTimer = setTimeout(async () => {
    const resp = await fetch(
      `/conversations/api/people?q=${encodeURIComponent(query.trim())}`,
      { headers: { Accept: "application/json" } },
    );
    cpFound = resp.ok ? await resp.json() : [];
    list.innerHTML =
      cpFound
        .map(
          (p, i) => `
            <li class="list-group-item list-group-item-action" role="button" tabindex="0" onclick="pickPerson(${i}, '${purpose}')">
                ${escapeHtml(p.name)} <span style="color: var(--app-text-muted); font-size: 0.8125rem;">${escapeHtml(p.email)}</span>
            </li>`,
        )
        .join("") ||
      '<li class="list-group-item" style="color: var(--app-text-muted);">Nobody found.</li>';
  }, 250);
}

async function pickPerson(index, purpose) {
  const person = cpFound[index];
  if (!person) return;
  if (purpose === "share") {
    const role = document.getElementById("cp-share-role").value;
    if (
      await cpChange("POST", `${CP_API}/${cpSharing.id}/share`, {
        user_id: person.id,
        role,
      })
    ) {
      document.getElementById("cp-share-search").value = "";
      document.getElementById("cp-share-results").innerHTML = "";
      loadShares();
      loadPrompts();
    }
    return;
  }
  if (
    !confirm(
      `Transfer "${cpTransferring.title}" to ${person.name}? You will keep access as a modifier.`,
    )
  )
    return;
  if (
    await cpChange("POST", `${CP_API}/${cpTransferring.id}/transfer`, {
      user_id: person.id,
    })
  ) {
    cpHide("cpTransferModal");
    AppToast.success(
      "Transferred",
      `"${cpTransferring.title}" now belongs to ${person.name}.`,
    );
    loadPrompts();
  }
}

function transferPrompt(id) {
  cpTransferring = cpPrompts[id];
  if (!cpTransferring) return;
  document.getElementById("cp-transfer-name").textContent =
    cpTransferring.title;
  document.getElementById("cp-transfer-search").value = "";
  document.getElementById("cp-transfer-results").innerHTML = "";
  cpShow("cpTransferModal");
}
