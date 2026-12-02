/**
 * Spark: shared conversations on the chat page (server mode), and the live view of the
 * conversation (both modes).
 *
 * window.SparkSharing knows the signed-in user's role in the conversation, its
 * people and their colours, and who holds the turn. It
 *   - labels each message with its sender's name, initials and colour, and an
 *     assistant reply with whose turn it answered (chat.js asks it);
 *   - keeps the composer closed while the user may not send (read-only, a model
 *     they may not use), while another participant's turn runs, or while a turn of
 *     the user's own runs that this page did not start;
 *   - follows the conversation live (GET /stream/conversation), in both modes:
 *     another person's turn streams in as it happens and the history reloads when
 *     it ends; a turn of the user's own that this page did not start (they came
 *     back to it, or it runs in another tab) is handed to SparkTurnAttach (chat.js),
 *     with its held prompts; on returning to the tab the view is opened again if it
 *     was lost; a removal or deletion closes the page's view at once;
 *   - draws each turn of a shared conversation as one block: a member's prompt and
 *     every Spark message it produced, edged in the sender's colour, the first Spark
 *     message saying whose turn it answers ("Replying to <name>");
 *   - shows who else is typing in the composer (animated dots with their names), and
 *     tells the others while the user types: at most one signal every few seconds,
 *     never the text, and a stop when the box is cleared, the message sent or the page
 *     left; another member's dots go after a few seconds without a signal;
 *   - drives the Share dialog for the owner: people picker, roles, removal and
 *     transfer.
 */
(function () {
    'use strict';

    const state = {
        conversationId: null,
        enabled: false,
        role: 'owner',
        maySend: true,
        refusal: null,
        members: [],
        people: [],
        byGuid: {},
        me: null,
        turn: null,
        watch: null,
        liveBubble: null,
        liveText: '',
        liveStream: null,
        // The history was drawn again once another member's turn had begun, so its prompt
        // shows with the reply that streams in.
        liveSynced: false,
        // Who else is typing: guid -> {name, colour, until}
        typing: {},
        typingTimer: null,
        // This page's own signal: when it last said the user types, and whether it did
        typingSentAt: 0,
        typingOn: false,
    };

    // A typing signal at most this often while the user types; another member's dots go
    // after this long without one (the throttle and a late signal's worth of room).
    const TYPING_EVERY_MS = 3000;
    const TYPING_SHOW_MS = 7000;

    function esc(text) {
        const div = document.createElement('div');
        div.textContent = text == null ? '' : String(text);
        return div.innerHTML;
    }

    function jsonHeaders() {
        return { 'Content-Type': 'application/json', Accept: 'application/json' };
    }

    // -- People and labels ------------------------------------------------------------

    /**
     * The conversation's members (the Share dialog's), and its people: everyone who can
     * read it, those who reach it through its project too. Messages are labelled from
     * the people; a page given only members (a dialog change) keeps the people it has.
     */
    function setMembers(members, people) {
        state.members = members || [];
        if (people) state.people = people;
        else if (!state.people.length) state.people = state.members;
        state.byGuid = {};
        state.members.concat(state.people).forEach(m => {
            if (!state.byGuid[m.user_guid] || state.people.includes(m)) state.byGuid[m.user_guid] = m;
            if (m.is_me) state.me = m.user_guid;
        });
    }

    function isShared() {
        return state.enabled && state.people.length > 1;
    }

    /** The participant a message belongs to: {name, initials, colour, isMe}, or null. */
    function participantOf(msg) {
        if (!isShared() || !msg) return null;
        const guid = msg.user_guid || '';
        const member = state.byGuid[guid];
        const sender = msg.sender || {};
        if (!member && !sender.name) return null;
        return {
            guid,
            name: member ? member.name : sender.name,
            initials: member ? member.initials : (sender.initials || '?'),
            colour: member ? member.colour : 0,
            isMe: guid === state.me,
        };
    }

    /** The sender of a user message, which begins a turn ({guid, colour}), or null when
     * the conversation is not shared. */
    function senderOf(msg) {
        const who = participantOf(msg);
        return who ? { guid: who.guid, colour: who.colour } : null;
    }

    // -- Turns: a prompt and every Spark message it produced, as one block ----------------

    // Elements that never join a turn: the working indicator keeps itself last, and the
    // empty state and a closed view stand alone.
    function standsAlone(el) {
        return el.classList.contains('working-status') || el.classList.contains('chat-empty-state') ||
            el.classList.contains('alert-app');
    }

    function makeTurn(guid, colour) {
        const turn = document.createElement('div');
        turn.className = colour ? `chat-turn participant-${colour}` : 'chat-turn';
        turn.dataset.sender = guid;
        return turn;
    }

    /**
     * Group the conversation into turns: each user message that names its sender begins
     * a turn, and what follows it (Spark's messages, tool activity, cards) joins it until
     * the next one. Only the first Spark message of a turn says whose turn it answers.
     * Idempotent; nothing happens in a conversation that is not shared, whose messages
     * name no sender.
     */
    function groupTurns() {
        const container = document.getElementById('chat-messages');
        if (!container) return;
        let turn = null;
        [...container.children].forEach(child => {
            if (child.classList.contains('chat-turn')) { turn = child; return; }
            if (standsAlone(child)) return;
            if (child.classList.contains('chat-message-wrapper') && child.classList.contains('user') &&
                    child.dataset.sender) {
                turn = makeTurn(child.dataset.sender, Number(child.dataset.colour) || 0);
                container.insertBefore(turn, child);
                turn.appendChild(child);
                return;
            }
            if (turn) turn.appendChild(child);
        });
        container.querySelectorAll('.chat-turn').forEach(block => {
            block.querySelectorAll('.chat-message.assistant .replying-to').forEach((label, index) => {
                label.hidden = index > 0;
            });
        });
    }

    let grouping = null;

    function watchTurns() {
        const container = document.getElementById('chat-messages');
        if (!container || grouping || !window.MutationObserver) return;
        grouping = new MutationObserver(() => groupTurns());
        grouping.observe(container, { childList: true });
    }

    /** The header HTML of a message bubble in a shared conversation, or null (use the usual). */
    function headerFor(role, msg) {
        const who = participantOf(msg);
        if (!who) return null;
        const cls = who.colour ? `participant-${who.colour}` : '';
        if (role === 'assistant') {
            return `
                <div class="message-header">
                    <span class="d-flex align-items-center gap-1">
                        <i class="bi bi-robot" style="color: var(--app-accent);" aria-hidden="true"></i>
                        <strong style="font-size: 0.8125rem;">Spark</strong>
                        <span class="replying-to ${cls}">Replying to <span class="participant-name">${esc(who.name)}</span></span>
                    </span>
                </div>`;
        }
        const label = who.isMe ? `${esc(who.name)} (you)` : esc(who.name);
        return `
            <div class="message-header">
                <span class="d-flex align-items-center gap-1 ${cls}">
                    <span class="participant-initials" aria-hidden="true">${esc(who.initials)}</span>
                    <span class="participant-name">${label}</span>
                </span>
            </div>`;
    }

    /** The colour class of a message bubble (user messages carry the sender's colour). */
    function bubbleClass(role, msg) {
        const who = participantOf(msg);
        if (!who || !who.colour) return '';
        return `participant participant-${who.colour}`;
    }

    // -- The composer -----------------------------------------------------------------

    function setComposer() {
        const input = document.getElementById('chat-input');
        const button = document.getElementById('btn-send');
        const waiting = document.getElementById('turn-waiting');
        if (!input || !button) return;
        const ownStream = typeof currentStreamId !== 'undefined' && currentStreamId;
        const attached = !!(window.SparkTurnAttach && SparkTurnAttach.attached());
        const otherTurn = state.turn && state.turn.user_guid !== state.me && !ownStream && !attached;
        let reason = null;
        if (!state.maySend) reason = state.refusal || 'You have read-only access to this conversation.';
        else if (attached) reason = 'Spark is still answering your message. Stop it to send another.';
        else if (otherTurn) reason = `Waiting for ${state.turn.name}'s turn to finish`;
        input.disabled = !!reason;
        // While a turn of the user's own runs the button is its Stop
        if (!ownStream && !attached) button.disabled = !!reason;
        input.placeholder = reason || 'Type a message...';
        if (waiting) {
            waiting.textContent = reason || '';
            waiting.hidden = !reason;
        }
    }

    // -- Header: the sharing icon and owner-only controls --------------------------------

    function setHeader() {
        const indicator = document.getElementById('shared-indicator');
        if (indicator) {
            indicator.hidden = !isShared();
            const names = state.people.map(m => `${m.name} (${m.role === 'viewer' ? 'read-only' : m.role})`);
            indicator.title = `Shared with: ${names.join(', ')}`;
            indicator.setAttribute('aria-label', indicator.title);
            const people = document.getElementById('shared-people');
            if (people) {
                people.innerHTML = state.people.map(m =>
                    `<span class="participant-initials participant-${m.colour}" title="${esc(m.name)}">${esc(m.initials)}</span>`
                ).join('');
            }
        }
        const owner = state.role === 'owner';
        document.querySelectorAll('[data-owner-only]').forEach(el => { el.hidden = !owner; });
        const share = document.getElementById('btn-share');
        if (share) share.hidden = !(state.enabled && owner);
    }

    async function refresh() {
        if (!state.conversationId) return;
        try {
            const resp = await fetch(`/chat/${state.conversationId}/api/info`, { headers: { Accept: 'application/json' } });
            if (resp.status === 404) return closeView('removed');
            if (!resp.ok) return;
            const info = await resp.json();
            state.role = info.my_role || 'owner';
            state.maySend = info.may_send !== false;
            state.refusal = info.send_refusal || null;
            state.enabled = !!info.sharing;
            state.turn = info.turn || null;
            setMembers(info.members, info.participants || info.members);
            setHeader();
            setComposer();
            if (document.getElementById('shareModal') && document.getElementById('shareModal').classList.contains('show')) {
                renderMembers();
            }
        } catch (err) {
            // The page keeps working; the next event refreshes again.
        }
    }

    // -- Following the conversation live ----------------------------------------------

    function liveBubble(name) {
        // Kept while the history is drawn again (it is put back after it), never made twice
        if (state.liveBubble) return state.liveBubble;
        const container = document.getElementById('chat-messages');
        if (!container) return null;
        const wrapper = document.createElement('div');
        wrapper.className = 'chat-message-wrapper assistant';
        wrapper.id = 'live-turn';
        wrapper.innerHTML = `
            <div class="chat-message assistant">
                <div class="message-header"><span class="d-flex align-items-center gap-1">
                    <i class="bi bi-robot" style="color: var(--app-accent);" aria-hidden="true"></i>
                    <strong style="font-size: 0.8125rem;">Spark</strong>
                    <span class="replying-to">Replying to ${esc(name)}</span>
                </span></div>
                <div class="markdown-content" aria-live="polite"><em>${esc(name)} is waiting for a reply…</em></div>
            </div>`;
        // Until the history brings the turn's prompt the reply stands in a block of the
        // sender's own, so it never joins the turn before it
        const sender = state.turn ? state.turn.user_guid : '';
        const member = state.byGuid[sender];
        if (isShared() && sender) {
            const block = makeTurn(sender, member ? member.colour : 0);
            block.dataset.live = '1';
            block.appendChild(wrapper);
            container.appendChild(block);
        } else {
            container.appendChild(wrapper);
        }
        state.liveBubble = wrapper;
        return wrapper;
    }

    function dropLiveBubble() {
        if (state.liveBubble) {
            const block = state.liveBubble.closest('.chat-turn[data-live]');
            state.liveBubble.remove();
            if (block) block.remove();
            state.liveBubble = null;
        }
        state.liveText = '';
        state.liveSynced = false;
    }

    /** The history was drawn again: another member's reply so far goes back under it, in
     * its turn (the last one, whose prompt the history now holds). */
    function redrawLive() {
        const container = document.getElementById('chat-messages');
        if (!state.liveBubble || !container || container.contains(state.liveBubble)) return;
        container.appendChild(state.liveBubble);
        const body = state.liveBubble.querySelector('.markdown-content');
        if (body && state.liveText) {
            if (typeof renderMarkdownInto === 'function') renderMarkdownInto(body, state.liveText);
            else body.textContent = state.liveText;
        }
    }

    /** Another member's turn has produced something, so its prompt is stored: draw the
     * history again, once, so the prompt shows in the turn with the reply. */
    function syncLive() {
        if (state.liveSynced || !isShared()) return;
        state.liveSynced = true;
        if (typeof loadChatHistory === 'function') loadChatHistory(state.conversationId);
    }

    function streaming() {
        return typeof isRequestInProgress === 'function' && isRequestInProgress();
    }

    /** The event belongs to this page's own stream (the turn it started). */
    function isMine(data) {
        if (typeof currentStreamId !== 'undefined' && currentStreamId && data.stream_id === currentStreamId) return true;
        // A page has one stream, and one turn at a time runs: the user's own turn while
        // this page streams is this page's (its stream id may not have arrived yet)
        return !!state.me && data.user_guid === state.me && streaming();
    }

    /** A turn of the user's own that this page did not start. */
    function isOwnElsewhere(data) {
        return !!state.me && data.user_guid === state.me && !isMine(data);
    }

    function attach() {
        return window.SparkTurnAttach || null;
    }

    /** A live event of the turn this page attached to (deltas and tools name no sender). */
    function forAttached(data) {
        const a = attach();
        return !!a && a.attached() && !!data.stream_id && data.stream_id === a.streamId();
    }

    function onEvent(kind, data) {
        if (kind === 'ready') {
            if (data.me) state.me = data.me;
            // The browser reconnects with the address it first opened, which may say the
            // page could be seen: a hidden page says it cannot.
            if (window.SparkPresence && !SparkPresence.visible()) SparkPresence.report();
            state.turn = data.turn || null;
            if (state.turn && isOwnElsewhere(state.turn) && attach()) attach().attach(state.turn);
            else if (!state.turn && attach() && attach().attached()) {
                // The turn ended while the view was away: the history has the reply
                attach().detach();
                if (typeof loadChatHistory === 'function') loadChatHistory(state.conversationId);
            }
            setComposer();
            return;
        }
        // The user's own turn, for this page when it did not start it.
        if (kind === 'turn_state' || kind === 'turn_text' || kind === 'agent' || kind === 'compaction') {
            if (isMine(data) || streaming() || !attach()) return;
            if (kind === 'turn_state') attach().state(data);
            else if (kind === 'turn_text') attach().text(data);
            else if (kind === 'agent') attach().agent(data);
            else attach().compaction(data);
            return;
        }
        if (kind === 'prompt') {
            // The page that started the turn has it from its own stream already
            if (!streaming() && attach()) attach().prompt(data);
            return;
        }
        if (kind === 'prompt_closed') {
            if (typeof closePrompt === 'function') closePrompt(data.request_id);
            return;
        }
        if (kind === 'buttons_changed') {
            // A reply set was chosen or a toggle changed: buttons.js reads them again.
            if (window.SparkButtons) SparkButtons.live(kind, data);
            return;
        }
        if (kind === 'turn_started') {
            // The conversation moves on: reply sets on screen lock (buttons.js).
            if (window.SparkButtons) SparkButtons.live(kind, data);
            state.turn = { user_guid: data.user_guid, name: data.name, stream_id: data.stream_id };
            if (isOwnElsewhere(data) && attach()) attach().attach(data);
            setComposer();
            stopTyping(data.user_guid);
            if (!isMine(data) && data.user_guid !== state.me) {
                dropLiveBubble();
                liveBubble(data.name);
                if (typeof scrollToBottom === 'function') scrollToBottom();
            }
            return;
        }
        if (kind === 'delta') {
            if (forAttached(data)) { attach().text(data); return; }
            if (isMine(data) || !state.turn || state.turn.user_guid === state.me) return;
            state.liveText += data.text || '';
            syncLive();
            const bubble = liveBubble(state.turn.name);
            const body = bubble && bubble.querySelector('.markdown-content');
            if (body && typeof renderMarkdownInto === 'function') renderMarkdownInto(body, state.liveText);
            else if (body) body.textContent = state.liveText;
            if (typeof scrollToBottom === 'function') scrollToBottom();
            return;
        }
        if (kind === 'artefacts_changed') {
            // Someone renamed an artefact: the panel asks for its list again.
            if (window.SparkSidecar) SparkSidecar.refresh();
            return;
        }
        if (kind === 'tool') {
            // A tool that ended may have made an artefact, whoever's turn it is.
            if (data.phase === 'end' && window.SparkSidecar) SparkSidecar.refresh();
            if (forAttached(data)) {
                attach().tool(data);
                return;
            }
            if (isMine(data) || !state.turn || state.turn.user_guid === state.me) return;
            syncLive();
            // A document shown in another member's turn opens in this viewer's pane too.
            if (data.phase === 'end' && data.card && window.SparkPreview) {
                const card = SparkPreview.parse(`${SparkPreview.MARKER} ${JSON.stringify(data.card)}`);
                if (card) SparkPreview.open(card, { focus: false });
            }
            const bubble = liveBubble(state.turn.name);
            const body = bubble && bubble.querySelector('.markdown-content');
            if (body && data.phase === 'approval') {
                body.innerHTML = `<em>Waiting for ${esc(state.turn.name)} to approve a tool</em>`;
            } else if (body && data.phase === 'start' && !state.liveText) {
                body.innerHTML = `<em>Using ${esc(data.tool_name)}…</em>`;
            }
            return;
        }
        if (kind === 'turn_finished') {
            const mine = isMine(data);
            const ownElsewhere = isOwnElsewhere(data);
            state.turn = null;
            dropLiveBubble();
            // The page that started the turn has its final reply from its own stream; a
            // page that attached to it (or follows another person's) reloads the history
            if (ownElsewhere && attach() && attach().finished(data)) {
                setComposer();
                return;
            }
            setComposer();
            if (!mine && typeof loadChatHistory === 'function') loadChatHistory(state.conversationId);
            return;
        }
        if (kind === 'members_changed') {
            refresh();
            return;
        }
        if (kind === 'typing') {
            if (data.typing) startTyping(data);
            else stopTyping(data.user_guid);
            return;
        }
        if (kind === 'removed' || kind === 'deleted') {
            closeView(kind);
        }
    }

    function closeView(kind) {
        if (state.watch) { state.watch.close(); state.watch = null; }
        const input = document.getElementById('chat-input');
        const button = document.getElementById('btn-send');
        if (input) { input.disabled = true; input.placeholder = ''; }
        if (button) button.disabled = true;
        const text = kind === 'deleted'
            ? 'This conversation was deleted by its owner.'
            : 'You no longer have access to this conversation.';
        const container = document.getElementById('chat-messages');
        if (container) {
            container.innerHTML = `<div class="alert-app alert-app-danger" role="alert">${text}
                <a href="/conversations">Back to conversations</a></div>`;
        }
    }

    // -- Who else is typing ---------------------------------------------------------------

    function renderTyping() {
        const box = document.getElementById('typing-indicator');
        if (!box) return;
        const now = Date.now();
        Object.keys(state.typing).forEach(guid => {
            if (state.typing[guid].until <= now) delete state.typing[guid];
        });
        const people = Object.values(state.typing);
        if (state.typingTimer) { clearTimeout(state.typingTimer); state.typingTimer = null; }
        if (!people.length) {
            box.hidden = true;
            return;
        }
        const names = people.map(p => p.name);
        let text;
        if (names.length === 1) text = `${names[0]} is typing`;
        else if (names.length === 2) text = `${names[0]} and ${names[1]} are typing`;
        else text = 'Several people are typing';
        box.querySelector('.typing-names').textContent = text;
        box.className = people.length === 1 && people[0].colour
            ? `typing-indicator participant-${people[0].colour}` : 'typing-indicator';
        box.hidden = false;
        // Look again when the next person's dots are due to go
        const next = Math.min(...people.map(p => p.until)) - now;
        state.typingTimer = setTimeout(() => { state.typingTimer = null; renderTyping(); }, Math.max(next, 50));
    }

    /** Another member types: their dots show until a stop, their turn, or a few quiet seconds. */
    function startTyping(data) {
        const guid = data.user_guid || '';
        if (!guid || guid === state.me || !isShared()) return;
        const member = state.byGuid[guid];
        state.typing[guid] = {
            name: member ? member.name : (data.name || 'Someone'),
            colour: member ? member.colour : 0,
            until: Date.now() + TYPING_SHOW_MS,
        };
        renderTyping();
    }

    function stopTyping(guid) {
        if (!guid || !state.typing[guid]) return;
        delete state.typing[guid];
        renderTyping();
    }

    function sendTyping(typing, keepalive) {
        if (!state.conversationId) return;
        try {
            const sent = fetch('/stream/typing', {
                method: 'POST',
                headers: jsonHeaders(),
                body: JSON.stringify({ conversation_id: state.conversationId, typing }),
                keepalive: !!keepalive,
            });
            if (sent && sent.catch) sent.catch(() => {});
        } catch (err) {
            // A lost signal costs only the dots
        }
    }

    /** The composer changed: tell the others the user types (throttled), or that they stopped. */
    function onComposerInput() {
        const input = document.getElementById('chat-input');
        if (!input || !isShared() || !state.maySend) return;
        if (!input.value.trim()) { typingStopped(false); return; }
        const now = Date.now();
        if (state.typingOn && now - state.typingSentAt < TYPING_EVERY_MS) return;
        state.typingOn = true;
        state.typingSentAt = now;
        sendTyping(true, false);
    }

    /** The user stopped typing (cleared the box, sent, or left the page): tell the others once. */
    function typingStopped(leaving) {
        if (!state.typingOn) return;
        state.typingOn = false;
        state.typingSentAt = 0;
        sendTyping(false, leaving);
    }

    function watchComposer() {
        const input = document.getElementById('chat-input');
        if (input) input.addEventListener('input', onComposerInput);
        const form = document.getElementById('chat-form');
        if (form) form.addEventListener('submit', () => typingStopped(false));
        window.addEventListener('pagehide', () => typingStopped(true));
    }

    const LIVE_EVENTS = [
        'ready', 'turn_started', 'delta', 'tool', 'turn_finished', 'artefacts_changed',
        'members_changed', 'member_removed', 'removed', 'deleted',
        'prompt', 'prompt_closed', 'turn_state', 'turn_text', 'agent', 'compaction', 'typing',
        'buttons_changed',
    ];

    function watch() {
        if (state.watch || !window.EventSource || !state.conversationId) return;
        let url = `/stream/conversation?conversation_id=${state.conversationId}`;
        // The page names itself and says whether it can be seen (chat.js reports changes).
        if (window.SparkPresence) {
            url += `&page=${encodeURIComponent(SparkPresence.id())}&visible=${SparkPresence.visible() ? 1 : 0}`;
        }
        const source = new EventSource(url);
        LIVE_EVENTS.forEach(kind => source.addEventListener(kind, e => {
            let data = {};
            try { data = JSON.parse(e.data || '{}'); } catch (err) { data = {}; }
            onEvent(kind, data);
        }));
        source.onerror = () => {
            // The browser reconnects by itself; a refused reconnect means access is gone
            // (server mode), or the view is opened again on returning to the tab.
            if (source.readyState === EventSource.CLOSED) {
                if (state.watch === source) state.watch = null;
                if (state.enabled) refresh();
            }
        };
        state.watch = source;
    }

    /** Open the live view again (a lost connection): its ready event attaches to a turn. */
    function reattach() {
        if (state.watch) { state.watch.close(); state.watch = null; }
        watch();
    }

    function onVisible() {
        if (document.visibilityState !== 'visible') return;
        if (!state.watch || state.watch.readyState === EventSource.CLOSED) {
            state.watch = null;
            watch();
        }
    }

    // -- The Share dialog -------------------------------------------------------------

    const ROLES = [['contributor', 'Contributor'], ['viewer', 'Read-only']];

    function roleSelect(current, id) {
        return `<select class="form-select form-select-sm" style="width: auto;" id="${id}" aria-label="Role">` +
            ROLES.map(([v, label]) => `<option value="${v}"${v === current ? ' selected' : ''}>${label}</option>`).join('') +
            '</select>';
    }

    function renderMembers() {
        const box = document.getElementById('share-members');
        if (!box) return;
        box.innerHTML = state.members.map(m => {
            const name = `<span class="participant-initials participant-${m.colour}" aria-hidden="true">${esc(m.initials)}</span>
                <span class="share-person-name">${esc(m.name)}${m.is_me ? ' (you)' : ''}</span>`;
            if (m.role === 'owner') {
                return `<div class="share-person">${name}<span class="badge text-bg-secondary">Owner</span></div>`;
            }
            const sel = `member-role-${m.user_guid}`;
            return `<div class="share-person" data-guid="${esc(m.user_guid)}">${name}
                ${roleSelect(m.role, sel)}
                <button type="button" class="btn btn-app-ghost btn-sm" data-act="transfer">Make owner</button>
                <button type="button" class="btn btn-app-ghost btn-sm" style="color: var(--app-danger);" data-act="remove" aria-label="Remove ${esc(m.name)}">Remove</button>
            </div>`;
        }).join('');
        box.querySelectorAll('.share-person[data-guid]').forEach(row => {
            const guid = row.dataset.guid;
            const select = row.querySelector('select');
            if (select) select.addEventListener('change', () => changeRole(guid, select.value));
            row.querySelector('[data-act="remove"]').addEventListener('click', () => removeMember(guid));
            row.querySelector('[data-act="transfer"]').addEventListener('click', () => transferTo({ user_guid: guid }));
        });
    }

    async function post(url, body) {
        const resp = await fetch(url, { method: 'POST', headers: jsonHeaders(), body: JSON.stringify(body) });
        let data = {};
        try { data = await resp.json(); } catch (err) { data = {}; }
        if (!resp.ok) throw new Error(data.error || 'The change was not saved.');
        return data;
    }

    function toast(kind, title, text) {
        if (window.AppToast && AppToast[kind]) AppToast[kind](title, text);
    }

    async function addPerson(userId, role) {
        try {
            const data = await post(`/conversations/api/${state.conversationId}/members`, { user_id: userId, role });
            setMembers(data.members);
            renderMembers();
            setHeader();
            document.getElementById('share-search').value = '';
            document.getElementById('share-results').innerHTML = '';
            toast('success', 'Shared', 'They can open it from Shared with me.');
        } catch (err) {
            toast('danger', 'Not shared', err.message);
        }
    }

    async function changeRole(guid, role) {
        try {
            const data = await post(`/conversations/api/${state.conversationId}/members`, { user_guid: guid, role });
            setMembers(data.members);
            renderMembers();
        } catch (err) {
            toast('danger', 'Not changed', err.message);
        }
    }

    async function removeMember(guid) {
        const member = state.byGuid[guid];
        if (!confirm(`Remove ${member ? member.name : 'this person'}? They lose access at once.`)) return;
        const resp = await fetch(`/conversations/api/${state.conversationId}/members/${encodeURIComponent(guid)}`, { method: 'DELETE' });
        if (!resp.ok) { toast('danger', 'Not removed', 'The change was not saved.'); return; }
        await refresh();
        renderMembers();
    }

    async function transferTo(target) {
        const member = target.user_guid ? state.byGuid[target.user_guid] : null;
        const name = member ? member.name : (target.name || 'this person');
        if (!confirm(`Make ${name} the owner? They take over sharing, settings and deletion, and you become a contributor.`)) return;
        try {
            await post(`/conversations/api/${state.conversationId}/transfer`, target);
            toast('success', 'Transferred', `${name} is now the owner.`);
            const modal = window.bootstrap && bootstrap.Modal.getInstance(document.getElementById('shareModal'));
            if (modal) modal.hide();
            await refresh();
        } catch (err) {
            toast('danger', 'Not transferred', err.message);
        }
    }

    let searchTimer = null;
    let limitPromise = null;

    function projectLimit() {
        if (!window.SparkProjects || !SparkProjects.pickerLimit) return Promise.resolve(null);
        if (!limitPromise) limitPromise = SparkProjects.pickerLimit(state.conversationId).catch(() => null);
        return limitPromise;
    }

    function search(query) {
        clearTimeout(searchTimer);
        const box = document.getElementById('share-results');
        if (query.trim().length < 2) { box.innerHTML = ''; return; }
        searchTimer = setTimeout(async () => {
            const resp = await fetch(`/conversations/api/people?q=${encodeURIComponent(query.trim())}`, { headers: { Accept: 'application/json' } });
            let people = resp.ok ? await resp.json() : [];
            // A conversation in a project is shared only with the project's people (PC9).
            const limit = await projectLimit();
            people = window.SparkProjects ? SparkProjects.pickerPeople(people, limit) : people;
            const note = document.getElementById('share-project-note');
            if (note) {
                note.hidden = !limit;
                note.textContent = limit
                    ? 'This conversation is in a project: you can share it only with people who have access to the project.'
                    : '';
            }
            const known = new Set(state.members.map(m => m.name));
            if (!people.length) { box.innerHTML = '<div class="form-text">No one found.</div>'; return; }
            box.innerHTML = people.map((p, i) => `
                <div class="share-person" data-id="${esc(p.id)}">
                    <span class="share-person-name">${esc(p.name)}<br><small style="color: var(--app-text-muted);">${esc(p.email)}</small></span>
                    ${roleSelect('viewer', `new-role-${i}`)}
                    <button type="button" class="btn btn-app-primary btn-sm" data-act="add"${known.has(p.name) ? ' disabled' : ''}>Add</button>
                    <button type="button" class="btn btn-app-ghost btn-sm" data-act="transfer">Make owner</button>
                </div>`).join('');
            box.querySelectorAll('.share-person[data-id]').forEach(row => {
                const id = row.dataset.id;
                row.querySelector('[data-act="add"]').addEventListener('click', () => addPerson(id, row.querySelector('select').value));
                row.querySelector('[data-act="transfer"]').addEventListener('click', () =>
                    transferTo({ user_id: id, name: row.querySelector('.share-person-name').firstChild.textContent }));
            });
        }, 250);
    }

    function openDialog() {
        limitPromise = null;
        renderMembers();
        const el = document.getElementById('shareModal');
        if (el && window.bootstrap) bootstrap.Modal.getOrCreateInstance(el).show();
    }

    // -- Start --------------------------------------------------------------------------

    async function init(options) {
        state.conversationId = options.conversationId;
        state.enabled = !!options.sharing;
        state.role = options.role || 'owner';
        const share = document.getElementById('btn-share');
        if (share) share.addEventListener('click', openDialog);
        const input = document.getElementById('share-search');
        if (input) input.addEventListener('input', () => search(input.value));
        setHeader();
        watchTurns();
        watchComposer();
        if (state.enabled) await refresh();
        // Both modes follow the conversation live: a turn of the user's own that runs on
        // (they came back to it) is attached to as soon as the view is ready.
        watch();
        document.addEventListener('visibilitychange', onVisible);
    }

    window.SparkSharing = {
        init,
        mine: () => ({ user_guid: state.me }),
        refresh,
        reattach,
        headerFor,
        bubbleClass,
        senderOf,
        groupTurns,
        redrawLive,
        setComposer,
        isShared,
        _onEvent: onEvent,
    };
})();
