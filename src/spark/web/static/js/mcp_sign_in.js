/**
 * Signing in to MCP servers, and their status in plain words (the tools panel and the chat).
 *
 * The person's own servers come from GET /mcp/servers: each server their roles are granted,
 * its sign-in mode (shared, or per_user: each person signs in) and its state for them. Nothing
 * here ever sees a token: the sign-in route answers only the authorisation server's address,
 * which goes straight to the sign-in window and is never written into this page, its address
 * or a log line. The binding cookie the route sets is HttpOnly and scoped to the callback.
 *
 * Sign in opens a small window first (inside the click, so a pop-up blocker lets it through),
 * then asks the server to start the sign-in and sends that window to the authorisation server.
 * When the window closes, the person's state is read again. A blocked window is explained,
 * never worked around by leaving the page.
 *
 *   SparkMCPSignIn.decorate(container)   fills each [data-mcp-server] row's .mcp-sign-in-slot
 *                                         with its status and, for a per-user server, Sign in
 *                                         or Sign out (the conversation's Tools tab)
 *   SparkMCPSignIn.chatNotice(mcp)        a tool answered that its server cannot take the call:
 *                                         a sign-in card (signInRequired) or a status line
 *                                         (mcpStatus of a shared server), in the conversation
 *   SparkMCPSignIn.signIn(name) / signOut(name) / servers()
 *
 * Every value from the server is set as text; nothing is parsed as markup.
 */
const SparkMCPSignIn = (function () {
    const WORDS = {
        connected: 'Connected',
        signed_in: 'Signed in',
        connecting: 'Connecting',
        reconnecting: 'Reconnecting',
        failed: 'Failed',
        not_signed_in: 'Not signed in',
        sign_in_expired: 'Sign-in expired',
        busy: 'Busy',
    };
    const TONES = {
        connected: 'success',
        signed_in: 'success',
        connecting: 'info',
        reconnecting: 'warning',
        failed: 'danger',
        not_signed_in: 'warning',
        sign_in_expired: 'warning',
        busy: 'warning',
    };
    const SIGNED_IN = new Set(['connected', 'signed_in', 'reconnecting']);
    const SIGN_IN_STATES = new Set(['not_signed_in', 'sign_in_expired']);
    const BLOCKED = 'Your browser blocked the sign-in window. Allow pop-ups for this site, '
        + 'then choose Sign in again.';
    const WINDOW_NAME = 'spark-mcp-sign-in';
    const WAIT_MS = 10 * 60 * 1000; // a sign-in lapses after ten minutes
    const POLL_MS = 400;

    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    function stateOf(server) {
        return String((server && server.status && server.status.state) || '');
    }

    function words(state) { return WORDS[state] || 'Unknown'; }

    /** Whether the caller holds a sign-in (the server says so for a per-user server). */
    function signedIn(server) {
        const status = (server && server.status) || {};
        if (typeof status.signed_in === 'boolean') return status.signed_in;
        return SIGNED_IN.has(stateOf(server));
    }

    /** A status badge: the state in words, its sentence on hover and for screen readers. */
    function badge(server) {
        const state = stateOf(server);
        const span = el('span', `badge-app badge-app-${TONES[state] || 'secondary'} mcp-status`, words(state));
        span.dataset.state = state;
        const message = String((server && server.status && server.status.message) || '');
        if (message) span.title = message;
        span.setAttribute('role', 'status');
        span.setAttribute('aria-label', `${server.name}: ${words(state)}`);
        return span;
    }

    /** The caller's own servers, [] when they cannot be read. */
    async function servers() {
        try {
            const resp = await fetch('/mcp/servers', { headers: { Accept: 'application/json' } });
            if (!resp.ok) return [];
            const list = await resp.json();
            return Array.isArray(list) ? list : [];
        } catch (err) {
            return [];
        }
    }

    async function serverNamed(name) {
        return (await servers()).find(s => s.name === name) || null;
    }

    function waitClosed(win) {
        return new Promise(resolve => {
            const start = Date.now();
            const timer = setInterval(() => {
                let closed = true;
                try { closed = win.closed; } catch (err) { closed = true; }
                if (closed || Date.now() - start > WAIT_MS) {
                    clearInterval(timer);
                    resolve(closed);
                }
            }, POLL_MS);
        });
    }

    /**
     * Sign the caller in to per-user server ``name``. Resolves with
     * {outcome: 'signed_in' | 'blocked' | 'failed' | 'incomplete', message, server}.
     * Call it from the click itself, so the window opens inside the person's gesture.
     */
    async function signIn(name) {
        let win = null;
        try {
            win = window.open('about:blank', WINDOW_NAME, 'popup=yes,width=520,height=720');
        } catch (err) {
            win = null;
        }
        if (!win) return { outcome: 'blocked', message: BLOCKED, server: null };
        let body = {};
        try {
            const resp = await fetch(`/mcp/servers/${encodeURIComponent(name)}/sign-in`, { method: 'POST' });
            body = await resp.json().catch(() => ({}));
        } catch (err) {
            win.close();
            return { outcome: 'failed', message: 'Spark could not be reached. Try again.', server: null };
        }
        if (body.status === 'signed_in') {
            win.close();
            return { outcome: 'signed_in', message: `Signed in to ${name}.`, server: await serverNamed(name) };
        }
        if (body.status !== 'redirect' || typeof body.authorization_url !== 'string') {
            win.close();
            return { outcome: 'failed', message: String(body.message || 'The sign-in could not start.'), server: null };
        }
        // The window gets the address; this page keeps nothing of it.
        try { win.opener = null; } catch (err) { /* already cut off */ }
        win.location.replace(body.authorization_url);
        body = null;
        const closed = await waitClosed(win);
        if (!closed) { try { win.close(); } catch (err) { /* gone */ } }
        const server = await serverNamed(name);
        if (server && signedIn(server)) {
            return { outcome: 'signed_in', message: `Signed in to ${name}.`, server };
        }
        return {
            outcome: 'incomplete',
            message: `The sign-in to ${name} did not complete. Choose Sign in to try again.`,
            server,
        };
    }

    /** Sign the caller out of per-user server ``name``, after they confirm. */
    async function signOut(name) {
        if (!window.confirm(`Sign out of ${name}? Its tools stop working for you until you sign in again.`)) {
            return false;
        }
        try {
            const resp = await fetch(`/mcp/servers/${encodeURIComponent(name)}/sign-out`, { method: 'POST' });
            return resp.ok;
        } catch (err) {
            return false;
        }
    }

    // -- The tools panel ---------------------------------------------------------------

    function fillSlot(slot, server, refresh, say) {
        slot.replaceChildren();
        slot.classList.add('d-inline-flex', 'align-items-center', 'gap-1');
        slot.appendChild(badge(server));
        if (server.sign_in_mode !== 'per_user') return;
        if (signedIn(server)) {
            const out = el('button', 'btn btn-app-ghost btn-sm mcp-sign-out', 'Sign out');
            out.type = 'button';
            out.setAttribute('aria-label', `Sign out of ${server.name}`);
            out.addEventListener('click', async () => {
                out.disabled = true;
                const done = await signOut(server.name);
                await refresh();
                if (done) say(server.name, `Signed out of ${server.name}.`, false);
                else out.disabled = false;
            });
            slot.appendChild(out);
            return;
        }
        const button = el('button', 'btn btn-app-outline btn-sm mcp-sign-in', 'Sign in');
        button.type = 'button';
        button.setAttribute('aria-label', `Sign in to ${server.name}`);
        button.addEventListener('click', async () => {
            button.disabled = true;
            say(server.name, '', false);
            const result = await signIn(server.name);
            await refresh();
            say(server.name, result.message, result.outcome !== 'signed_in');
        });
        slot.appendChild(button);
    }

    /** A row for a granted server the tools list does not show (not connected for now). */
    function extraRow(server) {
        const row = el('div', 'd-flex flex-column px-3 py-2 mb-2');
        row.dataset.mcpServer = server.name;
        row.style.cssText = 'border:1px solid var(--app-border); border-radius:0.5rem;';
        const head = el('div', 'd-flex align-items-center gap-2 flex-wrap');
        const icon = el('i', 'bi bi-hdd-network');
        icon.setAttribute('aria-hidden', 'true');
        icon.style.color = 'var(--app-accent)';
        const name = el('strong', '', server.name);
        name.style.fontSize = '0.875rem';
        head.append(icon, name, el('span', 'mcp-sign-in-slot'));
        const note = el('div', 'mcp-sign-in-note pt-1');
        note.style.fontSize = '0.75rem';
        note.hidden = true;
        row.append(head, note);
        return row;
    }

    /**
     * Fill each [data-mcp-server] row in ``container`` with the caller's status and
     * controls. A granted server with no row (its tools are not listed while it is not
     * connected, or until the person signs in) gets a row of its own in
     * ``.mcp-sign-in-extra``, when the container has one.
     */
    async function decorate(container) {
        if (!container) return;
        const refresh = () => decorate(container);
        const say = (name, text, alert) => {
            const row = [...container.querySelectorAll('[data-mcp-server]')].find(r => r.dataset.mcpServer === name);
            const note = row && row.querySelector('.mcp-sign-in-note');
            if (!note) return;
            note.textContent = text;
            note.setAttribute('role', alert ? 'alert' : 'status');
            note.hidden = !text;
        };
        const mine = await servers();
        const extra = container.querySelector('.mcp-sign-in-extra');
        if (extra) {
            extra.replaceChildren();
            const listed = new Set([...container.querySelectorAll('[data-mcp-server]')].map(r => r.dataset.mcpServer));
            const missing = mine.filter(s => !listed.has(s.name));
            if (missing.length) {
                const title = el('div', 'mt-4 mb-2');
                const strong = el('strong', '', 'MCP servers to sign in to or waiting to connect');
                strong.style.fontSize = '0.875rem';
                title.appendChild(strong);
                extra.appendChild(title);
                missing.forEach(s => extra.appendChild(extraRow(s)));
            }
        }
        const byName = new Map(mine.map(s => [s.name, s]));
        container.querySelectorAll('[data-mcp-server]').forEach(row => {
            const slot = row.querySelector('.mcp-sign-in-slot');
            const server = byName.get(row.dataset.mcpServer);
            if (!slot || !server) return;
            fillSlot(slot, server, refresh, say);
        });
    }

    // -- The conversation ----------------------------------------------------------------

    const openCards = new Map(); // server -> the slot of a card not yet signed in

    function messages() { return document.getElementById('chat-messages'); }

    function wrap(node) {
        const slot = el('div', 'chat-message-wrapper assistant mcp-sign-in-wrapper');
        slot.appendChild(node);
        messages().appendChild(slot);
        return slot;
    }

    function retryText(server) {
        return `I have signed in to ${server}. Please try that step again.`;
    }

    /** The card for a tool that needs the caller to sign in to ``info.server``. */
    function card(info) {
        const name = String(info.server || '');
        const expired = info.status === 'sign_in_expired';
        const root = el('div', 'app-card mcp-sign-in-card');
        root.setAttribute('role', 'group');
        root.setAttribute('aria-label', `Sign in to ${name}`);
        root.style.cssText = 'padding:0.75rem 1rem; max-width:36rem; border-left:3px solid var(--app-warning);';
        const title = el('div', 'd-flex align-items-center gap-2 mb-1');
        const icon = el('i', 'bi bi-box-arrow-in-right');
        icon.setAttribute('aria-hidden', 'true');
        title.append(icon, el('strong', 'mcp-sign-in-server', name));
        const text = el('p', 'mb-2 mcp-sign-in-text', expired
            ? `Your sign-in to ${name} has expired. Sign in again so Spark can use its tools for you.`
            : `${name} needs you to sign in before Spark can use its tools for you.`);
        text.style.fontSize = '0.875rem';
        const actions = el('div', 'd-flex align-items-center gap-2');
        const message = el('div', 'mcp-sign-in-message mt-2');
        message.style.fontSize = '0.8125rem';
        message.setAttribute('role', 'status');
        message.setAttribute('aria-live', 'polite');
        const button = el('button', 'btn btn-app-primary btn-sm mcp-card-sign-in', 'Sign in');
        button.type = 'button';
        button.setAttribute('aria-label', `Sign in to ${name}`);
        button.addEventListener('click', async () => {
            button.disabled = true;
            message.textContent = '';
            message.setAttribute('role', 'status');
            const result = await signIn(name);
            if (result.outcome !== 'signed_in') {
                button.disabled = false;
                message.textContent = result.message;
                message.setAttribute('role', 'alert');
                return;
            }
            openCards.delete(name);
            text.textContent = `Signed in to ${name}. Spark can try the step again now.`;
            button.remove();
            const retry = el('button', 'btn btn-app-primary btn-sm mcp-card-retry', 'Try again');
            retry.type = 'button';
            retry.setAttribute('aria-label', `Try the step again with ${name}`);
            retry.addEventListener('click', () => {
                retry.disabled = true;
                if (typeof window.sparkSendReply === 'function') window.sparkSendReply(retryText(name));
            });
            actions.appendChild(retry);
            retry.focus();
        });
        actions.appendChild(button);
        root.append(title, text, actions, message);
        return root;
    }

    /** A shared server's state in plain words, or null when there is nothing to say. */
    function statusLine(info) {
        const name = String(info.server || '');
        const state = String(info.status || '');
        const says = {
            reconnecting: `${name} is reconnecting: Spark lost its connection and is trying again. Try again shortly.`,
            connecting: `${name} is still connecting. Try again shortly.`,
            failed: `${name} could not be reached. Spark has stopped trying for now and tries again at the next use.`,
            busy: `${name} has too many connections open just now. Try again shortly.`,
            not_signed_in: `${name} is not signed in. An administrator needs to sign in to it.`,
            sign_in_expired: `The sign-in to ${name} has expired. An administrator needs to sign in to it again.`,
        };
        if (!says[state]) return null;
        const line = el('div', 'alert-app alert-app-warning mcp-status-notice', says[state]);
        line.setAttribute('role', 'status');
        line.dataset.state = state;
        line.style.cssText = 'font-size:0.8125rem; max-width:36rem;';
        return line;
    }

    /**
     * A tool's server could not take the call: show why. ``mcp`` is the tool event's
     * {signInRequired, mcpStatus}, each {server, status}. One card per server is shown
     * until the person signs in.
     */
    function chatNotice(mcp) {
        if (!mcp || !messages()) return null;
        const needs = mcp.signInRequired;
        if (needs && needs.server && SIGN_IN_STATES.has(String(needs.status))) {
            const name = String(needs.server);
            const open = openCards.get(name);
            if (open && open.isConnected) return open;
            const slot = wrap(card(needs));
            openCards.set(name, slot);
            return slot;
        }
        const status = mcp.mcpStatus;
        if (status && status.server) {
            const line = statusLine(status);
            return line ? wrap(line) : null;
        }
        return null;
    }

    return { BLOCKED, words, badge, servers, signIn, signOut, decorate, chatNotice };
})();
window.SparkMCPSignIn = SparkMCPSignIn;
