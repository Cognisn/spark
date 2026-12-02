// An opt-in notification for a tool permission prompt that arrives while this page is hidden.
//
// The choice belongs to this browser (localStorage), never to the server. The browser's own
// permission question is asked only from a click on the control, never on load and never by
// a prompt. A notification carries a fixed title and the tool's name and nothing else (no
// arguments, results or conversation text). One shows at a time; it closes when the prompt is
// answered or ends, and when the page is seen again. Clicking it brings the page forward.
const SparkPromptNotification = (function () {
    const KEY = 'spark-prompt-notification';
    const TITLE = 'Permission needed';
    const TAG = 'spark-permission-prompt';
    let current = null;

    function api() {
        return typeof window.Notification === 'function' ? window.Notification : null;
    }

    function supported() {
        return !!api() && window.isSecureContext !== false;
    }

    function stored() {
        try { return localStorage.getItem(KEY) === '1'; } catch (err) { return false; }
    }

    function store(on) {
        try {
            if (on) localStorage.setItem(KEY, '1');
            else localStorage.removeItem(KEY);
        } catch (err) { /* private mode: the choice lasts until the page closes */ }
    }

    // On: chosen here and still allowed by the browser
    function enabled() {
        return supported() && stored() && api().permission === 'granted';
    }

    function say(text) {
        const el = document.getElementById('prompt-notify-status');
        if (el) {
            el.textContent = text;
            el.hidden = !text;
        }
    }

    function draw() {
        const button = document.getElementById('btn-prompt-notify');
        if (!button) return;
        const on = enabled();
        button.setAttribute('aria-pressed', on ? 'true' : 'false');
        const icon = button.querySelector('i');
        if (icon) icon.className = `bi ${on ? 'bi-bell-fill' : 'bi-bell'}`;
        const label = button.querySelector('.toolbar-label');
        if (label) label.textContent = on ? 'Alerts on' : 'Alerts';
    }

    function refresh() {
        draw();
        if (!supported()) {
            say('Notifications are not available in this browser or on this connection.');
        } else if (api().permission === 'denied') {
            say('Notifications are blocked for this site in your browser settings.');
        } else {
            say('');
        }
    }

    // The only place the browser is asked: a click on the control
    async function toggle() {
        if (!supported()) return refresh();
        if (enabled()) {
            store(false);
            draw();
            say('Notifications are off.');
            return undefined;
        }
        if (api().permission === 'denied') return refresh();
        let result = api().permission;
        if (result !== 'granted') {
            try { result = await api().requestPermission(); } catch (err) { result = 'default'; }
        }
        if (result === 'granted') {
            store(true);
            draw();
            say('Notifications are on. You will be told when a permission prompt is waiting behind another window.');
        } else if (result === 'denied') {
            store(false);
            refresh();
        } else {
            store(false);
            draw();
            say('Notifications were not allowed.');
        }
        return undefined;
    }

    function close() {
        const shown = current;
        current = null;
        if (shown) {
            try { shown.close(); } catch (err) { /* already gone */ }
        }
    }

    // A prompt for `tool` has arrived: notify only when this page cannot be seen
    function prompt(tool) {
        if (!document.hidden || current || !enabled()) return;
        let shown;
        try {
            shown = new (api())(TITLE, { body: String(tool || ''), tag: TAG });
        } catch (err) {
            return;
        }
        current = shown;
        shown.onclick = () => { window.focus(); close(); };
        shown.onclose = () => { if (current === shown) current = null; };
    }

    function wire() {
        const button = document.getElementById('btn-prompt-notify');
        if (button) button.addEventListener('click', toggle);
        refresh();
        document.addEventListener('visibilitychange', () => { if (!document.hidden) close(); });
    }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wire);
    else wire();

    return { supported, enabled, prompt, close, refresh };
})();
window.SparkPromptNotification = SparkPromptNotification;
