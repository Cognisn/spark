/**
 * Spark: the monthly budget banner (M6, M11, D391).
 *
 * Two kinds of standing reach the page. Credits are counted per connection: from 80% of
 * the user's allowance on a connection the page warns; at 100% it says new requests on
 * that connection are refused until the credits reset (00:00 UTC on the first of next
 * month). On the managed connection (kind "plan") the standing is the organisation's plan
 * in its currency, with amounts as the server's decimal text, resetting at midnight in
 * Sydney. A plan reads as a plan ("AUD 410.00 of AUD 500.00"), never as credits.
 * Unmetered connections and personal mode never show a banner.
 *
 * Every reset is shown in the viewer's own time zone and locale (Intl with no fixed
 * zone): the date, the time and the zone's short name, computed from resets_at. Nothing
 * says UTC unless the browser is in UTC. A refusal's server message names the reset in
 * UTC or Sydney time, so a standing that carries resets_at is worded here and the message
 * is shown only when there is nothing to word it from.
 *
 * The standing comes from /api/usage/me on load, and from each finished turn. A page
 * about one connection (a chat, on its conversation's model) asks about that connection
 * with SparkBudget.setConnection(id); other pages (debates, panels) show the user's most
 * used metered connection. On a managed instance /api/usage/me answers the plan when it
 * is worse than the credits (Q147), so a used-up plan's banner and top-up hint show when
 * the page opens or its model changes, before anything is sent.
 * An exhausted plan adds how to get going again: someone who may request a top-up
 * (spark.admin.connections) gets a link to the managed connection's plan on the
 * Connections page; anyone else is told to ask an administrator. The page is not told
 * which, so it asks the plan's own endpoint, which answers only to those who hold the
 * permission (200 or not), once per connection. Warnings and credits never carry it.
 * Text only: nothing from the server is ever inserted as HTML.
 */
(function () {
    let preferred = null;
    let shown = 0;
    const mayTopUp = new Map();

    function amount(n) {
        const value = Number(n);
        return value.toLocaleString('en-AU', {
            minimumFractionDigits: Number.isInteger(value) ? 0 : 2,
            maximumFractionDigits: 2,
        });
    }

    // Money is the server's decimal text, rounded half up to two places on digits
    // (BigInt), never through a float: "1234.5" is "1,234.50", "0.145" is "0.15".
    function money(text, unit) {
        const match = /^(-?)(\d+)(?:\.(\d*))?$/.exec(String(text).trim());
        if (!match) return `${unit} ${text}`;
        const fraction = (match[3] || '').padEnd(3, '0');
        let cents = BigInt(match[2] + fraction.slice(0, 2));
        if (fraction.charAt(2) >= '5') cents += 1n;
        const whole = String(cents / 100n).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
        const sign = match[1] && cents > 0n ? '-' : '';
        return `${unit} ${sign}${whole}.${String(cents % 100n).padStart(2, '0')}`;
    }

    // "31 December 2026 at 9:00 pm (AWST)", in the browser's own zone and locale.
    function resetWhen(iso) {
        const when = new Date(iso);
        const date = new Intl.DateTimeFormat(undefined, {
            day: 'numeric', month: 'long', year: 'numeric',
        }).format(when);
        const parts = new Intl.DateTimeFormat(undefined, {
            hour: 'numeric', minute: '2-digit', timeZoneName: 'short',
        }).formatToParts(when);
        const zone = parts.filter(p => p.type === 'timeZoneName').map(p => p.value).join('');
        const time = parts.filter(p => p.type !== 'timeZoneName').map(p => p.value).join('').trim();
        return `${date} at ${time} (${zone})`;
    }

    function connectionOf(modelId) {
        const text = String(modelId || '');
        const slash = text.indexOf('/');
        return slash > 0 ? text.slice(0, slash) : null;
    }

    // Whether the viewer may request a top-up on this connection: the plan endpoint answers
    // 200 only to someone holding spark.admin.connections. A failed probe counts as no.
    function canRequestTopUp(connectionId) {
        if (!mayTopUp.has(connectionId)) {
            mayTopUp.set(connectionId, fetch(
                `/api/connections/${encodeURIComponent(connectionId)}/plan`,
                { headers: { Accept: 'application/json' } },
            ).then(r => r.ok).catch(() => false));
        }
        return mayTopUp.get(connectionId);
    }

    function banner() {
        let el = document.getElementById('budget-banner');
        if (!el) {
            el = document.createElement('div');
            el.id = 'budget-banner';
            el.setAttribute('role', 'status');
            const anchor = document.querySelector('[data-budget-anchor]');
            if (anchor) anchor.prepend(el); else document.body.prepend(el);
        }
        return el;
    }

    function show(status, fromRefresh) {
        if (!status || !status.state) return undefined;
        shown += 1;
        const mine = shown;
        // A turn reports the user's most used connection; a page about another
        // connection asks about its own instead.
        if (!fromRefresh && preferred && status.connection_id && status.connection_id !== preferred) {
            refresh();
            return undefined;
        }
        const el = banner();
        const name = status.connection || status.connection_id || 'this connection';
        const isPlan = status.kind === 'plan';
        const canWord = Boolean(status.resets_at) && status.limit !== undefined
            && status.limit !== null;
        if (status.state !== 'warning' && status.state !== 'exceeded') {
            el.className = 'd-none';
            el.textContent = '';
            return undefined;
        }
        el.className = status.state === 'warning'
            ? 'alert alert-warning mb-2 py-2 small'
            : 'alert alert-danger mb-2 py-2 small';
        if (!canWord) {
            el.textContent = status.message || '';
            return undefined;
        }
        const when = resetWhen(status.resets_at);
        const sum = isPlan
            ? `${money(status.used, status.unit)} of ${money(status.limit, status.unit)}`
            : `${amount(status.used)} of ${amount(status.limit)} credits`;
        const noun = isPlan ? 'plan' : 'credits';
        const it = isPlan ? 'it resets' : 'they reset';
        if (status.state === 'warning') {
            el.textContent = `You have used ${status.percent}% of your monthly ${noun} on ${name} `
                + `(${sum}). ${isPlan ? 'It resets' : 'They reset'} on ${when}.`;
        } else {
            el.textContent = `You have used your monthly ${noun} on ${name} (${sum}). `
                + `New requests on ${name} are refused until ${it} on ${when}.`;
            if (isPlan) return addTopUpHint(el, status, mine);
        }
        return undefined;
    }

    // The top-up hint of an exhausted plan, worded as the server's refusal words it (an
    // administrator arranges a top-up) without its time. It starts as the advice to ask an
    // administrator, and becomes the link once the viewer is known to hold the permission.
    function addTopUpHint(el, status, mine) {
        el.textContent += ' Ask your administrator to arrange a top-up.';
        if (!status.connection_id) return undefined;
        return canRequestTopUp(status.connection_id).then(allowed => {
            if (!allowed || mine !== shown) return;
            const link = document.createElement('a');
            link.href = `/admin/connections#plan=${encodeURIComponent(status.connection_id)}`;
            link.textContent = 'Request a top-up';
            el.textContent = el.textContent.replace(/ Ask your administrator to arrange a top-up\.$/, ' ');
            el.appendChild(link);
        });
    }

    function refresh() {
        const query = preferred ? `?connection=${encodeURIComponent(preferred)}` : '';
        return fetch(`/api/usage/me${query}`, { headers: { Accept: 'application/json' } })
            .then(r => (r.ok ? r.json() : null))
            .then(status => show(status, true))
            .catch(() => {});
    }

    function setConnection(connectionId) {
        preferred = connectionId || null;
        return refresh();
    }

    window.SparkBudget = { show, refresh, setConnection, connectionOf, amount };
    document.addEventListener('DOMContentLoaded', () => {
        const anchor = document.querySelector('[data-budget-connection]');
        preferred = (anchor && anchor.dataset.budgetConnection)
            || connectionOf(window._currentModelId) || null;
        refresh();
    });
})();
