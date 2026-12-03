/**
 * Spark: plan requests in the Plan dialog (MP11).
 *
 * window.SparkPlanRequests.mount(connection) returns the sections of the Plan dialog of
 * the managed connection: the alerts (a switch for each of 50, 75, 90 and 100%, and who
 * is told, through /api/connections/{id}/plan/alerts; a locked setting is read only with
 * the reason) and the requests: the options the provider offers (a top-up for this plan
 * month, or a plan change from next month), a button that emails the request, and the
 * connection's requests with a cancel button on a pending one. Every request goes to
 * /api/connections/{id}/plan/requests; csrf.js adds the CSRF token. Text from the
 * server is always placed with textContent, never as HTML.
 */
(function () {
    'use strict';

    const KINDS = { top_up: 'Top-up this month', plan: 'Plan change from next month' };
    const STATES = { pending: 'Waiting', applied: 'Applied', cancelled: 'Cancelled', expired: 'Expired' };

    function money(text) {
        return Number(text).toLocaleString('en-AU', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    }

    function h(tag, attrs, ...children) {
        const el = document.createElement(tag);
        for (const [key, value] of Object.entries(attrs || {})) {
            if (value === null || value === undefined || value === false) continue;
            if (key === 'class') el.className = value;
            else if (key === 'text') el.textContent = value;
            else if (key.startsWith('on')) el.addEventListener(key.slice(2), value);
            else el.setAttribute(key, String(value));
        }
        for (const child of children.flat()) {
            if (child === null || child === undefined || child === false) continue;
            el.appendChild(typeof child === 'string' ? document.createTextNode(child) : child);
        }
        return el;
    }

    async function call(method, id, tail, body, area) {
        const options = { method, headers: { Accept: 'application/json' } };
        if (body !== undefined) {
            options.headers['Content-Type'] = 'application/json';
            options.body = JSON.stringify(body);
        }
        const resp = await fetch('/api/connections/' + encodeURIComponent(id) + '/plan/' + (area || 'requests') + (tail || ''), options);
        let data = {};
        try { data = await resp.json(); } catch (e) { data = {}; }
        if (!resp.ok) {
            const error = new Error(data.error || data.detail || ('Request failed (' + resp.status + ')'));
            error.status = resp.status;
            throw error;
        }
        return data;
    }

    function mountAlerts(connection) {
        const template = document.getElementById('plan-alerts-template');
        const section = template.content.firstElementChild.cloneNode(true);
        const part = (role) => section.querySelector('[data-role="' + role + '"]');
        const recipient = part('recipient');
        const save = part('save');
        let boxes = [];

        function say(kind, text) {
            const box = part('message');
            box.replaceChildren();
            if (text) box.appendChild(h('div', { class: 'alert-app alert-app-' + kind + ' mb-2', text }));
        }

        function show(data) {
            const locked = new Set(data.locked);
            boxes = data.thresholds.map((t) => {
                const id = 'plan-alert-' + t.threshold;
                const input = h('input', { type: 'checkbox', class: 'form-check-input', id, checked: t.enabled ? 'checked' : null, disabled: locked.has(t.threshold) ? 'disabled' : null });
                input.checked = t.enabled;
                input.dataset.threshold = String(t.threshold);
                part('thresholds').appendChild(h('div', { class: 'form-check form-switch' }, input,
                    h('label', { class: 'form-check-label', for: id, text: t.threshold + '%' })));
                return input;
            });
            const people = data.users.map((u) => h('option', { value: u.guid, text: (u.name && u.name !== u.email ? u.name + ' ' : '') + '(' + u.email + ')' }));
            recipient.replaceChildren(h('option', { value: 'all_admins', text: 'Every administrator' }), ...people);
            recipient.value = data.recipient;
            if (recipient.value !== data.recipient) recipient.value = 'all_admins';
            recipient.disabled = locked.has('recipient');
            save.disabled = data.locked.length === data.thresholds.length + 1;
            if (data.locked.length) say('info', 'Some of these are ' + data.reason + ' and cannot be changed here.');
        }

        async function load() {
            part('thresholds').replaceChildren();
            try { show(await call('GET', connection.id, '', undefined, 'alerts')); } catch (err) {
                // Not the managed connection, or not an administrator: no section at all.
                if (err.status === 403 || err.status === 404) { section.hidden = true; return; }
                say('danger', err.message);
                part('form').hidden = true;
            }
        }

        part('form').addEventListener('submit', async (event) => {
            event.preventDefault();
            const thresholds = {};
            boxes.filter((b) => !b.disabled).forEach((b) => { thresholds[b.dataset.threshold] = b.checked; });
            const body = {};
            if (Object.keys(thresholds).length) body.thresholds = thresholds;
            if (!recipient.disabled) body.recipient = recipient.value;
            if (!Object.keys(body).length) return;
            save.disabled = true;
            try {
                await call('PUT', connection.id, '', body, 'alerts');
                await load();
                say('success', 'Alerts saved.');
            } catch (err) {
                say('danger', err.message);
                save.disabled = false;
            }
        });

        load();
        return section;
    }

    function mount(connection) {
        const template = document.getElementById('plan-requests-template');
        const section = template.content.firstElementChild.cloneNode(true);
        const part = (role) => section.querySelector('[data-role="' + role + '"]');
        const select = part('option');
        const send = part('send');

        function say(kind, text) {
            const box = part('message');
            box.replaceChildren();
            if (text) box.appendChild(h('div', { class: 'alert-app alert-app-' + kind + ' mb-2', text }));
        }

        function history(requests) {
            const box = part('history');
            box.replaceChildren();
            if (!requests.length) return;
            const rows = requests.map((r) => h('tr', {},
                h('td', { text: r.reference }),
                h('td', { text: (KINDS[r.kind] || r.kind) + ': ' + r.name }),
                h('td', { text: money(r.amount) + ' ' + r.currency }),
                h('td', { text: STATES[r.state] || r.state }),
                h('td', {}, r.state === 'pending'
                    ? h('button', { type: 'button', class: 'btn btn-sm btn-outline-secondary', text: 'Cancel', onclick: () => cancel(r) })
                    : null)));
            box.appendChild(h('div', { class: 'app-table-responsive' }, h('table', { class: 'app-table' },
                h('thead', {}, h('tr', {}, ['Reference', 'Request', 'Amount', 'State', ''].map((t) => h('th', { scope: 'col', text: t })))),
                h('tbody', {}, rows))));
        }

        async function load() {
            let data;
            try { data = await call('GET', connection.id, ''); } catch (err) {
                say('danger', err.message);
                part('form').hidden = true;
                return;
            }
            const waiting = data.requests.some((r) => r.state === 'pending');
            select.replaceChildren(...data.options.map((o) => h('option', {
                value: o.id,
                text: (KINDS[o.kind] || o.kind) + ': ' + (o.name || o.id) + ' ' + money(o.amount) + ' ' + o.currency,
            })));
            part('form').hidden = !data.options.length;
            send.disabled = waiting || !data.configured || !data.options.length;
            if (!data.configured) say('warning', 'Requests are not set up on this instance, so none can be sent.');
            else if (waiting) say('info', 'A request is waiting for your provider. You can cancel it, or wait for it to be applied.');
            else if (!data.options.length) say('info', 'Your provider offers no options for this plan.');
            else say('', '');
            history(data.requests);
        }

        async function cancel(r) {
            try { await call('DELETE', connection.id, '/' + encodeURIComponent(r.id)); } catch (err) {
                say('danger', err.message);
                return;
            }
            await load();
        }

        send.addEventListener('click', async () => {
            send.disabled = true;
            try {
                const made = await call('POST', connection.id, '', { option_id: select.value });
                await load();
                say('success', 'Request ' + made.reference + ' was sent to your provider.');
            } catch (err) {
                await load();
                say('danger', err.message);
            }
        });

        load();
        const wrapper = h('div', {}, mountAlerts(connection), section);
        return wrapper;
    }

    window.SparkPlanRequests = { mount };
})();
