/**
 * Spark — Chat message rendering and interaction logic
 * Handles message display, tool call visualization, and UI controls.
 */

const TOOL_RESULTS_MARKER = '[TOOL_RESULTS]';
// The tool that shows a document in the preview pane; its results carry a card.
const PREVIEW_TOOL = 'show_document';
// The tools that keep an artefact whose result carries a card: a chart or a diagram (drawn
// by charts.js) and a ZIP archive from create_zip (a download card, drawn by preview.js).
const ARTEFACT_TOOLS = new Set(['create_chart', 'create_diagram', 'create_zip', 'create_table']);
// Tool use ids of show_document, create_chart, create_diagram and create_zip calls seen in
// the history being drawn.
let _previewToolUses = new Set();

function _isCardTool(name) {
    return name === PREVIEW_TOOL || ARTEFACT_TOOLS.has(name);
}

// Project tools (PC17, PC18): their results carry a project card, drawn by
// project_cards.js, loaded the first time a card appears.
const PROJECT_TOOLS = new Set(['create_project', 'suggest_project', 'update_project', 'move_conversation_to_project']);
function _projectCard(text) {
    const container = document.getElementById('chat-messages');
    if (!container || String(text || '').indexOf('[spark-project-card]') === -1) return;
    const slot = document.createElement('div');
    slot.className = 'chat-message-wrapper assistant project-card-wrapper';
    container.appendChild(slot);
    const draw = () => window.SparkProjectCards && SparkProjectCards.fill(slot, text);
    if (window.SparkProjectCards) return draw();
    let script = document.getElementById('project-cards-js');
    if (!script) {
        script = Object.assign(document.createElement('script'), { id: 'project-cards-js', src: '/static/js/project_cards.js' });
        document.head.appendChild(script);
    }
    script.addEventListener('load', draw);
}

// A canned prompt the model proposes (SC16, SC17): its result carries only the folder, the
// title and instructions are the call's own input (kept here by tool use id), and
// canned_prompt_card.js draws the card. Nothing is saved unless the user presses Save.
const CANNED_PROMPT_TOOL = 'propose_canned_prompt';
const _cannedPromptInputs = new Map();
function _cannedPromptCard(toolUseId, text) {
    const container = document.getElementById('chat-messages');
    if (!container || !window.SparkCannedPromptCard || !_cannedPromptInputs.has(toolUseId)) return;
    if (!SparkCannedPromptCard.parse(text)) return;
    const slot = document.createElement('div');
    slot.className = 'chat-message-wrapper assistant canned-card-wrapper';
    container.appendChild(slot);
    SparkCannedPromptCard.fill(slot, _cannedPromptInputs.get(toolUseId), text);
}

// Buttons the model placed with add_buttons (TB6): its result carries the set's id, and
// buttons.js draws the set under the reply that follows in the same turn.
const BUTTONS_TOOL = 'add_buttons';
let _pendingButtonSlots = [];
function _buttonSet(text) {
    const container = document.getElementById('chat-messages');
    if (!container || !window.SparkButtons || !SparkButtons.parse(text)) return;
    const slot = document.createElement('div');
    slot.className = 'chat-message-wrapper assistant spark-buttons-wrapper';
    container.appendChild(slot);
    _pendingButtonSlots.push(slot);
    SparkButtons.fill(slot, text);
}
// The reply has been drawn: the turn's button sets move under it.
function _placeButtonsUnder(wrapper) {
    if (!wrapper || !_pendingButtonSlots.length) return;
    let after = wrapper;
    _pendingButtonSlots.forEach(slot => {
        if (!slot.parentNode) return;
        after.after(slot);
        after = slot;
    });
    _pendingButtonSlots = [];
}
// A reply button's label, sent as the user's message through the normal send path.
window.sparkSendReply = function (message) {
    const input = document.getElementById('chat-input');
    const form = document.getElementById('chat-form');
    if (!input || !form || !message) return;
    input.value = message;
    form.dispatchEvent(new Event('submit'));
};

// Draw a card: a chart or diagram in the message (charts.js), else a document card.
function _drawCard(card) {
    if (window.SparkTables && SparkTables.isTable(card)) return SparkTables.appendCard(card);  // a table (tables.js)
    if (window.SparkCharts && SparkCharts.isArtefact(card)) return SparkCharts.appendCard(card);
    return window.SparkPreview ? SparkPreview.appendCard(card) : null;
}

// Running token totals
let totalTokensIn = 0;
let totalTokensOut = 0;
let totalCacheRead = 0;
let totalCacheCreate = 0;

function updateTokenDisplay(inputTokens, outputTokens, cacheRead, cacheCreate) {
    totalTokensIn += inputTokens || 0;
    totalTokensOut += outputTokens || 0;
    const inEl = document.getElementById('tc-in');
    const outEl = document.getElementById('tc-out');
    if (inEl) inEl.textContent = totalTokensIn.toLocaleString();
    if (outEl) outEl.textContent = totalTokensOut.toLocaleString();

    // Update cache stats if present
    if (cacheRead || cacheCreate) {
        totalCacheRead += cacheRead || 0;
        totalCacheCreate += cacheCreate || 0;
        const cacheEl = document.getElementById('tc-cache');
        const readEl = document.getElementById('tc-cache-read');
        const createEl = document.getElementById('tc-cache-create');
        const savingsEl = document.getElementById('tc-cache-savings');
        if (cacheEl) cacheEl.style.display = '';
        if (readEl) readEl.textContent = totalCacheRead.toLocaleString();
        if (createEl) createEl.textContent = totalCacheCreate.toLocaleString();

        // Calculate cost savings percentage
        // Without cache: all tokens at full price
        // With cache: uncached at full, cache_read at 10%, cache_create at 125%
        if (savingsEl && (totalCacheRead > 0 || totalCacheCreate > 0)) {
            const withoutCache = totalTokensIn + totalCacheRead + totalCacheCreate;
            const withCache = totalTokensIn + (totalCacheRead * 0.1) + (totalCacheCreate * 1.25);
            const savingsPct = withoutCache > 0 ? ((1 - withCache / withoutCache) * 100) : 0;
            if (savingsPct > 0) {
                savingsEl.textContent = `(${Math.round(savingsPct)}% saved)`;
                savingsEl.style.display = '';
            }
        }
    }
}

function localTime() {
    return new Date().toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
}

function clearEmptyState() {
    const container = document.getElementById('chat-messages');
    const empty = container.querySelector('.chat-empty-state');
    if (empty) empty.remove();
}


/* ==========================================================================
   1. Chat History
   ========================================================================== */

let _loadingHistory = false;
let _historyLoaded = false;

async function loadChatHistory(conversationId) {
    _loadingHistory = true;
    const container = document.getElementById('chat-messages');
    // A reload after another member's turn opens the documents it showed.
    if (window.SparkPreview) SparkPreview.beginHistory(!_historyLoaded);
    _historyLoaded = true;
    _previewToolUses = new Set();
    _pendingButtonSlots = [];
    try {
        const resp = await fetch(`/chat/${conversationId}/api/history`);
        const messages = await resp.json();
        container.innerHTML = '';

        if (!messages.length) {
            if (window.SparkPreview) SparkPreview.endHistory();
            container.innerHTML = `
                <div class="chat-empty-state text-center py-5" style="color: var(--app-text-muted);">
                    <i class="bi bi-chat-dots" style="font-size: 2.5rem;"></i>
                    <p class="mt-2">Start the conversation by sending a message.</p>
                </div>`;
            if (window.SparkTurnAttach) SparkTurnAttach.redraw();
            if (window.SparkSharing && SparkSharing.redrawLive) SparkSharing.redrawLive();
            return;
        }

        messages.forEach(msg => appendMessage(msg));
        // A turn this page attached to keeps its reply so far and its status under the history,
        // and so does another member's turn this page follows
        if (window.SparkTurnAttach) SparkTurnAttach.redraw();
        if (window.SparkSharing && SparkSharing.redrawLive) SparkSharing.redrawLive();
        _loadingHistory = false;
        if (window.SparkPreview) SparkPreview.endHistory();
        scrollToBottom();

        // Load tool activity into the sidecar panel from the database
        await loadToolActivity(conversationId);
        // Load agent run history into the Agents section
        await loadAgentHistory(conversationId);
        // The panel's artefacts: the history may have added some (another member's turn)
        if (window.SparkSidecar) SparkSidecar.refresh();
    } catch (err) {
        container.innerHTML = `<div class="alert-app alert-app-danger">Failed to load history.</div>`;
    }
}

async function loadToolActivity(conversationId) {
    try {
        const resp = await fetch(`/chat/${conversationId}/api/tool-activity`);
        const transactions = await resp.json();
        if (!transactions.length) return;

        // Clear the default "No tool calls yet" placeholder
        clearToolPanel();

        // Group transactions by date
        const groups = {};
        transactions.forEach(t => {
            const dateKey = _formatToolDate(t.timestamp);
            if (!groups[dateKey]) groups[dateKey] = [];
            groups[dateKey].push(t);
        });

        // Render each date group
        Object.entries(groups).forEach(([dateKey, items]) => {
            // Pre-create the group — _addToolPanelItem will increment counts
            _ensureDateGroup(dateKey, 0);
            items.forEach(t => {
                let params = {};
                try { params = JSON.parse(t.tool_input || '{}'); } catch (e) {}
                const status = t.is_error ? 'error' : 'success';
                const result = t.tool_response || null;
                _addToolPanelItem(t.tool_name, params, status, result, t.timestamp, dateKey);
            });
        });
    } catch (err) {
        // Non-critical — sidecar just won't show history
    }
}

// The stored message being drawn: in a shared conversation its header names its sender.
let _renderingMsg = null;

function appendMessage(msg) {
    _renderingMsg = msg;
    const container = document.getElementById('chat-messages');
    const before = container ? container.children.length : 0;
    try {
        _appendMessage(msg);
    } finally {
        _renderingMsg = null;
        // Mark what the message drew, so the panel can scroll to the message an artefact came from
        if (container && msg && msg.id !== undefined && msg.id !== null) {
            for (let i = before; i < container.children.length; i++) container.children[i].dataset.messageId = String(msg.id);
        }
    }
}

function _appendMessage(msg) {
    const content = msg.content || '';
    const role = msg.role || 'user';
    const timestamp = msg.timestamp || null;

    // Tool results marker
    if (content.startsWith(TOOL_RESULTS_MARKER)) {
        try {
            const results = JSON.parse(content.substring(TOOL_RESULTS_MARKER.length));
            appendToolResults(results);
        } catch (e) {
            appendTextMessage(role, content, timestamp);
        }
        return;
    }

    // JSON content blocks (assistant with tool_use)
    if (content.startsWith('[')) {
        try {
            const blocks = JSON.parse(content);
            if (Array.isArray(blocks) && blocks.length > 0) {
                // Tool results are shown in the tool group; a document shown is a card.
                const onlyToolResults = blocks.every(b => b.type === 'tool_result');
                if (onlyToolResults) {
                    appendPreviewCards(blocks);
                    return;
                }
                blocks.forEach(b => {
                    if (b && b.type === 'tool_use' && _isCardTool(b.name) && b.id) _previewToolUses.add(b.id);
                    if (b && b.type === 'tool_use' && PROJECT_TOOLS.has(b.name) && b.id) _previewToolUses.add(b.id);
                    if (b && b.type === 'tool_use' && b.name === BUTTONS_TOOL && b.id) _previewToolUses.add(b.id);
                    if (b && b.type === 'tool_use' && b.name === CANNED_PROMPT_TOOL && b.id) _cannedPromptInputs.set(b.id, b.input || {});
                });

                // Check there's at least one meaningful block
                const hasContent = blocks.some(b =>
                    (b.type === 'text' && b.text) || (b.type === 'tool_use' && b.name)
                );
                if (hasContent) {
                    appendContentBlocks(role, blocks, timestamp, msg.reasoning);
                    return;
                }
            }
        } catch (e) {
            // Fall through to text
        }
    }

    // Compacted context
    if (
        content.startsWith('[COMPACTED CONTEXT') ||
        content.startsWith('[EMERGENCY TRUNCATION') ||
        content.startsWith('[TURN CANCELLED')
    ) {
        appendSystemMessage(content.split('\n')[0]);
        return;
    }

    // A user's message with attachments: its text, then the files as chips
    if (role === 'user' && window.SparkAttachments) {
        const attached = SparkAttachments.parse(content);
        if (attached.files.length) {
            appendTextMessage(role, attached.text, timestamp);
            SparkAttachments.decorate(_lastBubble(), attached.files);
            return;
        }
    }

    appendTextMessage(role, content, timestamp, msg.model_id || null, msg.reasoning);
}

function _toolResultText(block) {
    const content = block.content;
    if (typeof content === 'string') return content;
    if (Array.isArray(content)) {
        return content.map(part => (part && part.type === 'text' ? part.text || '' : '')).join('\n');
    }
    return '';
}

// The cards of the show_document, create_chart, create_diagram and create_zip calls whose results
// these blocks carry.
function appendPreviewCards(blocks) {
    blocks.forEach(b => { if (b && !b.is_error && _previewToolUses.has(b.tool_use_id)) _projectCard(_toolResultText(b)); });
    blocks.forEach(b => { if (b && !b.is_error && _previewToolUses.has(b.tool_use_id)) _buttonSet(_toolResultText(b)); });
    blocks.forEach(b => { if (b && !b.is_error) _cannedPromptCard(b.tool_use_id, _toolResultText(b)); });
    if (!window.SparkPreview) return;
    blocks.forEach(block => {
        if (!block || block.is_error || !_previewToolUses.has(block.tool_use_id)) return;
        const card = SparkPreview.parse(_toolResultText(block));
        if (card) _drawCard(card);
    });
}

function _lastBubble() {
    const wrappers = document.querySelectorAll('#chat-messages .chat-message-wrapper');
    const last = wrappers[wrappers.length - 1];
    return last ? last.querySelector('.chat-message') : null;
}


/* ==========================================================================
   2. Message Rendering
   ========================================================================== */

function _formatDateTime(timestamp) {
    const d = timestamp ? new Date(timestamp) : new Date();
    return d.toLocaleString(undefined, {
        day: 'numeric', month: 'short',
        hour: '2-digit', minute: '2-digit',
    });
}

function _sharedMessage() {
    // A stored message, or (for what this page sends and streams) the signed-in user's.
    if (!window.SparkSharing || !SparkSharing.isShared()) return null;
    return _renderingMsg || SparkSharing.mine();
}

function _buildMessageHeader(role) {
    const shared = _sharedMessage();
    if (shared && (role === 'user' || role === 'assistant')) {
        const header = SparkSharing.headerFor(role, shared);
        if (header) return header;
    }
    const icon = role === 'assistant'
        ? '<i class="bi bi-robot" style="color: var(--app-accent);"></i>'
        : '<i class="bi bi-person" style="color: var(--app-text-secondary);"></i>';
    const label = role === 'assistant' ? 'Spark' : 'You';

    return `
        <div class="message-header">
            <span class="d-flex align-items-center gap-1">
                ${icon}
                <strong style="font-size: 0.8125rem;">${label}</strong>
            </span>
        </div>
    `;
}

function _buildTimestamp(timestamp, modelId) {
    const modelBadge = modelId
        ? `<span class="message-model">${modelId}</span>`
        : '';
    return `<div class="message-timestamp">${_formatDateTime(timestamp)}${modelBadge}</div>`;
}

function _buildCopyButton(contentText) {
    return `
        <div class="message-actions">
            <button class="btn btn-app-ghost" style="padding: 0.125rem 0.375rem; font-size: 0.75rem;"
                    onclick="copyBubble(this)" title="Copy to clipboard"
                    data-copy-text="${encodeURIComponent(contentText)}">
                <i class="bi bi-clipboard"></i>
            </button>
        </div>
    `;
}

function appendTextMessage(role, content, timestamp, modelId, reasoning) {
    clearEmptyState();
    const container = document.getElementById('chat-messages');

    const wrapper = document.createElement('div');
    wrapper.className = `chat-message-wrapper ${role}`;

    const bubble = document.createElement('div');
    bubble.className = `chat-message ${role}`;
    const shared = role === 'user' ? _sharedMessage() : null;
    if (shared) {
        const colour = SparkSharing.bubbleClass(role, shared);
        if (colour) bubble.className += ` ${colour}`;
        // A member's message begins a turn: share.js groups it with Spark's answers
        const sender = SparkSharing.senderOf ? SparkSharing.senderOf(shared) : null;
        if (sender) {
            wrapper.dataset.sender = sender.guid;
            wrapper.dataset.colour = String(sender.colour || 0);
        }
    }

    const header = _buildMessageHeader(role);
    const copyBtn = _buildCopyButton(content);

    if (role === 'assistant') {
        bubble.innerHTML = `${header}<div class="markdown-content">${renderMarkdown(content)}</div>${copyBtn}`;
        highlightCodeBlocks(bubble);
        renderMermaidDiagrams(bubble);
    } else {
        bubble.innerHTML = `${header}<div class="message-body">${escapeHtml(content)}</div>${copyBtn}`;
    }

    // Show model badge on assistant messages
    const badge = (role === 'assistant') ? (modelId || window._currentModelId || '') : null;
    // The model's reasoning sits above the reply, collapsed, and is not part of it
    if (role === 'assistant' && reasoning) wrapper.appendChild(_buildThoughtProcess(reasoning));
    wrapper.appendChild(bubble);
    wrapper.insertAdjacentHTML('beforeend', _buildTimestamp(timestamp, badge));
    container.appendChild(wrapper);
    // A person's message starts a new turn; the reply takes its turn's buttons under it
    if (role === 'assistant') _placeButtonsUnder(wrapper);
    else _pendingButtonSlots = [];
}

function appendSystemMessage(text) {
    const container = document.getElementById('chat-messages');
    const div = document.createElement('div');
    div.className = 'chat-message system';
    div.innerHTML = `<i class="bi bi-info-circle me-1"></i>${escapeHtml(text)}`;
    container.appendChild(div);
}

function appendContentBlocks(role, blocks, timestamp, reasoning) {
    const textParts = [];
    const toolCalls = [];

    blocks.forEach(block => {
        if (!block || typeof block !== 'object') return;
        if (block.type === 'text' && block.text) {
            textParts.push(block.text);
        } else if (block.type === 'tool_use' && block.name) {
            toolCalls.push(block);
        }
    });

    if (textParts.length) {
        appendTextMessage(role, textParts.join(''), timestamp, null, reasoning);
    } else if (reasoning && role === 'assistant') {
        // Reasoning before a tool call, with no reply text of its own
        appendThoughtOnly(reasoning);
    }

    if (toolCalls.length) {
        // Add to sidecar panel + inline indicator in chat
        addToolCallsToPanel(toolCalls, timestamp);
        appendToolInlineIndicator(toolCalls.length);
    }
}


/* ==========================================================================
   3. Tool Call Display — Sidecar Panel
   ========================================================================== */

let _toolPanelCount = 0;
let _dateGroupCounts = {};

function _parseTimestamp(timestamp) {
    if (!timestamp) return new Date();
    // Database timestamps may lack timezone — append Z to treat as UTC
    let ts = String(timestamp);
    if (ts.length > 10 && !ts.endsWith('Z') && !ts.includes('+') && !ts.includes('-', 10)) {
        ts += 'Z';
    }
    return new Date(ts);
}

function _formatToolTime(timestamp) {
    const d = _parseTimestamp(timestamp);
    return d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

function _formatToolDate(timestamp) {
    const d = _parseTimestamp(timestamp);
    return d.toLocaleDateString(undefined, { day: 'numeric', month: 'long', year: 'numeric' });
}

function _ensureDateGroup(dateKey, initialCount) {
    const groupId = 'tp-date-' + dateKey.replace(/\s+/g, '-').replace(/[^a-zA-Z0-9-]/g, '');
    if (document.getElementById(groupId)) return groupId;

    const panel = document.getElementById('tool-panel-body');
    const count = initialCount || 0;
    _dateGroupCounts[groupId] = count;

    const group = document.createElement('div');
    group.className = 'tp-date-group';
    group.id = groupId;
    group.innerHTML = `
        <div class="tp-date-header" onclick="toggleDateGroup('${groupId}')">
            <i class="bi bi-chevron-down tp-date-chevron" id="${groupId}-chevron"></i>
            ${escapeHtml(dateKey)}
            <span class="tp-date-count" id="${groupId}-count">(${count} call${count !== 1 ? 's' : ''})</span>
        </div>
        <div class="tp-date-body" id="${groupId}-body"></div>
    `;
    panel.appendChild(group);
    return groupId;
}

function _updateDateGroupCount(groupId) {
    const countEl = document.getElementById(groupId + '-count');
    const count = _dateGroupCounts[groupId] || 0;
    if (countEl) countEl.textContent = `(${count} call${count !== 1 ? 's' : ''})`;
}

function toggleDateGroup(groupId) {
    const body = document.getElementById(groupId + '-body');
    const chevron = document.getElementById(groupId + '-chevron');
    if (!body) return;
    const isCollapsed = body.classList.contains('collapsed');
    body.classList.toggle('collapsed');
    if (chevron) chevron.classList.toggle('collapsed', !isCollapsed);
}

function _addToolPanelItem(toolName, params, status, result, timestamp, dateKey) {
    const panel = document.getElementById('tool-panel-body');
    const empty = document.getElementById('tool-panel-empty');
    if (empty) empty.style.display = 'none';

    _toolPanelCount++;
    _updateToolPanelBadge();

    // Determine the date group and target container
    if (!dateKey) dateKey = _formatToolDate(timestamp);
    const groupId = _ensureDateGroup(dateKey, 0);
    // Increment the count for streaming calls (history sets initial count upfront)
    if (!_dateGroupCounts[groupId]) _dateGroupCounts[groupId] = 0;
    _dateGroupCounts[groupId]++;
    _updateDateGroupCount(groupId);
    const targetContainer = document.getElementById(groupId + '-body') || panel;

    const itemId = 'tp-' + Math.random().toString(36).substr(2, 8);
    const toolIcon = getToolIcon(toolName || '');
    const statusIcons = {
        running: '<i class="bi bi-arrow-repeat tp-status running"></i>',
        success: '<i class="bi bi-check-circle-fill tp-status success"></i>',
        error: '<i class="bi bi-x-circle-fill tp-status error"></i>',
    };
    const statusIcon = statusIcons[status] || '';
    const timeStr = _formatToolTime(timestamp);

    const paramsJson = JSON.stringify(params || {}, null, 2);
    const resultText = result ? (typeof result === 'string' ? result.trim() : JSON.stringify(result, null, 2)) : null;

    let detailHtml = '';
    if (paramsJson !== '{}' && paramsJson.length > 2) {
        detailHtml += `<div class="tp-detail-section">Parameters</div><div class="tp-detail-code">${escapeHtml(paramsJson)}</div>`;
    }
    if (resultText) {
        detailHtml += `<div class="tp-detail-section">Result</div><div class="tp-detail-code">${escapeHtml(resultText)}</div>`;
    }

    const item = document.createElement('div');
    item.className = 'tool-panel-item';
    item.id = itemId;
    item.innerHTML = `
        <div class="tp-header" onclick="toggleToolPanelItem('${itemId}')">
            <i class="bi ${toolIcon} tp-icon"></i>
            <span class="tp-name">${escapeHtml(toolName || 'Unknown')}</span>
            <span class="tp-time">${timeStr}</span>
            ${statusIcon}
        </div>
        <div class="tp-detail" id="${itemId}-detail">${detailHtml}</div>
    `;

    targetContainer.appendChild(item);
    panel.scrollTop = panel.scrollHeight;
    return itemId;
}

// A tool result that matched the prompt injection patterns: what was found and
// what Spark did with it (marked, warned about, or withheld from the model).
function _inspectionSummary(inspection) {
    const actions = {
        mark: 'Marked as untrusted',
        warn: 'Passed to the model with a warning',
        withhold: 'Withheld from the model',
    };
    const action = actions[inspection.action] || inspection.action || 'Flagged';
    return `${action}: ${inspection.explanation || 'security patterns matched'} (source: ${inspection.source || 'unknown'})`;
}

function updateToolPanelItem(itemId, status, result, inspection) {
    const item = document.getElementById(itemId);
    if (!item) return;

    // Update status icon
    const header = item.querySelector('.tp-header');
    const oldStatus = header.querySelector('.tp-status');
    if (oldStatus) oldStatus.remove();
    const statusIcons = {
        success: '<i class="bi bi-check-circle-fill tp-status success"></i>',
        error: '<i class="bi bi-x-circle-fill tp-status error"></i>',
    };
    header.insertAdjacentHTML('beforeend', statusIcons[status] || '');
    if (inspection) {
        const summary = escapeHtml(_inspectionSummary(inspection));
        header.insertAdjacentHTML('beforeend', `<i class="bi bi-shield-exclamation tp-status inspection" title="${summary}"></i>`);
        item.querySelector('.tp-detail').innerHTML += `<div class="tp-detail-section">Security inspection</div><div class="tp-detail-code">${summary}</div>`;
    }

    // Add result to detail
    if (result) {
        const detail = item.querySelector('.tp-detail');
        const resultText = typeof result === 'string' ? result.trim() : JSON.stringify(result, null, 2);
        detail.innerHTML += `<div class="tp-detail-section">Result</div><div class="tp-detail-code">${escapeHtml(resultText)}</div>`;
    }
}

function _updateToolPanelBadge() {
    if (window.SparkSidecar) SparkSidecar.setCount('tools', _toolPanelCount);
}

function clearToolPanel() {
    const panel = document.getElementById('tool-panel-body');
    panel.innerHTML = `
        <div id="tool-panel-empty" class="text-center py-4" style="color: var(--app-text-muted);">
            <i class="bi bi-tools" style="font-size: 1.5rem; opacity: 0.3;"></i>
            <p class="mt-2 mb-0" style="font-size: 0.75rem;">No tool calls yet</p>
        </div>`;
    _toolPanelCount = 0;
    _dateGroupCounts = {};
    _updateToolPanelBadge();
}

function toggleToolPanelItem(itemId) {
    const detail = document.getElementById(itemId + '-detail');
    if (!detail) return;
    const isHidden = getComputedStyle(detail).display === 'none';
    detail.style.display = isHidden ? 'block' : 'none';
}

// Add completed tool calls from history to the sidecar panel
function addToolCallsToPanel(toolCalls, timestamp) {
    // During history load, skip — loadToolActivity() populates the panel
    // with complete data (params + results) from the database.
    if (_loadingHistory) return;
    toolCalls.forEach(tc => {
        _addToolPanelItem(tc.name, tc.input, 'success', null, timestamp);
    });
}

// Inline indicator in chat area (replaces the old tool-call-group)
function appendToolInlineIndicator(count, statuses) {
    const container = document.getElementById('chat-messages');
    const dots = (statuses || []).map(s => `<span class="dot ${s}"></span>`).join('')
        || Array(Math.min(count, 6)).fill('<span class="dot success"></span>').join('');

    const div = document.createElement('div');
    div.className = 'tool-inline-indicator';
    div.onclick = () => { if (window.SparkSidecar) SparkSidecar.reveal('tools'); };
    div.innerHTML = `
        <i class="bi bi-tools" style="font-size: 0.75rem;"></i>
        <span>Used ${count} tool${count !== 1 ? 's' : ''}</span>
        <div class="indicator-dots">${dots}</div>
    `;
    container.appendChild(div);
}

function appendToolResults(results) {
    // Tool results shown in sidecar panel, not inline; a document shown is a card.
    if (Array.isArray(results)) appendPreviewCards(results);
}

function appendApprovalCard(toolName, params, toolUseId) {
    const container = document.getElementById('chat-messages');
    const div = document.createElement('div');
    div.className = 'approval-card';
    div.id = `approval-${toolUseId}`;
    div.innerHTML = `
        <div class="approval-header">
            <i class="bi bi-shield-exclamation"></i>
            <span>Action Required</span>
            <span class="badge-app badge-app-warning ms-auto" id="approval-badge-${toolUseId}">Pending</span>
        </div>
        <div class="approval-detail">
            <strong>${escapeHtml(toolName)}</strong> requires approval to execute.
            <pre style="margin-top: 0.5rem; font-size: 0.75rem;">${escapeHtml(JSON.stringify(params, null, 2))}</pre>
        </div>
        <div class="approval-actions d-flex flex-wrap gap-1">
            <button class="btn btn-app-ghost btn-sm" onclick="approveAction('${toolUseId}', 'denied')">
                <i class="bi bi-x-circle me-1"></i>Deny
            </button>
            <button class="btn btn-app-outline btn-sm" onclick="approveAction('${toolUseId}', 'once')">
                <i class="bi bi-check me-1"></i>Once
            </button>
            <button class="btn btn-app-primary btn-sm" onclick="approveAction('${toolUseId}', 'allowed')">
                <i class="bi bi-check-lg me-1"></i>Always (Conv)
            </button>
            <button class="btn btn-app-primary btn-sm" onclick="approveAction('${toolUseId}', 'allowed_global')">
                <i class="bi bi-check-all me-1"></i>Always (Global)
            </button>
        </div>
    `;
    container.appendChild(div);
}


/* ==========================================================================
   4. Streaming Message Updates
   ========================================================================== */

let streamingMessageDiv = null;
let streamingWrapperDiv = null;

// The working indicator and its status line (working_status.js): "Thinking..." from the
// moment a message is sent, and under it what the turn is doing, cleared when it ends.
let _workingIndicator = null;
function chatWorking() {
    if (!_workingIndicator && window.SparkWorking) {
        _workingIndicator = SparkWorking.create(document.getElementById('chat-messages'), { keepLast: true });
    }
    // Without the script the chat works as before, with no indicator
    return _workingIndicator || {
        begin() {}, tool() {}, toolDone() {}, agent() {}, agentDone() {}, compaction() {},
        stepAside() {}, keepLast() {}, end() {}, active() { return false; },
    };
}

function removeStreamingMessage() {
    if (streamingWrapperDiv) {
        collapseStreamingReasoning();
        // Reasoning with no reply text of its own (before a tool call) stays, as its line
        if (streamingWrapperDiv.querySelector('.thought-process') && streamingMessageDiv) {
            streamingMessageDiv.remove();
        } else {
            streamingWrapperDiv.remove();
        }
        streamingMessageDiv = null;
        streamingWrapperDiv = null;
    }
}

function startStreamingMessage() {
    clearEmptyState();
    const container = document.getElementById('chat-messages');

    streamingWrapperDiv = document.createElement('div');
    streamingWrapperDiv.className = 'chat-message-wrapper assistant';

    streamingMessageDiv = document.createElement('div');
    // The bubble waits, empty and out of sight, until the reply's text starts: the working
    // indicator stands in for it until then
    streamingMessageDiv.className = 'chat-message assistant awaiting-reply';
    streamingMessageDiv.innerHTML = `
        ${_buildMessageHeader('assistant')}
        <div class="markdown-content"></div>
    `;

    streamingWrapperDiv.appendChild(streamingMessageDiv);
    container.appendChild(streamingWrapperDiv);
    scrollToBottom();
}

function updateStreamingMessage(content) {
    if (!streamingMessageDiv) startStreamingMessage();
    // The answer has started: the reasoning above it collapses
    collapseStreamingReasoning();
    streamingMessageDiv.classList.remove('awaiting-reply');
    chatWorking().stepAside();
    const md = streamingMessageDiv.querySelector('.markdown-content');
    // Block by block: only the blocks that changed are parsed and sanitised again
    renderMarkdownInto(md, content);
    highlightCodeBlocks(md);
    scrollToBottom();
}

function finaliseStreamingMessage(content) {
    if (!streamingMessageDiv) startStreamingMessage();
    collapseStreamingReasoning();
    streamingMessageDiv.classList.remove('awaiting-reply');
    const md = streamingMessageDiv.querySelector('.markdown-content');
    md.innerHTML = renderMarkdown(content);
    highlightCodeBlocks(md);
    renderMermaidDiagrams(md);

    // Remove streaming indicator
    const indicator = streamingMessageDiv.querySelector('.streaming-indicator');
    if (indicator) indicator.remove();

    // Add copy button
    const actions = document.createElement('div');
    actions.innerHTML = _buildCopyButton(content);
    streamingMessageDiv.appendChild(actions.firstElementChild);

    // Add timestamp with model badge outside the bubble
    if (streamingWrapperDiv) {
        streamingWrapperDiv.insertAdjacentHTML('beforeend', _buildTimestamp(null, window._currentModelId || ''));
        _placeButtonsUnder(streamingWrapperDiv);
    }

    streamingMessageDiv = null;
    streamingWrapperDiv = null;
    scrollToBottom();
}

/* ==========================================================================
   Reasoning ("Thought process"): above a reply, outside its bubble
   ========================================================================== */

let _thoughtCount = 0;

/** A collapsed "Thought process" line that expands to the model's reasoning. */
function _buildThoughtProcess(text) {
    const id = `thought-${++_thoughtCount}`;
    const box = document.createElement('div');
    box.className = 'thought-process';

    const toggle = document.createElement('button');
    toggle.type = 'button';
    toggle.className = 'thought-toggle';
    toggle.setAttribute('aria-expanded', 'false');
    toggle.setAttribute('aria-controls', id);
    const chevron = document.createElement('i');
    chevron.className = 'bi bi-chevron-right thought-chevron';
    chevron.setAttribute('aria-hidden', 'true');
    const label = document.createElement('span');
    label.className = 'thought-label';
    label.textContent = 'Thought process';
    toggle.appendChild(chevron);
    toggle.appendChild(label);
    toggle.addEventListener('click', () => {
        toggle.dataset.userToggled = 'true';
        _setThoughtOpen(box, toggle.getAttribute('aria-expanded') !== 'true');
    });

    const body = document.createElement('div');
    body.className = 'thought-body';
    body.id = id;
    body.hidden = true;
    body.textContent = text || '';

    box.appendChild(toggle);
    box.appendChild(body);
    return box;
}

function _setThoughtOpen(box, open) {
    const toggle = box.querySelector('.thought-toggle');
    const body = box.querySelector('.thought-body');
    toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    body.hidden = !open;
}

/** Reasoning that has no reply text of its own (before a tool call): its line alone. */
function appendThoughtOnly(text) {
    clearEmptyState();
    const wrapper = document.createElement('div');
    wrapper.className = 'chat-message-wrapper assistant';
    wrapper.appendChild(_buildThoughtProcess(text));
    document.getElementById('chat-messages').appendChild(wrapper);
}

/** Reasoning arrives while streaming: open "Thinking..." above the reply and let it grow. */
function addStreamingReasoning(text) {
    if (!text) return;
    if (!streamingMessageDiv) startStreamingMessage();
    let box = streamingWrapperDiv.querySelector('.thought-process');
    if (!box) {
        box = _buildThoughtProcess('');
        streamingWrapperDiv.insertBefore(box, streamingMessageDiv);
        // Already answering (reasoning reported after the reply began): leave it collapsed
        const answering = streamingMessageDiv.querySelector('.markdown-content').textContent.trim();
        if (!answering) {
            box.classList.add('thinking');
            box.querySelector('.thought-label').textContent = 'Thinking...';
            _setThoughtOpen(box, true);
        }
    }
    const body = box.querySelector('.thought-body');
    body.textContent = body.textContent ? `${body.textContent}\n\n${text}` : text;
    // The reasoning box says it is thinking: the indicator steps aside while it shows
    chatWorking().stepAside();
    scrollToBottom();
}

/** The answer has started (or the turn ended): collapse the reasoning, unless the user chose. */
function collapseStreamingReasoning() {
    if (!streamingWrapperDiv) return;
    const box = streamingWrapperDiv.querySelector('.thought-process.thinking');
    if (!box) return;
    box.classList.remove('thinking');
    box.querySelector('.thought-label').textContent = 'Thought process';
    if (!box.querySelector('.thought-toggle').dataset.userToggled) _setThoughtOpen(box, false);
}

// Streaming tool tracking — routes to sidecar panel
let _streamingToolIds = {};  // toolUseId -> panelItemId
let _streamingToolCount = 0;
let _streamingToolStatuses = [];

function appendStreamingToolStart(toolName, params, toolUseId) {
    _streamingToolCount++;
    _streamingToolStatuses.push('running');
    chatWorking().tool(toolUseId, toolName, params);

    // The Tools section expands while a tool runs, and the panel's button shows a dot
    // (a document shown opens the preview pane instead)
    if (toolName !== PREVIEW_TOOL && window.SparkSidecar) SparkSidecar.running('tools');

    // Add to sidecar panel
    const panelItemId = _addToolPanelItem(toolName, params, 'running', null, null);
    _streamingToolIds[toolUseId] = panelItemId;
    if (toolName === CANNED_PROMPT_TOOL) _cannedPromptInputs.set(toolUseId, params || {});
}

function updateStreamingToolComplete(toolUseId, toolName, result, status, inspection, mcp) {
    chatWorking().toolDone(toolUseId);
    // An MCP server that could not take the call: a sign-in card or its state (mcp_sign_in.js)
    if (mcp && window.SparkMCPSignIn && SparkMCPSignIn.chatNotice(mcp)) scrollToBottom();
    const panelItemId = _streamingToolIds[toolUseId];
    if (panelItemId) {
        updateToolPanelItem(panelItemId, status, result, inspection);
    }
    // A tool may have made a document, chart or diagram: ask the panel for its artefacts
    if (window.SparkSidecar) SparkSidecar.refresh();
    // Update status tracking
    const idx = _streamingToolStatuses.indexOf('running');
    if (idx !== -1) _streamingToolStatuses[idx] = status;
    // A document shown: its card in the conversation, and the document in the pane.
    if (toolName === PREVIEW_TOOL && status !== 'error' && window.SparkPreview) {
        const card = SparkPreview.parse(result);
        if (card && _drawCard(card)) {
            SparkPreview.open(card, { focus: false });
            scrollToBottom();
        }
    }
    // A project card: a suggestion, an update or a move waiting for the user.
    if (PROJECT_TOOLS.has(toolName) && status !== 'error') { _projectCard(result); scrollToBottom(); }
    // Buttons the model placed: drawn now, moved under the reply when it is drawn.
    if (toolName === BUTTONS_TOOL && status !== 'error') { _buttonSet(result); scrollToBottom(); }
    // A canned prompt proposed: its card, to edit and save or dismiss.
    if (toolName === CANNED_PROMPT_TOOL && status !== 'error') { _cannedPromptCard(toolUseId, result); scrollToBottom(); }
    // A chart, diagram or archive made: its card in the conversation.
    if (ARTEFACT_TOOLS.has(toolName) && status !== 'error' && window.SparkPreview) {
        const card = SparkPreview.parse(result);
        if (card && _drawCard(card)) scrollToBottom();
    }
}

function finaliseStreamingToolGroup() {
    if (_streamingToolCount > 0) {
        // Add inline indicator in chat
        appendToolInlineIndicator(_streamingToolCount, _streamingToolStatuses);
    }
    _streamingToolIds = {};
    _streamingToolCount = 0;
    _streamingToolStatuses = [];
}


/* ==========================================================================
   5. UI Helpers
   ========================================================================== */

function toggleToolGroup(groupId) {
    const body = document.getElementById(`${groupId}-body`);
    const chevron = document.getElementById(`${groupId}-chevron`);
    if (body.style.display === 'none') {
        body.style.display = 'flex';
        chevron.style.transform = 'rotate(180deg)';
    } else {
        body.style.display = 'none';
        chevron.style.transform = '';
    }
}

function toggleActionDetail(cardId) {
    const detail = document.getElementById(`${cardId}-detail`);
    const chevron = document.getElementById(`${cardId}-chevron`);
    if (detail) {
        if (detail.style.display === 'none') {
            detail.style.display = 'block';
            if (chevron) chevron.style.transform = 'rotate(180deg)';
        } else {
            detail.style.display = 'none';
            if (chevron) chevron.style.transform = '';
        }
    }
}

function getToolIcon(toolName) {
    const lower = toolName.toLowerCase();
    if (lower.includes('file') || lower.includes('read') || lower.includes('write')) return 'bi-file-earmark-text';
    if (lower.includes('search') || lower.includes('web')) return 'bi-search';
    if (lower.includes('database') || lower.includes('query')) return 'bi-database';
    if (lower.includes('time') || lower.includes('date')) return 'bi-clock';
    if (lower.includes('code') || lower.includes('execute')) return 'bi-code-slash';
    if (lower.includes('image') || lower.includes('vision')) return 'bi-image';
    return 'bi-gear';
}

function copyBubble(btn) {
    const text = decodeURIComponent(btn.dataset.copyText);
    navigator.clipboard.writeText(text).then(() => {
        const icon = btn.querySelector('i');
        icon.classList.replace('bi-clipboard', 'bi-check-lg');
        setTimeout(() => icon.classList.replace('bi-check-lg', 'bi-clipboard'), 2000);
    });
}

function scrollToBottom() {
    const container = document.getElementById('chat-messages');
    chatWorking().keepLast();
    requestAnimationFrame(() => {
        container.scrollTop = container.scrollHeight;
    });
}

// The prompt box grows with its text, up to 40% of the window or 12 lines, whichever is
// smaller, then scrolls inside; it shrinks as text is removed and returns to its start height
// when emptied (a send). Typing, Shift+Return and a paste fire 'input'; a value set by script
// does not, so the value setter is wrapped on this element.
function composerFit(input) {
    input.style.height = 'auto';
    const style = getComputedStyle(input);
    const extra = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom)
        + parseFloat(style.borderTopWidth) + parseFloat(style.borderBottomWidth);
    let leading = parseFloat(style.lineHeight);
    if (!leading) leading = parseFloat(style.fontSize) * 1.5;
    const cap = Math.min(0.4 * window.innerHeight, 12 * leading + extra);
    const wanted = input.scrollHeight + parseFloat(style.borderTopWidth) + parseFloat(style.borderBottomWidth);
    const start = parseFloat(style.minHeight) || 0;
    if (!input.value) {
        input.style.height = '';
        input.style.overflowY = 'hidden';
        return;
    }
    const height = Math.max(start, Math.min(wanted, cap));
    input.style.height = height + 'px';
    input.style.overflowY = wanted > cap + 1 ? 'auto' : 'hidden';
}

(function setUpComposer() {
    const input = document.getElementById('chat-input');
    // A page only: a script run on its own (a test harness) has no textarea to fit
    if (!input || typeof HTMLTextAreaElement === 'undefined') return;
    const own = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value');
    Object.defineProperty(input, 'value', {
        configurable: true,
        get() { return own.get.call(this); },
        set(v) { own.set.call(this, v); composerFit(this); },
    });
    input.addEventListener('input', () => composerFit(input));
    window.addEventListener('resize', () => composerFit(input));
})();

function handleKeydown(event) {
    if (event.key === 'Enter' && !event.shiftKey) {
        event.preventDefault();
        document.getElementById('chat-form').dispatchEvent(new Event('submit'));
    }
}

function handleSubmit(event) {
    event.preventDefault();
    // A turn of the user's own is still running here (started on another page): the
    // composer waits for it, or for Stop
    if (window.SparkTurnAttach && SparkTurnAttach.attached()) return;
    const input = document.getElementById('chat-input');
    const message = input.value.trim();
    const attach = window.SparkAttachments;
    if (attach && attach.busy()) {
        appendSystemMessage('Wait for the attachments to finish uploading, then send again.');
        return;
    }
    const files = attach ? attach.take() : [];
    if (!message && !files.length) return;

    clearEmptyState();
    appendTextMessage('user', message, null);
    if (files.length) attach.decorate(_lastBubble(), files);
    input.value = '';
    scrollToBottom();

    sendMessageWithSSE(conversationId, message, files.map(f => f.id));
}

// showInfoModal() and showSettingsModal() are defined in the chat template

// The turn a prompt or cancel belongs to: this page's own stream, or the turn it attached
// to. Sent with each answer, so the replica running the turn can be found from any other.
function _turnTarget(streamId) {
    const sid = streamId || (typeof currentStreamId !== 'undefined' && currentStreamId)
        || (window.SparkTurnAttach ? SparkTurnAttach.streamId() : null);
    return { stream_id: sid || '', conversation_id: typeof conversationId !== 'undefined' ? conversationId : 0 };
}

// Whether the user can see this page, for the turn's held prompts: a prompt counts as seen
// (and its shorter limit starts) only while a page of the user's with the conversation open
// is visible. The page names itself with an id of its own, sent with its message
// (sse-client.js) and its live view (share.js); each change of visibility is reported, so a
// tab in the background does not count as open. A page that cannot report counts as open.
const SparkPresence = (function () {
    const id = (window.crypto && typeof crypto.randomUUID === 'function')
        ? crypto.randomUUID()
        : `p-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;

    function visible() {
        return document.visibilityState !== 'hidden';
    }

    function report() {
        const cid = typeof conversationId !== 'undefined' ? Number(conversationId) : 0;
        if (!cid || typeof fetch !== 'function') return;
        fetch('/stream/presence', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ conversation_id: cid, page: id, visible: visible() }),
            credentials: 'same-origin',
            keepalive: true,
        }).catch(() => { /* the next change, or the live view's own signs, report again */ });
    }

    if (typeof document.addEventListener === 'function') {
        document.addEventListener('visibilitychange', report);
    }
    return { id: () => id, visible, report };
})();
window.SparkPresence = SparkPresence;

// Prompt dialogs (tool permission, agent model approval). Bootstrap ignores show() and
// hide() while a dialog's fade is running, so a dialog answered or closed from another
// page in its first moments would stay open. One Modal instance serves each dialog and the
// last request wins: what was asked for during a fade is carried out when the fade ends.
function sparkShowDialog(id) {
    const el = document.getElementById(id);
    if (!el._sparkWired) {
        el._sparkWired = true;
        el.addEventListener('shown.bs.modal', () => {
            if (!el._sparkWanted) bootstrap.Modal.getOrCreateInstance(el).hide();
        });
        el.addEventListener('hidden.bs.modal', () => {
            if (el._sparkWanted) bootstrap.Modal.getOrCreateInstance(el).show();
        });
    }
    el._sparkWanted = true;
    bootstrap.Modal.getOrCreateInstance(el).show();
}

function sparkHideDialog(id) {
    const el = document.getElementById(id);
    if (!el) return;
    el._sparkWanted = false;
    bootstrap.Modal.getInstance(el)?.hide();
}

// Agent model approval handling
let _pendingAgentModelRequestId = null;
let _pendingAgentModelStreamId = null;

function showAgentModelApproval(data) {
    _pendingAgentModelRequestId = data.request_id;
    _pendingAgentModelStreamId = data.stream_id || null;
    document.getElementById('agent-model-message').textContent =
        `Agent "${data.agent_name}" wants to use the following model:`;
    document.getElementById('agent-model-task').textContent = data.task;

    // Show justification if provided
    const justWrap = document.getElementById('agent-model-justification-wrap');
    const justText = document.getElementById('agent-model-justification');
    if (data.justification) {
        justText.textContent = data.justification;
        justWrap.style.display = '';
    } else {
        justWrap.style.display = 'none';
    }

    const select = document.getElementById('agent-model-select');
    select.innerHTML = '';
    (data.available_models || []).forEach(m => {
        const opt = document.createElement('option');
        opt.value = m.id;
        const ctxLabel = m.context_length > 0 ? ` (${Math.round(m.context_length / 1000)}K ctx)` : '';
        opt.textContent = `${m.name}${ctxLabel}`;
        if (m.id === data.suggested_model) opt.selected = true;
        select.appendChild(opt);
    });

    sparkShowDialog('agentModelModal');
}

async function approveAgentModel() {
    if (!_pendingAgentModelRequestId) return;
    const modelId = document.getElementById('agent-model-select').value;

    try {
        await fetch('/chat/agent/model-approve', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                request_id: _pendingAgentModelRequestId,
                model_id: modelId,
                ..._turnTarget(_pendingAgentModelStreamId),
            }),
        });
    } catch (err) {
        console.error('Failed to send agent model approval:', err);
    }
    _pendingAgentModelRequestId = null;
    _pendingAgentModelStreamId = null;
    sparkHideDialog('agentModelModal');
}

// Permission handling
let pendingPermissionStreamId = null;
// Prompts raised while another is on screen (agents run tools side by side): each waits
// its turn instead of replacing the one shown, which would then go unanswered.
const _permissionQueue = [];
const _PROMPT_TITLE = '(Permission needed) ';

// A page in the background shows that a prompt waits in its tab's title until the tab
// is looked at again or the prompt ends.
function _promptCue(on) {
    const titled = document.title.startsWith(_PROMPT_TITLE);
    if (on && document.hidden && !titled) document.title = _PROMPT_TITLE + document.title;
    if (!on && titled) document.title = document.title.slice(_PROMPT_TITLE.length);
}
if (typeof document.addEventListener === 'function') {
    document.addEventListener('visibilitychange', () => { if (!document.hidden) _promptCue(false); });
}

// A held tool permission prompt of the user's own turn: from this page's own stream, or
// offered on a page that did not start the turn (it came back to the conversation, or
// another tab)
function showPermissionPrompt(data) {
    if (!data || !data.request_id) return;
    if (pendingPermissionRequestId && pendingPermissionRequestId !== data.request_id) {
        if (!_permissionQueue.some(p => p.request_id === data.request_id)) _permissionQueue.push(data);
        return;
    }
    pendingPermissionRequestId = data.request_id;
    pendingPermissionStreamId = data.stream_id || null;
    document.getElementById('permission-message').textContent =
        `The tool "${data.tool_name}" is requesting permission to execute.`;
    const params = data.params;
    document.getElementById('permission-details').textContent =
        typeof params === 'string' ? params : JSON.stringify(params || {}, null, 2);
    sparkShowDialog('permissionModal');
    _promptCue(true);
    if (window.SparkPromptNotification) SparkPromptNotification.prompt(data.tool_name);
}

// The next prompt waiting behind the one just answered or closed, if any
function _nextPermissionPrompt() {
    const next = _permissionQueue.shift();
    if (next) showPermissionPrompt(next);
    else _promptCue(false);
}

// A prompt was answered (on any page) or ended: its dialog closes on every page
function closePrompt(requestId) {
    const queued = _permissionQueue.findIndex(p => p.request_id === requestId);
    if (requestId && queued >= 0) _permissionQueue.splice(queued, 1);
    if (requestId && pendingPermissionRequestId === requestId) {
        pendingPermissionRequestId = null;
        pendingPermissionStreamId = null;
        sparkHideDialog('permissionModal');
        if (window.SparkPromptNotification) SparkPromptNotification.close();
        _nextPermissionPrompt();
    }
    if (requestId && _pendingAgentModelRequestId === requestId) {
        _pendingAgentModelRequestId = null;
        _pendingAgentModelStreamId = null;
        sparkHideDialog('agentModelModal');
    }
}

async function respondPermission(decision) {
    if (pendingPermissionRequestId) {
        try {
            await fetch('/chat/permission/respond', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    request_id: pendingPermissionRequestId,
                    decision: decision,
                    ..._turnTarget(pendingPermissionStreamId),
                }),
            });
        } catch (err) {
            console.error('Failed to send permission response:', err);
        }
        pendingPermissionRequestId = null;
        pendingPermissionStreamId = null;
    }
    sparkHideDialog('permissionModal');
    if (window.SparkPromptNotification) SparkPromptNotification.close();
    _nextPermissionPrompt();
}

async function cancelAgent(agentId, btnEl) {
    if (!agentId) return;
    if (btnEl) {
        btnEl.disabled = true;
        btnEl.textContent = 'Cancelling…';
    }
    try {
        await fetch('/chat/agent/cancel', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ agent_id: agentId, ..._turnTarget() }),
        });
    } catch (err) {
        console.error('Failed to cancel agent:', err);
    }
}

async function approveAction(toolUseId, decision) {
    try {
        await fetch('/chat/permission/respond', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ request_id: toolUseId, decision }),
        });
        const badge = document.getElementById(`approval-badge-${toolUseId}`);
        if (badge) {
            const isApproved = decision !== 'denied';
            badge.className = isApproved ? 'badge-app badge-app-success' : 'badge-app badge-app-danger';
            const labels = {
                once: 'Approved (Once)',
                allowed: 'Approved (Conversation)',
                allowed_global: 'Approved (Global)',
                denied: 'Denied',
            };
            badge.textContent = labels[decision] || (isApproved ? 'Approved' : 'Denied');
        }
        // Disable all buttons in this card to prevent double-clicks
        const card = document.getElementById(`approval-${toolUseId}`);
        if (card) card.querySelectorAll('.approval-actions button').forEach(b => b.disabled = true);
    } catch (err) {
        AppToast.danger('Error', 'Failed to send response.');
    }
}


/* ==========================================================================
   7. Agent Panel — sidecar tab for agent runs
   ========================================================================== */

let _agentPanelCount = 0;
let _agentDateGroupCounts = {};

function _ensureAgentDateGroup(dateKey, initialCount) {
    const groupId = 'ap-date-' + dateKey.replace(/\s+/g, '-').replace(/[^a-zA-Z0-9-]/g, '');
    if (document.getElementById(groupId)) return groupId;

    const panel = document.getElementById('agent-panel-body');
    const count = initialCount || 0;
    _agentDateGroupCounts[groupId] = count;

    const group = document.createElement('div');
    group.className = 'tp-date-group';
    group.id = groupId;
    group.innerHTML = `
        <div class="tp-date-header" onclick="toggleDateGroup('${groupId}')">
            <i class="bi bi-chevron-down tp-date-chevron" id="${groupId}-chevron"></i>
            ${escapeHtml(dateKey)}
            <span class="tp-date-count" id="${groupId}-count">(${count} run${count !== 1 ? 's' : ''})</span>
        </div>
        <div class="tp-date-body" id="${groupId}-body"></div>
    `;
    panel.appendChild(group);
    return groupId;
}

function _updateAgentDateGroupCount(groupId) {
    const countEl = document.getElementById(groupId + '-count');
    const count = _agentDateGroupCounts[groupId] || 0;
    if (countEl) countEl.textContent = `(${count} run${count !== 1 ? 's' : ''})`;
}

function _updateAgentPanelBadge() {
    if (window.SparkSidecar) SparkSidecar.setCount('agents', _agentPanelCount);
}

function _addAgentPanelItem(agentName, agentId, task, status, resultText, toolCallsJson, timestamp, inputTokens, outputTokens, modelId) {
    const panel = document.getElementById('agent-panel-body');
    const empty = document.getElementById('agent-panel-empty');
    if (empty) empty.style.display = 'none';

    _agentPanelCount++;
    _updateAgentPanelBadge();

    // Determine the date group and target container
    const dateKey = _formatToolDate(timestamp);
    const groupId = _ensureAgentDateGroup(dateKey, 0);
    if (!_agentDateGroupCounts[groupId]) _agentDateGroupCounts[groupId] = 0;
    _agentDateGroupCounts[groupId]++;
    _updateAgentDateGroupCount(groupId);
    const targetContainer = document.getElementById(groupId + '-body') || panel;

    const itemId = 'ap-' + agentId.replace(/[^a-zA-Z0-9]/g, '-');
    const statusIcons = {
        running: '<i class="bi bi-arrow-repeat ap-status running"></i>',
        completed: '<i class="bi bi-check-circle-fill ap-status success"></i>',
        error: '<i class="bi bi-x-circle-fill ap-status error"></i>',
        cancelled: '<i class="bi bi-slash-circle ap-status" style="color: var(--app-warning);"></i>',
    };
    const statusIcon = statusIcons[status] || statusIcons['running'];
    const taskTrunc = (task || '').length > 80 ? task.substring(0, 80) + '…' : (task || '');
    const timeStr = timestamp ? _formatToolTime(timestamp) : _formatToolTime(null);

    // Build tool calls detail if available
    let toolCallsHtml = '';
    if (toolCallsJson) {
        try {
            const calls = typeof toolCallsJson === 'string' ? JSON.parse(toolCallsJson) : toolCallsJson;
            if (Array.isArray(calls) && calls.length) {
                calls.forEach(tc => {
                    const tcStatus = tc.status === 'error' ? 'error' : 'success';
                    const tcIcon = tcStatus === 'error'
                        ? '<i class="bi bi-x-circle-fill" style="color: var(--app-danger); font-size: 0.625rem;"></i>'
                        : '<i class="bi bi-check-circle-fill" style="color: var(--app-success); font-size: 0.625rem;"></i>';
                    toolCallsHtml += `<div class="ap-tool-entry d-flex align-items-center gap-1">
                        ${tcIcon}
                        <span>${escapeHtml(tc.tool_name || tc.name || 'tool')}</span>
                    </div>`;
                });
            }
        } catch (e) { /* ignore parse errors */ }
    }

    let resultHtml = '';
    if (resultText) {
        const truncResult = resultText.length > 200 ? resultText.substring(0, 200) + '…' : resultText;
        resultHtml = `<div class="tp-detail-section" style="margin-top: 0.375rem;">Result</div>
            <div class="tp-detail-code">${escapeHtml(truncResult)}</div>`;
    }

    let tokenHtml = '';
    if (inputTokens || outputTokens) {
        tokenHtml = `<div style="font-size: 0.625rem; color: var(--app-text-muted); margin-top: 0.25rem;">
            Tokens: ${(inputTokens || 0).toLocaleString()} in / ${(outputTokens || 0).toLocaleString()} out
        </div>`;
    }

    const item = document.createElement('div');
    item.className = 'agent-panel-item';
    item.id = itemId;
    item.innerHTML = `
        <div class="ap-header" onclick="toggleAgentPanelItem('${itemId}')">
            <i class="bi bi-robot" style="color: var(--app-accent); font-size: 0.875rem;"></i>
            <span class="ap-name">${escapeHtml(agentName || 'Agent')}</span>
            <span class="tp-time">${timeStr}</span>
            ${statusIcon}
        </div>
        <div class="ap-task">${escapeHtml(taskTrunc)}</div>
        <div class="ap-detail" id="${itemId}-detail">
            ${modelId ? `<div style="font-size: 0.6875rem; color: var(--app-text-muted); margin-bottom: 0.375rem;"><strong>Model:</strong> ${escapeHtml(modelId)}</div>` : ''}
            <div class="tp-detail-section">Task</div>
            <div class="tp-detail-code">${escapeHtml(task || '')}</div>
            ${toolCallsHtml ? `<div class="tp-detail-section" style="margin-top: 0.375rem;">Tool Calls</div><div id="${itemId}-tools">${toolCallsHtml}</div>` : `<div id="${itemId}-tools"></div>`}
            ${resultHtml}
            ${tokenHtml}
            ${status === 'running' ? `<div class="ap-cancel-row" id="${itemId}-cancel-row" style="margin-top: 0.5rem;">
                <button type="button" class="btn btn-app-ghost btn-sm" id="${itemId}-cancel-btn"
                        onclick="cancelAgent('${agentId}', this)">
                    <i class="bi bi-x-circle"></i> Cancel
                </button>
                <span style="font-size: 0.6875rem; color: var(--app-text-muted); margin-left: 0.5rem;">Will stop after current step.</span>
            </div>` : ''}
        </div>
    `;

    targetContainer.appendChild(item);
    panel.scrollTop = panel.scrollHeight;
    return itemId;
}

function toggleAgentPanelItem(itemId) {
    const detail = document.getElementById(itemId + '-detail');
    if (!detail) return;
    const isHidden = getComputedStyle(detail).display === 'none';
    detail.style.display = isHidden ? 'block' : 'none';
}

function appendStreamingAgentStart(agentName, agentId, task, modelId) {
    chatWorking().agent(agentId);
    // The Agents section expands while an agent runs, and the panel's button shows a dot
    if (window.SparkSidecar) SparkSidecar.running('agents');

    _addAgentPanelItem(agentName, agentId, task, 'running', null, null, null, 0, 0);
}

function updateStreamingAgentToolCall(agentId, toolName, params) {
    const itemId = 'ap-' + agentId.replace(/[^a-zA-Z0-9]/g, '-');
    const toolsContainer = document.getElementById(itemId + '-tools');
    if (!toolsContainer) return;

    const entryId = itemId + '-tool-' + Math.random().toString(36).substr(2, 6);
    const entry = document.createElement('div');
    entry.className = 'ap-tool-entry d-flex align-items-center gap-1';
    entry.id = entryId;
    entry.dataset.toolName = toolName;
    entry.innerHTML = `
        <i class="bi bi-arrow-repeat" style="color: var(--app-accent); font-size: 0.625rem; animation: app-spin 0.75s linear infinite;"></i>
        <span>${escapeHtml(toolName || 'tool')}</span>
    `;
    toolsContainer.appendChild(entry);

    // Auto-expand the detail section
    const detail = document.getElementById(itemId + '-detail');
    if (detail) detail.style.display = 'block';
}

function updateStreamingAgentToolResult(agentId, toolName, result, status, inspection) {
    const itemId = 'ap-' + agentId.replace(/[^a-zA-Z0-9]/g, '-');
    const toolsContainer = document.getElementById(itemId + '-tools');
    if (!toolsContainer) return;

    // Find the last matching running tool entry
    const entries = toolsContainer.querySelectorAll('.ap-tool-entry');
    for (let i = entries.length - 1; i >= 0; i--) {
        const entry = entries[i];
        if (entry.dataset.toolName === toolName && entry.querySelector('.bi-arrow-repeat')) {
            const icon = entry.querySelector('i');
            if (status === 'error') {
                icon.className = 'bi bi-x-circle-fill';
                icon.style.color = 'var(--app-danger)';
            } else {
                icon.className = 'bi bi-check-circle-fill';
                icon.style.color = 'var(--app-success)';
            }
            icon.style.animation = '';
            if (inspection) {
                const summary = escapeHtml(_inspectionSummary(inspection));
                icon.insertAdjacentHTML('afterend', ` <i class="bi bi-shield-exclamation" style="color: var(--app-warning)" title="${summary}"></i>`);
            }
            break;
        }
    }
}

function updateStreamingAgentComplete(agentId, agentName, status, result) {
    chatWorking().agentDone(agentId);
    const itemId = 'ap-' + agentId.replace(/[^a-zA-Z0-9]/g, '-');
    const item = document.getElementById(itemId);
    if (!item) return;

    // Update status icon in header
    const oldStatus = item.querySelector('.ap-status');
    if (oldStatus) {
        if (status === 'error') {
            oldStatus.className = 'bi bi-x-circle-fill ap-status error';
            oldStatus.removeAttribute('style');
        } else if (status === 'cancelled') {
            oldStatus.className = 'bi bi-slash-circle ap-status';
            oldStatus.style.color = 'var(--app-warning)';
        } else {
            oldStatus.className = 'bi bi-check-circle-fill ap-status success';
            oldStatus.removeAttribute('style');
        }
    }

    // Hide the Cancel row regardless of how the agent finished.
    const cancelRow = document.getElementById(itemId + '-cancel-row');
    if (cancelRow) cancelRow.style.display = 'none';

    // Add result summary
    if (result) {
        const detail = document.getElementById(itemId + '-detail');
        if (detail) {
            const truncResult = typeof result === 'string'
                ? (result.length > 200 ? result.substring(0, 200) + '…' : result)
                : JSON.stringify(result).substring(0, 200);
            detail.insertAdjacentHTML('beforeend',
                `<div class="tp-detail-section" style="margin-top: 0.375rem;">${status === 'cancelled' ? 'Cancelled' : 'Result'}</div>
                 <div class="tp-detail-code">${escapeHtml(truncResult)}</div>`);
        }
    }

    _updateAgentPanelBadge();
}

async function loadAgentHistory(conversationId) {
    try {
        const resp = await fetch(`/chat/${conversationId}/api/agent-history`);
        const runs = await resp.json();
        if (!runs.length) return;

        const empty = document.getElementById('agent-panel-empty');
        if (empty) empty.style.display = 'none';

        runs.reverse(); // Oldest first

        // Group runs by date
        const groups = {};
        runs.forEach(run => {
            const dateKey = _formatToolDate(run.created_at);
            if (!groups[dateKey]) groups[dateKey] = [];
            groups[dateKey].push(run);
        });

        // Render each date group
        Object.entries(groups).forEach(([dateKey, items]) => {
            _ensureAgentDateGroup(dateKey, 0);
            items.forEach(run => {
                _addAgentPanelItem(
                    run.agent_name, run.agent_id, run.task_description,
                    run.status, run.result_text, run.tool_calls_json,
                    run.created_at, run.input_tokens, run.output_tokens,
                    run.model_id
                );
            });
        });
    } catch (err) { /* Non-critical */ }
}


/* ==========================================================================
   8. An attached turn: the user's own turn, followed from a page that did not start it
   ========================================================================== */

/**
 * A turn of the user's own keeps running when its page leaves. A page of theirs that
 * opens the conversation while it runs (they came back, or another tab) attaches to it:
 * the working status and the reply so far continue here, its held prompts are offered,
 * the composer waits and Stop stops the turn, wherever it runs. When the turn ends the
 * history reloads. share.js feeds it the conversation's live events.
 */
const SparkTurnAttach = (function () {
    let turn = null; // { streamId, text }

    function _button(stop) {
        const btn = document.getElementById('btn-send');
        if (!btn) return;
        if (stop) {
            btn.innerHTML = '<i class="bi bi-stop-circle" aria-hidden="true"></i>';
            btn.title = 'Stop';
            btn.setAttribute('aria-label', 'Stop the response');
            btn.onclick = (e) => { if (e) e.preventDefault(); stop_(); };
            btn.disabled = false;
        } else {
            btn.innerHTML = '<i class="bi bi-send" aria-hidden="true"></i>';
            btn.title = 'Send';
            btn.setAttribute('aria-label', 'Send');
            btn.onclick = null;
        }
    }

    function _composer() {
        if (window.SparkSharing) SparkSharing.setComposer();
    }

    function attached() { return !!turn; }
    function streamId() { return turn ? turn.streamId : null; }
    function _ours(data) { return !!turn && (!data.stream_id || data.stream_id === turn.streamId); }

    function attach(info) {
        if (!info || !info.stream_id) return;
        if (turn && turn.streamId === info.stream_id) return;
        if (turn) detach();
        turn = { streamId: info.stream_id, text: '' };
        clearEmptyState();
        startStreamingMessage();
        chatWorking().begin();
        _button(true);
        _composer();
    }

    function _render() {
        if (!turn) return;
        if (turn.text) updateStreamingMessage(turn.text);
    }

    // The history was drawn again (the page's first load can finish after the attach):
    // the reply so far and the status go back under it
    function redraw() {
        if (!turn) return;
        const container = document.getElementById('chat-messages');
        if (!container) return;
        clearEmptyState();
        if (streamingWrapperDiv && !container.contains(streamingWrapperDiv)) {
            container.appendChild(streamingWrapperDiv);
        }
        scrollToBottom();
    }

    // The turn's state, sent to a page that has just attached
    function state(data) {
        attach({ stream_id: data.stream_id });
        if (!_ours(data)) return;
        // The reply so far follows in turn_text; what the turn is doing now shows above it
        turn.text = '';
        const activity = data.activity || {};
        // Its agents first: the status line shows the step that started last, the turn's own
        (data.agents || []).forEach(a => chatWorking().agent(a.agent_id));
        if (activity.kind === 'tool') chatWorking().tool(`attached:${activity.tool_name}`, activity.tool_name || '', {});
        if (activity.kind === 'compaction') chatWorking().compaction(true);
        (data.prompts || []).forEach(prompt);
    }

    function text(data) {
        if (!_ours(data)) return;
        turn.text += data.text || '';
        _render();
    }

    function tool(data) {
        if (!_ours(data)) return;
        const id = data.tool_use_id || `attached:${data.tool_name}`;
        if (data.phase === 'start') {
            // The text before a tool call stays in its own bubble, as on the sending page
            if (turn.text.trim()) finaliseStreamingMessage(turn.text);
            else removeStreamingMessage();
            turn.text = '';
            chatWorking().toolDone(`attached:${data.tool_name}`);
            chatWorking().tool(id, data.tool_name || '', {});
        } else if (data.phase === 'end') {
            chatWorking().toolDone(id);
            chatWorking().toolDone(`attached:${data.tool_name}`);
        }
    }

    function agent(data) {
        if (!_ours(data)) return;
        if (data.phase === 'start') chatWorking().agent(data.agent_id);
        else chatWorking().agentDone(data.agent_id);
    }

    function compaction(data) {
        if (!_ours(data)) return;
        chatWorking().compaction(data.phase === 'start');
    }

    function prompt(data) {
        if (!data || !data.request_id) return;
        if (data.kind === 'agent_model') showAgentModelApproval(data);
        else showPermissionPrompt(data);
    }

    function finished(data) {
        if (!_ours(data)) return false;
        detach();
        if (typeof loadChatHistory === 'function') loadChatHistory(conversationId);
        return true;
    }

    function detach() {
        if (!turn) return;
        turn = null;
        chatWorking().end();
        removeStreamingMessage();
        _button(false);
        _composer();
    }

    async function stop_() {
        if (!turn) return;
        const btn = document.getElementById('btn-send');
        if (btn) btn.disabled = true;
        try {
            await fetch('/stream/cancel', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(_turnTarget(turn.streamId)),
            });
        } catch (err) {
            if (btn) btn.disabled = false;
        }
        // The turn's end (turn_finished) settles the page
    }

    return {
        attach, attached, streamId, state, text, tool, agent, compaction, prompt, finished, detach, redraw,
        stop: stop_,
    };
})();
window.SparkTurnAttach = SparkTurnAttach;
