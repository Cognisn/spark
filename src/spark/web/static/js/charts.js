/**
 * Spark: charts and diagrams in the conversation (PC20).
 *
 * create_chart and create_diagram answer with a card line (the document preview's
 * "[spark-preview]" line, kind "chart" or "diagram"). SparkCharts.appendCard draws the
 * card in the message: its title, the chart or diagram at a fixed height (tooltips and
 * legend toggles), its caption, and a toolbar: Open in preview, Save as PNG, Save as SVG
 * and, for a chart, Download data (CSV), with Match theme for saved images (white is
 * the default). The preview pane uses the same toolbar (SparkCharts.toolbar).
 *
 * What is drawn always comes from the chart API: GET /charts/api/<file id> answers the
 * ECharts option SPARK built (data only) or the diagram's Mermaid source, through the
 * conversation's access decision. Nothing the model wrote in the page is ever drawn.
 * ECharts loads from SPARK (static/vendor) the first time a chart is drawn.
 *
 * When a diagram card is drawn, the page reports the outcome once per file per page load
 * (POST /charts/api/<file id>/drawn: drawn, or failed with Mermaid's message cut to
 * 300 characters, never the source), so the conversation's next turn tells the model
 * about a diagram Mermaid could not draw.
 *
 * A network chart (a graph series with the force layout; CL1 to CL3) also has Lock nodes
 * (Unlock nodes when locked) and Reset layout in its toolbar, in the message and the pane.
 * Locked, the force simulation stops and every node stays where it is (the series is
 * redrawn with fixed positions, held at the same pixels); nodes can be dragged and stay
 * where they are dropped. Unlocked, the force layout resumes from where the nodes are.
 * The lock and the positions are saved per user and per chart (PUT
 * /charts/api/<file id>/layout, a short while after a drag ends or the toggle changes,
 * never per frame), normalised to the arrangement's bounding square so the card and the
 * larger pane draw the same arrangement; the chart API's view carries the saved layout,
 * so the chart is drawn from it. Reset layout removes it (DELETE) and draws the chart as
 * made. A saved image draws the arrangement the user sees. In the pane the chart lives
 * in the sandboxed frame: the page sends it lock, unlock and apply commands, and the
 * frame reports its arrangement back (postMessage); the frame never fetches.
 *
 * The logic part (no DOM, no ECharts) exports itself under Node for tests.
 */
(function (root) {
    'use strict';

    const HEIGHT = 320;
    const EXPORT_SIZE = { width: 1200, height: 720 };
    const PIXEL_RATIO = 2;
    const ECHARTS = '/static/vendor/echarts/echarts.min.js';
    const KINDS = ['chart', 'diagram'];

    // -- Logic ----------------------------------------------------------------------

    /** A file name from a title: no path or reserved characters, never empty. */
    function fileName(title, extension) {
        const base = String(title || '')
            .replace(/[\u0000-\u001f\u007f\\/:*?"<>|＜＞]+/g, ' ')
            .replace(/\s+/g, ' ')
            .trim()
            .replace(/^[.\s]+|[.\s]+$/g, '')
            .slice(0, 100)
            .trim();
        return `${base || 'chart'}.${extension}`;
    }

    function viewUrl(fileId, theme, forExport) {
        const params = new URLSearchParams({ theme: theme === 'dark' ? 'dark' : 'light' });
        if (forExport) params.set('export', '1');
        return `/charts/api/${encodeURIComponent(fileId)}?${params}`;
    }

    function dataUrl(fileId) {
        return `/charts/api/${encodeURIComponent(fileId)}/data.csv`;
    }

    /** The toolbar's actions for a kind; the pane has no Open in preview. */
    function actions(kind, inPane) {
        const all = ['open', 'png', 'svg', 'csv'];
        return all.filter(a => !(inPane && a === 'open') && !(kind !== 'chart' && a === 'csv'));
    }

    /** The theme a saved image takes: the page's with Match theme, else white (light). */
    function exportTheme(matchTheme, pageTheme) {
        return matchTheme && pageTheme === 'dark' ? 'dark' : 'light';
    }

    function isArtefact(card) {
        return !!card && KINDS.includes(card.kind);
    }

    const ERROR_LIMIT = 300;

    /** The report of drawing a diagram card: where it goes and what it says. */
    function drawReport(card, drawn, error) {
        const message = drawn ? '' : String((error && error.message) || error || '').slice(0, ERROR_LIMIT);
        return {
            url: `/charts/api/${encodeURIComponent(card.file_id)}/drawn`,
            body: { conversation_id: card.conversation_id, status: drawn ? 'drawn' : 'failed', error: message },
        };
    }

    // -- Network chart layouts (CL1 to CL3) -------------------------------------------

    const LAYOUT_SAVE_DELAY = 400;  // ms after the last change before the layout is saved
    const LAYOUT_SCALE = 1000;  // the drawing space a saved layout is placed in
    const LAYOUT_MAX_NODES = 200;
    const GOLDEN_ANGLE = Math.PI * (3 - Math.sqrt(5));

    /** The index of a chart's graph series with the force layout, or -1. */
    function graphIndex(option) {
        const series = option && Array.isArray(option.series) ? option.series : [];
        return series.findIndex(s => !!s && s.type === 'graph' && s.layout === 'force');
    }

    /** Whether a chart's view offers Lock nodes and Reset layout. */
    function isArrangeable(payload) {
        return !!payload && payload.kind === 'chart' && payload.arrangeable === true
            && graphIndex(payload.option) >= 0;
    }

    function layoutUrl(fileId) {
        return `/charts/api/${encodeURIComponent(fileId)}/layout`;
    }

    function finitePoint(point) {
        return Array.isArray(point) && point.length === 2
            && Number.isFinite(point[0]) && Number.isFinite(point[1]);
    }

    /**
     * Positions normalised to the arrangement's bounding square: each coordinate from 0
     * to 1, the arrangement centred in the square, rounded to six places.
     */
    function normalise(points) {
        const names = Object.keys(points || {}).filter(n => finitePoint(points[n]));
        if (!names.length) return {};
        const xs = names.map(n => points[n][0]);
        const ys = names.map(n => points[n][1]);
        const minX = Math.min(...xs);
        const minY = Math.min(...ys);
        const width = Math.max(...xs) - minX;
        const height = Math.max(...ys) - minY;
        const span = Math.max(width, height) || 1;
        const padX = (span - width) / 2;
        const padY = (span - height) / 2;
        const unit = v => Math.min(1, Math.max(0, Math.round(v * 1e6) / 1e6));
        const out = {};
        names.forEach(n => {
            out[n] = [unit((points[n][0] - minX + padX) / span), unit((points[n][1] - minY + padY) / span)];
        });
        return out;
    }

    /** A layout from the frame or the server, checked: {locked, positions} or null. */
    function cleanLayout(layout) {
        if (!layout || typeof layout !== 'object' || typeof layout.locked !== 'boolean') return null;
        const raw = layout.positions && typeof layout.positions === 'object' ? layout.positions : {};
        const positions = {};
        let count = 0;
        for (const name of Object.keys(raw)) {
            const point = raw[name];
            if (!name || !finitePoint(point)) continue;
            if (point.some(v => v < 0 || v > 1)) continue;
            if (++count > LAYOUT_MAX_NODES) break;
            positions[name] = [point[0], point[1]];
        }
        return { locked: layout.locked, positions };
    }

    function nodeNames(option) {
        const index = graphIndex(option);
        if (index < 0) return [];
        const data = option.series[index].data || [];
        return data.map(node => (node && typeof node === 'object' ? String(node.name) : String(node)));
    }

    /**
     * Where every node of a chart is drawn when locked, in a space ``scale`` wide. A node
     * the layout knows keeps its own position. A node it does not know (one added since
     * the layout was saved) is placed near the centre of its known neighbours, on a small
     * spiral so new nodes do not sit on each other; with no known neighbour, on a ring
     * around the arrangement's centre. A saved node the chart no longer has is dropped.
     */
    function placeNodes(option, positions, scale) {
        const index = graphIndex(option);
        const placed = {};
        if (index < 0) return placed;
        const known = positions || {};
        const names = nodeNames(option);
        names.forEach(name => {
            if (finitePoint(known[name])) placed[name] = [known[name][0] * scale, known[name][1] * scale];
        });
        const series = option.series[index];
        const links = series.links || series.edges || [];
        const placedKnown = Object.values(placed);
        const centre = placedKnown.length
            ? [placedKnown.reduce((t, p) => t + p[0], 0) / placedKnown.length,
                placedKnown.reduce((t, p) => t + p[1], 0) / placedKnown.length]
            : [scale / 2, scale / 2];
        let fresh = 0;
        names.forEach(name => {
            if (placed[name]) return;
            const near = links
                .filter(l => l && (String(l.source) === name || String(l.target) === name))
                .map(l => placed[String(l.source) === name ? String(l.target) : String(l.source)])
                .filter(Boolean);
            const angle = fresh * GOLDEN_ANGLE;
            fresh += 1;
            if (near.length) {
                const x = near.reduce((t, p) => t + p[0], 0) / near.length;
                const y = near.reduce((t, p) => t + p[1], 0) / near.length;
                const r = scale * 0.06;
                placed[name] = [x + r * Math.cos(angle), y + r * Math.sin(angle)];
            } else {
                const r = scale * (placedKnown.length ? 0.55 : 0.4);
                placed[name] = [centre[0] + r * Math.cos(angle), centre[1] + r * Math.sin(angle)];
            }
        });
        return placed;
    }

    function cloneOption(option) {
        return JSON.parse(JSON.stringify(option));
    }

    /** The chart's option with its network drawn at fixed positions (no simulation). */
    function lockedOption(option, placed) {
        const out = cloneOption(option);
        const index = graphIndex(out);
        if (index < 0) return out;
        const series = out.series[index];
        series.layout = 'none';
        series.data = (series.data || []).map(node => {
            const item = node && typeof node === 'object' ? node : { name: node };
            const point = placed[String(item.name)];
            return point ? { ...item, x: point[0], y: point[1] } : item;
        });
        return out;
    }

    /** The chart's option with the force layout starting from ``placed`` (when given). */
    function forceOption(option, placed) {
        const out = cloneOption(option);
        const index = graphIndex(out);
        if (index < 0 || !placed) return out;
        const series = out.series[index];
        series.data = (series.data || []).map(node => {
            const item = node && typeof node === 'object' ? node : { name: node };
            const point = placed[String(item.name)];
            return point ? { ...item, x: point[0], y: point[1] } : item;
        });
        return out;
    }

    /** A saved image's option: the arrangement the user sees, held still. */
    function exportOption(option, arrangement) {
        if (!arrangement || graphIndex(option) < 0) return option;
        return lockedOption(option, placeNodes(option, arrangement.positions, LAYOUT_SCALE));
    }

    /** The toggle's label for a lock state. */
    function lockLabel(locked) {
        return locked ? 'Unlock nodes' : 'Lock nodes';
    }

    const logic = { HEIGHT, EXPORT_SIZE, PIXEL_RATIO, ERROR_LIMIT, LAYOUT_SAVE_DELAY, LAYOUT_SCALE,
        fileName, viewUrl, dataUrl, actions, exportTheme, isArtefact, drawReport, graphIndex,
        isArrangeable, layoutUrl, normalise, cleanLayout, placeNodes, lockedOption, forceOption,
        exportOption, lockLabel };
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = logic;
        return;
    }

    // -- The page ---------------------------------------------------------------------

    const LABELS = {
        open: ['Open in preview', 'bi-layout-sidebar-reverse'],
        png: ['Save as PNG', 'bi-file-earmark-image'],
        svg: ['Save as SVG', 'bi-filetype-svg'],
        csv: ['Download data', 'bi-filetype-csv'],
    };
    const drawn = new Set();  // {card, canvas, chart, status, bar, controller}
    const reported = new Set();  // file ids whose drawing this page load has reported
    const layouts = new Map();  // file id -> the layout this page last knew (or null)
    const pending = new Map();  // file id -> {timer, layout} waiting to be saved
    const asked = new Map();  // report id -> resolve, for a pane frame's arrangement
    let asking = 0;
    let echartsLoading = null;

    function pageTheme() {
        return document.documentElement.getAttribute('data-bs-theme') === 'dark' ? 'dark' : 'light';
    }

    function loadECharts() {
        if (root.echarts) return Promise.resolve(root.echarts);
        if (!echartsLoading) {
            echartsLoading = new Promise((resolve, reject) => {
                const script = document.createElement('script');
                script.src = ECHARTS;
                script.onload = () => resolve(root.echarts);
                script.onerror = () => {
                    echartsLoading = null;
                    reject(new Error('the chart library could not be loaded'));
                };
                document.head.appendChild(script);
            });
        }
        return echartsLoading;
    }

    async function fetchPayload(card, theme, forExport) {
        const resp = await fetch(viewUrl(card.file_id, theme, forExport), { credentials: 'same-origin' });
        if (!resp.ok) {
            const error = new Error(resp.status === 404
                ? 'This chart is no longer available to you.'
                : 'The chart could not be loaded.');
            error.status = resp.status;
            throw error;
        }
        return resp.json();
    }

    function element(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    function download(href, name) {
        const link = document.createElement('a');
        link.href = href;
        link.download = name;
        link.rel = 'noopener';
        document.body.appendChild(link);
        link.click();
        link.remove();
    }

    function downloadBlob(blob, name) {
        const url = URL.createObjectURL(blob);
        download(url, name);
        setTimeout(() => URL.revokeObjectURL(url), 10000);
    }

    /** A chart drawn off screen at a fixed size, for a saved image. */
    async function offscreenChart(payload, renderer) {
        const echarts = await loadECharts();
        const holder = element('div', 'chart-export-holder');
        holder.style.width = `${EXPORT_SIZE.width}px`;
        holder.style.height = `${EXPORT_SIZE.height}px`;
        document.body.appendChild(holder);
        const chart = echarts.init(holder, null, { renderer, ...EXPORT_SIZE });
        chart.setOption(payload.option);
        return { chart, done: () => { chart.dispose(); holder.remove(); } };
    }

    async function diagramSvg(payload) {
        const holder = element('div', 'chart-export-holder');
        document.body.appendChild(holder);
        try {
            const svg = await root.SparkDiagrams.render(holder, payload.source, payload.theme);
            return root.SparkDiagrams.exportSvg(svg, payload);
        } finally {
            holder.remove();
        }
    }

    function svgToPng(svgText) {
        return new Promise((resolve, reject) => {
            const url = URL.createObjectURL(new Blob([svgText], { type: 'image/svg+xml' }));
            const image = new Image();
            image.onload = () => {
                const canvas = document.createElement('canvas');
                canvas.width = Math.ceil(image.width * PIXEL_RATIO);
                canvas.height = Math.ceil(image.height * PIXEL_RATIO);
                const context = canvas.getContext('2d');
                context.scale(PIXEL_RATIO, PIXEL_RATIO);
                context.drawImage(image, 0, 0);
                URL.revokeObjectURL(url);
                canvas.toBlob(blob => (blob ? resolve(blob) : reject(new Error('no image'))), 'image/png');
            };
            image.onerror = () => {
                URL.revokeObjectURL(url);
                reject(new Error('the diagram could not be drawn as an image'));
            };
            image.src = url;
        });
    }

    /**
     * Save a card's chart or diagram as an image (png or svg), titled, on white by default.
     * A network chart is drawn as ``arrangement`` (what the user sees) when given.
     */
    async function saveImage(card, format, matchTheme, arrangement) {
        const theme = exportTheme(matchTheme, pageTheme());
        const payload = await fetchPayload(card, theme, true);
        if (payload.kind === 'chart' && arrangement) payload.option = exportOption(payload.option, arrangement);
        const name = fileName(payload.title || card.title, format);
        if (payload.kind === 'diagram') {
            const svg = await diagramSvg(payload);
            if (format === 'svg') downloadBlob(new Blob([svg], { type: 'image/svg+xml' }), name);
            else downloadBlob(await svgToPng(svg), name);
            return name;
        }
        const off = await offscreenChart(payload, format === 'svg' ? 'svg' : 'canvas');
        try {
            if (format === 'svg') {
                downloadBlob(new Blob([off.chart.renderToSVGString()], { type: 'image/svg+xml' }), name);
            } else {
                download(off.chart.getDataURL({
                    type: 'png', pixelRatio: PIXEL_RATIO, backgroundColor: payload.background,
                }), name);
            }
        } finally {
            off.done();
        }
        return name;
    }

    function setStatus(status, text, isError) {
        status.textContent = text || '';
        status.hidden = !text;
        status.classList.toggle('chart-card-error', !!isError);
    }

    /**
     * The toolbar for a card: in the message (with Open in preview) or in the pane.
     * Buttons are native, so the keyboard reaches each; the arrow keys move between them.
     */
    function toolbar(card, options) {
        const opts = options || {};
        const bar = element('div', 'chart-toolbar');
        bar.dataset.fileId = String(card.file_id);
        if (opts.inPane) bar.dataset.inPane = 'true';
        bar.setAttribute('role', 'toolbar');
        bar.setAttribute('aria-label', `${card.kind === 'chart' ? 'Chart' : 'Diagram'} actions for ${card.title}`);
        const status = opts.status || element('span', 'chart-toolbar-status');
        const match = element('input');
        match.type = 'checkbox';
        match.className = 'form-check-input chart-match-input';
        actions(card.kind, !!opts.inPane).forEach(action => {
            const [label, icon] = LABELS[action];
            let control;
            if (action === 'csv') {
                control = element('a', 'btn btn-app-ghost btn-sm chart-action');
                control.href = dataUrl(card.file_id);
                control.setAttribute('download', fileName(card.title, 'csv'));
            } else {
                control = element('button', 'btn btn-app-ghost btn-sm chart-action');
                control.type = 'button';
            }
            control.dataset.action = action;
            control.setAttribute('aria-label', `${label}: ${card.title}`);
            const glyph = element('i', `bi ${icon}`);
            glyph.setAttribute('aria-hidden', 'true');
            control.appendChild(glyph);
            control.appendChild(element('span', null, label));
            if (action === 'open') {
                control.addEventListener('click', () => {
                    if (root.SparkPreview) root.SparkPreview.open(card, { focus: true, from: control });
                });
            } else if (action !== 'csv') {
                control.addEventListener('click', async () => {
                    control.disabled = true;
                    try {
                        const arrangement = await arrangementFor(bar);
                        const name = await saveImage(card, action, match.checked, arrangement);
                        setStatus(status, `Saved ${name}`);
                    } catch (err) {
                        setStatus(status, err && err.message ? err.message : 'It could not be saved.', true);
                    } finally {
                        control.disabled = false;
                    }
                });
            }
            bar.appendChild(control);
        });
        const label = element('label', 'chart-match');
        label.appendChild(match);
        label.appendChild(element('span', null, 'Match theme'));
        label.title = 'Save images in the current theme instead of on white';
        bar.appendChild(label);
        if (!opts.status) bar.appendChild(status);
        bar.addEventListener('keydown', event => {
            if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft') return;
            const items = [...bar.querySelectorAll('.chart-action, .chart-layout-action, .chart-match-input')];
            const index = items.indexOf(document.activeElement);
            if (index < 0) return;
            event.preventDefault();
            const step = event.key === 'ArrowRight' ? 1 : -1;
            items[(index + step + items.length) % items.length].focus();
        });
        return bar;
    }

    /** Tell SPARK once per file per page load how drawing a diagram went (never the source). */
    function reportDrawn(card, ok, error) {
        if (reported.has(card.file_id)) return;
        reported.add(card.file_id);
        const report = drawReport(card, ok, error);
        fetch(report.url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            credentials: 'same-origin',
            body: JSON.stringify(report.body),
        }).catch(() => {});
    }

    async function draw(entry) {
        const theme = pageTheme();
        const { card, canvas, status } = entry;
        try {
            const payload = await fetchPayload(card, theme, false);
            if (entry.caption) {
                entry.caption.textContent = payload.caption || '';
                entry.caption.hidden = !payload.caption;
            }
            if (payload.kind === 'diagram') {
                let svg;
                try {
                    svg = await root.SparkDiagrams.render(canvas, payload.source, theme);
                } catch (err) {
                    reportDrawn(card, false, err);
                    throw err;
                }
                reportDrawn(card, true);
                if (svg) {
                    // Fit the whole diagram in the card's fixed height (Mermaid sizes it
                    // to its natural width); the pane shows it full size.
                    svg.style.maxWidth = '100%';
                    svg.style.width = '100%';
                    svg.style.height = '100%';
                }
            } else {
                const echarts = await loadECharts();
                if (!entry.chart) {
                    entry.chart = echarts.init(canvas, null, { renderer: 'canvas' });
                    if (root.ResizeObserver) {
                        // A card taken off the page (another conversation) is not resized
                        // to nothing: a network held still cannot be drawn at no size.
                        entry.observer = new ResizeObserver(() => {
                            if (entry.chart && document.contains(canvas) && canvas.clientWidth > 0) entry.chart.resize();
                        });
                        entry.observer.observe(canvas);
                    }
                }
                if (isArrangeable(payload)) {
                    const id = card.file_id;
                    if (!layouts.has(id)) layouts.set(id, cleanLayout(payload.layout));
                    entry.controller = arrange(entry.chart, payload.option, {
                        changed: layout => changed(id, layout, entry),
                    });
                    entry.controller.draw(layouts.get(id));
                    layoutControls(entry.bar, card, cardView(entry));
                } else {
                    entry.chart.setOption(payload.option, true);
                }
            }
            canvas.dataset.drawn = payload.kind;
            setStatus(status, '');
        } catch (err) {
            canvas.dataset.drawn = 'error';
            setStatus(status, err && err.message ? err.message : 'It could not be drawn.', true);
        }
    }

    /**
     * Draw a chart or diagram card at the end of the conversation. Returns the card's
     * element, or null when the card is not an artefact of this conversation.
     */
    function appendCard(card) {
        const container = document.getElementById('chat-messages');
        const pane = document.getElementById('preview-pane');
        const conversation = pane ? Number(pane.dataset.conversationId) : NaN;
        if (!isArtefact(card) || !container || card.conversation_id !== conversation) return null;
        const wrapper = element('div', 'chat-message-wrapper assistant chart-card-wrapper');
        const figure = element('figure', 'chart-card');
        figure.dataset.fileId = String(card.file_id);
        figure.dataset.kind = card.kind;
        const header = element('div', 'chart-card-header');
        const icon = element('i', `bi ${card.kind === 'chart' ? 'bi-bar-chart-line' : 'bi-diagram-3'} chart-card-icon`);
        icon.setAttribute('aria-hidden', 'true');
        header.appendChild(icon);
        header.appendChild(element('span', 'chart-card-title', card.title));
        const status = element('span', 'chart-toolbar-status');
        status.setAttribute('role', 'status');
        status.hidden = true;
        figure.appendChild(header);
        const bar = toolbar(card, { status });
        figure.appendChild(bar);
        const canvas = element('div', 'chart-card-canvas');
        canvas.style.height = `${HEIGHT}px`;
        canvas.setAttribute('role', 'img');
        canvas.setAttribute('aria-label', `${card.kind === 'chart' ? 'Chart' : 'Diagram'}: ${card.title}`);
        figure.appendChild(canvas);
        const caption = element('figcaption', 'chart-card-caption');
        caption.hidden = true;
        figure.appendChild(caption);
        figure.appendChild(status);
        wrapper.appendChild(figure);
        container.appendChild(wrapper);
        const entry = { card, canvas, caption, status, bar, chart: null, controller: null };
        drawn.add(entry);
        draw(entry);
        return figure;
    }

    /** Draw a card's chart or diagram into the pane's frame message (used by preview.js). */
    async function framePayload(card) {
        const payload = await fetchPayload(card, pageTheme(), false);
        if (isArrangeable(payload)) {
            const id = card.file_id;
            if (!layouts.has(id)) layouts.set(id, cleanLayout(payload.layout));
            payload.layout = layouts.get(id);
            paneBars(id).forEach(bar => layoutControls(bar, card, paneView(bar)));
        }
        return new TextEncoder().encode(JSON.stringify(payload)).buffer;
    }

    // -- Network chart layouts in the page (CL1 to CL3) ---------------------------------

    /**
     * Lock, unlock and restore one drawn network chart (in the page or the pane's frame).
     * ``hooks.changed(layout)`` is told after a node is dropped while locked.
     */
    function arrange(chart, baseOption, hooks) {
        const index = graphIndex(baseOption);
        const state = { locked: false };
        const series = () => chart.getModel().getSeriesByIndex(index);

        function current(space) {
            const out = {};
            const data = series().getData();
            data.each(i => {
                const point = data.getItemLayout(i);
                if (!point || !Number.isFinite(point[0]) || !Number.isFinite(point[1])) return;
                const at = space === 'pixel'
                    ? chart.convertToPixel({ seriesIndex: index }, [point[0], point[1]])
                    : point;
                if (at) out[data.getName(i)] = [at[0], at[1]];
            });
            return out;
        }

        // After a redraw from pixel positions, zoom and centre the view so that each node
        // is drawn exactly where it was (the view otherwise fits the arrangement's box).
        function holdStill() {
            const view = series().coordinateSystem;
            if (!view || !view.dataToPoint || !view.getBoundingRect) return;
            const a = view.dataToPoint([0, 0]);
            const b = view.dataToPoint([1, 0]);
            const fit = Math.hypot(b[0] - a[0], b[1] - a[1]);
            if (!(fit > 0)) return;
            const box = view.getBoundingRect();
            const centre = view.dataToPoint([box.x + box.width / 2, box.y + box.height / 2]);
            chart.setOption({
                series: baseOption.series.map((s, i) => (i === index ? { zoom: 1 / fit, center: centre } : {})),
            });
        }

        function snapshot() {
            return { locked: state.locked, positions: state.locked ? normalise(current('data')) : {} };
        }

        chart.off('mouseup');
        chart.on('mouseup', params => {
            if (state.locked && params && params.dataType === 'node' && hooks && hooks.changed) {
                hooks.changed(snapshot());
            }
        });

        return {
            get locked() { return state.locked; },
            /** Draw from a saved layout: locked at its positions, or the force layout. */
            draw(layout) {
                state.locked = !!(layout && layout.locked);
                chart.setOption(state.locked
                    ? lockedOption(baseOption, placeNodes(baseOption, layout.positions, LAYOUT_SCALE))
                    : cloneOption(baseOption), true);
            },
            lock() {
                const here = current('pixel');
                chart.setOption(lockedOption(baseOption, here), true);
                holdStill();
                state.locked = true;
                return snapshot();
            },
            unlock() {
                const here = current('pixel');
                chart.setOption(forceOption(baseOption, here), true);
                holdStill();
                state.locked = false;
                return snapshot();
            },
            /** Apply a layout another view saved (or null after a reset). */
            follow(layout) {
                if (!layout) this.draw(null);
                else if (layout.locked) this.draw(layout);
                else if (state.locked) this.unlock();
            },
            /** What is drawn now, for a saved image. */
            arrangement() {
                return { locked: true, positions: normalise(current('data')) };
            },
            snapshot,
        };
    }

    /** The pane's toolbars for a chart (the chart itself is in each one's frame). */
    function paneBars(fileId) {
        return [...document.querySelectorAll('.chart-toolbar[data-in-pane][data-file-id]')]
            .filter(bar => Number(bar.dataset.fileId) === Number(fileId));
    }

    function paneFrame(bar) {
        const panel = bar.closest('.preview-panel');
        return panel ? panel.querySelector('iframe.preview-frame') : null;
    }

    function tellFrame(bar, message) {
        const frame = paneFrame(bar);
        if (frame && frame.contentWindow) frame.contentWindow.postMessage(message, '*');
    }

    function setLockState(bar, locked) {
        const button = bar.querySelector('.chart-layout-action[data-action="lock"]');
        if (!button) return;
        bar.dataset.locked = locked ? 'true' : 'false';
        const label = lockLabel(locked);
        button.querySelector('span').textContent = label;
        button.querySelector('i').className = `bi ${locked ? 'bi-unlock' : 'bi-lock'}`;
        button.setAttribute('aria-label', `${label}: ${button.dataset.title}`);
        button.title = locked
            ? 'Let the nodes move again'
            : 'Stop the nodes moving; drag a node to place it';
    }

    /** Add Lock nodes and Reset layout to a network chart's toolbar (once). */
    function layoutControls(bar, card, view) {
        if (!bar) return;
        bar.layoutView = view;
        const id = card.file_id;
        const layout = layouts.get(id);
        if (!bar.querySelector('.chart-layout-action')) {
            const before = bar.querySelector('.chart-match');
            [['lock', 'Lock nodes', 'bi-lock'], ['reset', 'Reset layout', 'bi-arrow-counterclockwise']]
                .forEach(([action, label, icon]) => {
                    const control = element('button', 'btn btn-app-ghost btn-sm chart-layout-action');
                    control.type = 'button';
                    control.dataset.action = action;
                    control.dataset.title = card.title;
                    control.setAttribute('aria-label', `${label}: ${card.title}`);
                    const glyph = element('i', `bi ${icon}`);
                    glyph.setAttribute('aria-hidden', 'true');
                    control.appendChild(glyph);
                    control.appendChild(element('span', null, label));
                    control.addEventListener('click', () => {
                        if (!bar.layoutView) return;
                        if (action === 'lock') bar.layoutView.toggle();
                        else bar.layoutView.reset();
                    });
                    bar.insertBefore(control, before);
                });
            bar.querySelector('.chart-layout-action[data-action="reset"]').title =
                'Forget the saved layout and draw the chart as made';
        }
        setLockState(bar, !!(layout && layout.locked));
    }

    function cardView(entry) {
        const id = entry.card.file_id;
        return {
            toggle() {
                if (!entry.controller) return;
                const layout = entry.controller.locked ? entry.controller.unlock() : entry.controller.lock();
                changed(id, layout, entry);
            },
            reset() { resetLayout(id); },
        };
    }

    function paneView(bar) {
        const id = Number(bar.dataset.fileId);
        return {
            toggle() {
                tellFrame(bar, { type: 'spark-chart-layout', action: bar.dataset.locked === 'true' ? 'unlock' : 'lock' });
            },
            reset() { resetLayout(id); },
        };
    }

    /** One view changed a chart's layout: keep it, save it soon, and show it everywhere. */
    function changed(fileId, layout, source) {
        layouts.set(fileId, layout);
        saveSoon(fileId, layout);
        follow(fileId, layout, source);
    }

    /** Forget the cards that are no longer on the page (another conversation, a redraw). */
    function prune() {
        drawn.forEach(entry => {
            if (document.contains(entry.canvas)) return;
            if (entry.chart) entry.chart.dispose();
            if (entry.observer) entry.observer.disconnect();
            drawn.delete(entry);
        });
    }

    function follow(fileId, layout, source) {
        prune();
        drawn.forEach(entry => {
            if (entry.card.file_id !== fileId || !entry.controller) return;
            if (entry !== source) entry.controller.follow(layout);
            setLockState(entry.bar, entry.controller.locked);
        });
        paneBars(fileId).forEach(bar => {
            if (bar !== source) tellFrame(bar, { type: 'spark-chart-layout', action: 'apply', layout });
            setLockState(bar, !!(layout && layout.locked));
        });
    }

    function saveSoon(fileId, layout) {
        const waiting = pending.get(fileId);
        if (waiting) clearTimeout(waiting.timer);
        const timer = setTimeout(() => flush(fileId, false), LAYOUT_SAVE_DELAY);
        pending.set(fileId, { timer, layout });
    }

    function statusesOf(fileId) {
        const found = [];
        drawn.forEach(entry => { if (entry.card.file_id === fileId) found.push(entry.status); });
        return found;
    }

    /** Save a chart's waiting layout now (``keepalive`` as the page goes away). */
    function flush(fileId, keepalive) {
        const job = pending.get(fileId);
        if (!job) return Promise.resolve();
        clearTimeout(job.timer);
        pending.delete(fileId);
        return fetch(layoutUrl(fileId), {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            credentials: 'same-origin',
            keepalive: !!keepalive,
            body: JSON.stringify(job.layout),
        }).then(resp => {
            if (!resp.ok) statusesOf(fileId).forEach(s => setStatus(s, 'The layout could not be saved.', true));
        }).catch(() => {
            statusesOf(fileId).forEach(s => setStatus(s, 'The layout could not be saved.', true));
        });
    }

    /** Reset layout: forget the saved layout and draw the chart as made, everywhere. */
    async function resetLayout(fileId) {
        const waiting = pending.get(fileId);
        if (waiting) clearTimeout(waiting.timer);
        pending.delete(fileId);
        layouts.set(fileId, null);
        follow(fileId, null, null);
        try {
            const resp = await fetch(layoutUrl(fileId), { method: 'DELETE', credentials: 'same-origin' });
            if (!resp.ok) throw new Error('not reset');
        } catch (err) {
            statusesOf(fileId).forEach(s => setStatus(s, 'The layout could not be reset.', true));
        }
    }

    /** What a toolbar's chart shows now, for a saved image (null: draw it as made). */
    function arrangementFor(bar) {
        const id = Number(bar.dataset.fileId);
        if (bar.dataset.inPane) {
            if (!bar.querySelector('.chart-layout-action')) return Promise.resolve(null);
            return paneArrangement(bar);
        }
        const entry = [...drawn].find(e => e.bar === bar);
        if (entry && entry.controller) return Promise.resolve(entry.controller.arrangement());
        const layout = layouts.get(id);
        return Promise.resolve(layout && layout.locked ? layout : null);
    }

    /** Ask a pane's frame what its network chart shows now. */
    function paneArrangement(bar) {
        return new Promise(resolve => {
            asking += 1;
            const id = asking;
            const timer = setTimeout(() => {
                asked.delete(id);
                const layout = layouts.get(Number(bar.dataset.fileId));
                resolve(layout && layout.locked ? layout : null);
            }, 2000);
            asked.set(id, layout => {
                clearTimeout(timer);
                resolve(layout);
            });
            tellFrame(bar, { type: 'spark-chart-layout', action: 'report', id });
        });
    }

    // A pane's frame reports its network chart's layout (after a toggle or a drop) or
    // answers a report request. Only SPARK's own pane frames are listened to.
    window.addEventListener('message', event => {
        const data = event.data;
        if (!data || data.type !== 'spark-chart-arranged') return;
        const frame = [...document.querySelectorAll('.preview-panel iframe.preview-frame')]
            .find(f => f.contentWindow === event.source);
        if (!frame) return;
        const bar = frame.closest('.preview-panel').querySelector('.chart-toolbar[data-in-pane][data-file-id]');
        const layout = cleanLayout(data.layout);
        if (!bar || !layout) return;
        if (data.id && asked.has(data.id)) {
            const answer = asked.get(data.id);
            asked.delete(data.id);
            answer(layout);
            return;
        }
        if (data.save === true) changed(Number(bar.dataset.fileId), layout, bar);
    });

    window.addEventListener('pagehide', () => {
        [...pending.keys()].forEach(id => flush(id, true));
    });

    // -- In the pane's frame --------------------------------------------------------

    let frameController = null;
    let frameListening = false;

    /**
     * Draw a network chart in the pane's frame from the page's payload and its layout, and
     * follow the page's commands (lock, unlock, apply, report). ``post`` reaches the page.
     */
    function attachFrame(chart, payload, post) {
        frameController = arrange(chart, payload.option, {
            changed: layout => post({ type: 'spark-chart-arranged', save: true, layout }),
        });
        frameController.draw(cleanLayout(payload.layout));
        if (!frameListening) {
            frameListening = true;
            window.addEventListener('message', event => {
                if (event.source !== window.parent || !frameController) return;
                const data = event.data || {};
                if (data.type !== 'spark-chart-layout') return;
                if (data.action === 'lock' || data.action === 'unlock') {
                    const layout = data.action === 'lock' ? frameController.lock() : frameController.unlock();
                    post({ type: 'spark-chart-arranged', save: true, layout });
                } else if (data.action === 'apply') {
                    frameController.follow(cleanLayout(data.layout));
                } else if (data.action === 'report') {
                    post({ type: 'spark-chart-arranged', id: data.id, layout: frameController.arrangement() });
                }
            });
        }
        return frameController;
    }

    function redrawAll() {
        prune();
        drawn.forEach(draw);
    }

    document.addEventListener('app-theme-changed', redrawAll);

    root.SparkCharts = {
        ...logic,
        appendCard,
        toolbar,
        saveImage,
        framePayload,
        redrawAll,
        arrange,
        attachFrame,
        flushLayouts: () => Promise.all([...pending.keys()].map(id => flush(id, false))),
        paneArrangement: fileId => {
            const bar = paneBars(fileId)[0];
            return bar ? paneArrangement(bar) : Promise.resolve(null);
        },
        _drawn: drawn,
        _layouts: layouts,
    };
}(typeof window !== 'undefined' ? window : globalThis));
