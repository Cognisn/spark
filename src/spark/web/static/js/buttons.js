/**
 * Buttons in replies (TB6 to TB13).
 *
 * An add_buttons result carries one line ("[spark-buttons] {set, conversation_id}"):
 * only the set's id. SparkButtons.fill draws the set under the reply from the buttons
 * API, as the person viewing sees it: each button's label, whether they may use it and
 * why not, and what hover and focus show (tool, target, change). A click sends the
 * button's id and nothing else; the server runs the call it saved. Toggles show their
 * state, read for the buttons on screen. A write acting on several items asks first,
 * with the count. Open buttons show their document in the preview pane, with progress
 * while it is fetched. Reply buttons send the chosen label as the user's message through
 * the normal send path, then the set locks (for everyone viewing, live).
 *
 * For later waves: SparkButtons.draw(container, view, options) draws a set view in any
 * container (a table cell), and SparkButtons.refresh(ids) reads the states of the given
 * toggles. For a table, options.refresh false leaves the states to the caller, who shows
 * them with SparkButtons.apply(states) ({button id: on, off or unknown}), and
 * options.onDone(model, answer) is called once each click has its answer (or failed).
 * Every value from the server is set as text; nothing is parsed as markup.
 */
const SparkButtons = (function () {
    const MARKER = '[spark-buttons]';
    const ID = /^[A-Za-z0-9_-]{16,64}$/;
    const KINDS = ['action', 'toggle', 'open'];
    const drawn = new Map(); // set id -> {container, view}
    const nodes = new Map(); // button id -> the drawn buttons for it
    let detailCount = 0;

    /** The set reference a tool result carries, or null. */
    function parse(text) {
        const lines = String(text || '').split('\n');
        for (const line of lines) {
            if (!line.startsWith(MARKER)) continue;
            try {
                const data = JSON.parse(line.slice(MARKER.length).trim());
                const set = String(data.set || '');
                const cid = Number(data.conversation_id);
                if (!ID.test(set) || !Number.isInteger(cid) || cid <= 0) return null;
                return { set, conversation_id: cid };
            } catch (e) {
                return null;
            }
        }
        return null;
    }

    function setUrl(id) { return `/buttons/api/sets/${encodeURIComponent(id)}`; }
    function clickUrl(id) { return `/buttons/api/${encodeURIComponent(id)}/click`; }
    function chooseUrl(id) { return `/buttons/api/${encodeURIComponent(id)}/choose`; }
    function stateUrl(ids) {
        return `/buttons/api/state?ids=${ids.filter(i => ID.test(i)).map(encodeURIComponent).join(',')}`;
    }

    /** What hover and focus say about a button, from the server's detail. */
    function detailText(button) {
        const d = (button && button.detail) || {};
        const parts = [];
        if (d.tool) parts.push(`Runs ${d.tool}`);
        if (d.target) parts.push(`on ${d.target}`);
        let text = parts.join(' ');
        if (d.change) text += (text ? ': ' : '') + d.change;
        if (button && !button.enabled && button.reason) text += (text ? '. ' : '') + button.reason;
        return text;
    }

    /** How a button is drawn: label, whether it may be used, and its pressed state. */
    function buttonModel(button, state) {
        const kind = KINDS.includes(button.kind) ? button.kind : 'action';
        const model = {
            id: button.id,
            kind,
            label: String(button.label || ''),
            disabled: !button.enabled,
            reason: button.enabled ? '' : String(button.reason || ''),
            detail: detailText(button),
            pressed: null,
            writes: button.class !== 'read',
        };
        if (kind === 'toggle') model.pressed = state === 'on' ? 'true' : state === 'off' ? 'false' : 'mixed';
        return model;
    }

    /** How a reply set is drawn: each option, and the Send button of a multi-select set. */
    function replyModel(reply, selected) {
        if (!reply) return null;
        const picked = new Set(selected || []);
        const chosen = new Set(reply.chosen || []);
        const locked = !!reply.locked || !reply.can_choose;
        return {
            multi: !!reply.multi_select,
            locked,
            options: (reply.options || []).map(o => ({
                id: String(o.id),
                label: String(o.label),
                chosen: chosen.has(o.id),
                pressed: reply.multi_select ? (picked.has(o.id) || chosen.has(o.id)) : null,
                disabled: locked,
            })),
            send: reply.multi_select ? { disabled: locked || picked.size === 0 } : null,
            status: reply.locked && chosen.size ? 'Chosen' : reply.locked ? 'Locked: the conversation has moved on' : '',
        };
    }

    /** The notice a click answer shows in place. */
    function outcomeText(answer) {
        if (!answer) return 'The button did not answer.';
        if (answer.status === 'done') return answer.result ? answer.result : '';
        if (answer.status === 'confirm') return answer.message || 'Confirm to go ahead.';
        return answer.message || answer.error || 'That did not work.';
    }

    // -- Drawing --------------------------------------------------------------------

    function el(tag, cls, text) {
        const node = document.createElement(tag);
        if (cls) node.className = cls;
        if (text !== undefined && text !== null) node.textContent = String(text);
        return node;
    }

    function attachDetail(button, text) {
        if (!text) return;
        const id = `spark-button-detail-${++detailCount}`;
        const tip = el('div', 'spark-button-detail', text);
        tip.id = id;
        tip.setAttribute('role', 'tooltip');
        tip.hidden = true;
        button.setAttribute('aria-describedby', id);
        const show = () => { tip.hidden = false; };
        const hide = () => { tip.hidden = true; };
        button.addEventListener('mouseenter', show);
        button.addEventListener('focus', show);
        button.addEventListener('mouseleave', hide);
        button.addEventListener('blur', hide);
        button.addEventListener('keydown', (e) => { if (e.key === 'Escape') hide(); });
        return tip;
    }

    async function post(url, body) {
        const resp = await fetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body || {}),
        });
        let data = {};
        try { data = await resp.json(); } catch (e) { data = {}; }
        return { ok: resp.ok, status: resp.status, data };
    }

    function setPressed(node, state) {
        if (!node) return;
        const value = state === 'on' ? 'true' : state === 'off' ? 'false' : 'mixed';
        node.setAttribute('aria-pressed', value);
        node.classList.toggle('active', value === 'true');
    }

    function showNotice(row, text, failed) {
        const notice = row.querySelector('.spark-button-notice');
        if (!notice) return;
        notice.textContent = text || '';
        notice.classList.toggle('failed', !!failed);
    }

    function openCard(card) {
        if (!card || !window.SparkPreview) return;
        const parsed = SparkPreview.parse(`${SparkPreview.MARKER} ${JSON.stringify(card)}`);
        if (parsed) SparkPreview.open(parsed, { focus: true });
    }

    async function runClick(model, node, row, confirmation, onDone) {
        if (node.getAttribute('aria-disabled') === 'true' || node.dataset.busy === '1') return;
        node.dataset.busy = '1';
        let timer = null;
        if (model.kind === 'open') {
            const started = Date.now();
            showNotice(row, 'Opening…');
            timer = setInterval(() => {
                showNotice(row, `Opening… ${Math.round((Date.now() - started) / 1000)}s`);
            }, 1000);
        }
        try {
            const body = confirmation ? { confirmation } : {};
            const answer = await post(clickUrl(model.id), body);
            const data = answer.data || {};
            if (data.status === 'confirm' && data.confirmation) {
                askConfirm(model, node, row, data, onDone);
                return;
            }
            if (model.kind === 'toggle' && data.state) setPressed(node, data.state);
            if (data.status === 'done' && model.kind === 'open') openCard(data.card);
            const failed = data.status !== 'done';
            showNotice(row, model.kind === 'action' || failed ? outcomeText(data) : '', failed);
            if (onDone) onDone(model, data);
        } catch (e) {
            showNotice(row, 'The button could not be reached.', true);
            if (onDone) onDone(model, { status: 'failed', message: 'The button could not be reached.' });
        } finally {
            if (timer) clearInterval(timer);
            delete node.dataset.busy;
        }
    }

    function askConfirm(model, node, row, data, onDone) {
        const box = row.querySelector('.spark-button-confirm');
        if (!box) return;
        box.textContent = '';
        box.hidden = false;
        box.appendChild(el('span', 'spark-button-confirm-text', data.message || `This changes ${data.confirmation.count} items.`));
        const yes = el('button', 'btn btn-sm btn-app-primary', `Confirm (${data.confirmation.count})`);
        yes.type = 'button';
        const no = el('button', 'btn btn-sm btn-app-ghost', 'Cancel');
        no.type = 'button';
        yes.addEventListener('click', () => { box.hidden = true; runClick(model, node, row, data.confirmation.token, onDone); });
        no.addEventListener('click', () => { box.hidden = true; box.textContent = ''; node.focus(); });
        box.appendChild(yes);
        box.appendChild(no);
        yes.focus();
    }

    function drawAction(button, state, onDone) {
        const model = buttonModel(button, state);
        const row = el('span', 'spark-button-item');
        const node = el('button', `btn btn-sm spark-button spark-button-${model.kind}`, model.label);
        node.type = 'button';
        node.dataset.buttonId = model.id;
        node.dataset.kind = model.kind;
        if (!nodes.has(model.id)) nodes.set(model.id, new Set());
        nodes.get(model.id).add(node);
        if (model.pressed !== null) node.setAttribute('aria-pressed', model.pressed);
        if (model.disabled) {
            // Focusable, so the reason can be read; clicks do nothing.
            node.setAttribute('aria-disabled', 'true');
            node.classList.add('disabled');
        }
        row.appendChild(node);
        const tip = attachDetail(node, model.detail);
        if (tip) row.appendChild(tip);
        const notice = el('span', 'spark-button-notice');
        notice.setAttribute('role', 'status');
        row.appendChild(notice);
        const confirm = el('span', 'spark-button-confirm');
        confirm.hidden = true;
        row.appendChild(confirm);
        node.addEventListener('click', () => runClick(model, node, row, null, onDone));
        return row;
    }

    function sendReply(message) {
        if (typeof window.sparkSendReply === 'function') window.sparkSendReply(message);
    }

    function drawReply(view, holder) {
        const reply = view.reply;
        const box = el('div', 'spark-reply-set');
        box.setAttribute('role', 'group');
        box.setAttribute('aria-label', 'Reply options');
        const selected = new Set();
        const draw = () => {
            box.textContent = '';
            const model = replyModel(reply, [...selected]);
            model.options.forEach(option => {
                const node = el('button', 'btn btn-sm spark-reply-option', option.label);
                node.type = 'button';
                node.dataset.optionId = option.id;
                if (option.pressed !== null) node.setAttribute('aria-pressed', option.pressed ? 'true' : 'false');
                if (option.chosen) node.classList.add('chosen');
                if (option.disabled) node.disabled = true;
                node.addEventListener('click', () => {
                    if (model.multi) {
                        if (selected.has(option.id)) selected.delete(option.id); else selected.add(option.id);
                        draw();
                        const again = box.querySelector(`[data-option-id="${CSS && CSS.escape ? CSS.escape(option.id) : option.id}"]`);
                        if (again) again.focus();
                    } else {
                        choose(view, [option.id], holder);
                    }
                });
                box.appendChild(node);
            });
            if (model.send) {
                const send = el('button', 'btn btn-sm btn-app-primary spark-reply-send', 'Send');
                send.type = 'button';
                send.disabled = model.send.disabled;
                send.addEventListener('click', () => choose(view, [...selected], holder));
                box.appendChild(send);
            }
            if (model.status) box.appendChild(el('span', 'spark-reply-status', model.status));
        };
        draw();
        return box;
    }

    async function choose(view, options, holder) {
        if (typeof isRequestInProgress === 'function' && isRequestInProgress()) return;
        const answer = await post(chooseUrl(view.id), { options });
        const data = answer.data || {};
        if (data.set) redraw(holder, data.set);
        if (answer.ok && data.message) sendReply(data.message);
    }

    /**
     * Draw a set view in any container (a message slot, a table cell). options: states
     * (the toggles' states to start with), refresh (false: the caller reads the states)
     * and onDone(model, answer) after each click.
     */
    function draw(container, view, options) {
        if (!container || !view) return null;
        const opts = options || {};
        const states = opts.states || {};
        container.textContent = '';
        const holder = el('div', 'spark-button-set');
        holder.dataset.setId = view.id;
        const actions = el('div', 'spark-button-actions');
        (view.buttons || []).forEach(b => actions.appendChild(drawAction(b, states[b.id] || null, opts.onDone)));
        if ((view.buttons || []).length) holder.appendChild(actions);
        if (view.reply) holder.appendChild(drawReply(view, holder));
        container.appendChild(holder);
        drawn.set(view.id, { container, view });
        const toggles = (view.buttons || []).filter(b => b.kind === 'toggle').map(b => b.id);
        if (toggles.length && opts.refresh !== false) refresh(toggles);
        return holder;
    }

    /** Show toggle states the caller read ({button id: on, off or unknown}). */
    function apply(states) {
        Object.entries(states || {}).forEach(([id, state]) => {
            (nodes.get(id) || new Set()).forEach(node => setPressed(node, state));
        });
    }

    function redraw(holder, view) {
        const entry = drawn.get(view.id);
        draw(entry ? entry.container : holder.parentNode, view);
    }

    /** Read the states of these toggles (as the person viewing) and show them. */
    async function refresh(ids) {
        const wanted = (ids || []).filter(i => ID.test(i));
        if (!wanted.length) return {};
        let states = {};
        try {
            const resp = await fetch(stateUrl(wanted));
            states = resp.ok ? ((await resp.json()).states || {}) : {};
        } catch (e) {
            states = {};
        }
        Object.entries(states).forEach(([id, state]) => {
            (nodes.get(id) || new Set()).forEach(node => setPressed(node, state));
        });
        return states;
    }

    async function load(setId) {
        const resp = await fetch(setUrl(setId));
        if (!resp.ok) return null;
        return (await resp.json()).set || null;
    }

    /** Draw the set a tool result carries into slot. */
    async function fill(slot, text) {
        const ref = parse(text);
        if (!ref || !slot) return null;
        const view = await load(ref.set);
        if (!view) { slot.remove && slot.remove(); return null; }
        return draw(slot, view);
    }

    /** A live update: a set was chosen (redraw it) or a toggle changed (read it again). */
    async function live(kind, data) {
        if (kind === 'buttons_changed') {
            if (data && data.button_id) refresh([data.button_id]);
            if (data && data.set_id && drawn.has(data.set_id)) {
                const view = await load(data.set_id);
                const entry = drawn.get(data.set_id);
                if (view && entry) draw(entry.container, view);
            }
            return;
        }
        if (kind === 'turn_started') {
            // The conversation moved on: reply sets on screen lock.
            for (const [id, entry] of drawn) {
                if (!entry.view.reply) continue;
                const view = await load(id);
                if (view) draw(entry.container, view);
            }
        }
    }

    return {
        MARKER, KINDS, parse, setUrl, clickUrl, chooseUrl, stateUrl, detailText, buttonModel,
        replyModel, outcomeText, draw, refresh, apply, fill, live, isTool: (name) => name === 'add_buttons',
    };
})();

if (typeof window !== 'undefined') window.SparkButtons = SparkButtons;
if (typeof module !== 'undefined' && module.exports) module.exports = SparkButtons;
