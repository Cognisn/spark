/**
 * Spark: tables in the conversation (TB2 to TB5).
 *
 * create_table answers with a card line (the document preview's "[spark-preview]" line,
 * kind "table"). SparkTables.appendCard draws the table in the message: its title, a
 * toolbar (Open in preview, Download CSV, Download Excel, which rows, hidden columns),
 * the rows at a fixed height that scrolls, a heading per column that sorts, a filter
 * row, and a pager. The preview pane draws the same view full size (SparkTables.mount
 * with inPane), with no Open in preview.
 *
 * The rows always come from the table API, a page at a time: GET
 * /tables/api/<file id>/page?page&size&sort&dir&filters answers the shown columns and
 * one page of rows, sorted and filtered on the server over every row, through the
 * conversation's access decision. Hidden columns never reach the page. Every cell is
 * set as text (textContent), so nothing a tool returned can be markup or a link.
 *
 * Later waves hook onto the drawn rows: SparkTables.onRows(fn) calls fn({view, body,
 * tbody, rows}) after each page is drawn (each <tr> carries data-row, the row's index
 * in the snapshot), and SparkTables.redraw(fileId) asks every view of a table for its
 * current page again.
 *
 * Buttons (TB4 to TB12): a buttons cell holds the row's own buttons as the viewer may
 * use them, drawn by buttons.js (SparkButtons.draw), and clicked through the buttons
 * API by id. Once a page is drawn the toggle states of its rows, and only its rows, are
 * read (GET /tables/api/<file id>/rows), and again for a row after each click, which
 * also refreshes the tags column the buttons column names; a failed click shows its
 * notice and the row's state as it is. The arrow keys move between the buttons of the
 * grid (left and right along a row, up and down to the same button of the next row
 * with buttons). A table with table-level buttons has a tick box on each row and a bar
 * above the rows: the rows to act on (ticked rows, the current view or all rows, each
 * with its count) and the buttons; a write over several rows asks once with the count,
 * then confirms through the buttons API.
 *
 * The logic part (no DOM) exports itself under Node for tests.
 */
(function (root) {
    'use strict';

    const HEIGHT = 360;
    const PAGE_SIZE = 50;
    const DEBOUNCE_MS = 300;
    const KINDS = ['table'];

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
        return `${base || 'table'}.${extension}`;
    }

    function isTable(card) {
        return !!card && KINDS.includes(card.kind);
    }

    function newState() {
        return { page: 1, size: PAGE_SIZE, sort: null, dir: 'asc', filters: {} };
    }

    function queryParams(state) {
        const params = new URLSearchParams();
        params.set('page', String(state.page || 1));
        params.set('size', String(state.size || PAGE_SIZE));
        if (state.sort) {
            params.set('sort', state.sort);
            params.set('dir', state.dir === 'desc' ? 'desc' : 'asc');
        }
        if (state.filters && Object.keys(state.filters).length) {
            params.set('filters', JSON.stringify(state.filters));
        }
        return params;
    }

    function pageUrl(fileId, state) {
        return `/tables/api/${encodeURIComponent(fileId)}/page?${queryParams(state)}`;
    }

    /** A download: the current view (with the query) or all rows; hidden columns if chosen. */
    function exportUrl(fileId, state, format, view, hidden) {
        const params = view === 'current' ? queryParams(state) : new URLSearchParams();
        params.delete('page');
        params.delete('size');
        params.set('format', format === 'xlsx' ? 'xlsx' : 'csv');
        params.set('view', view === 'current' ? 'current' : 'all');
        params.set('hidden', hidden ? '1' : '0');
        return `/tables/api/${encodeURIComponent(fileId)}/export?${params}`;
    }

    /** The next sort when a heading is chosen: ascending, descending, then none. */
    function nextSort(state, key) {
        if (state.sort !== key) return { sort: key, dir: 'asc' };
        if (state.dir === 'asc') return { sort: key, dir: 'desc' };
        return { sort: null, dir: 'asc' };
    }

    function localDay(text, end) {
        const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(text || ''));
        if (!match) return null;
        const [y, m, d] = [Number(match[1]), Number(match[2]) - 1, Number(match[3])];
        const moment = end ? new Date(y, m, d, 23, 59, 59) : new Date(y, m, d, 0, 0, 0);
        return Number.isNaN(moment.getTime()) ? null : moment.toISOString().replace('.000Z', 'Z');
    }

    /**
     * The filters with one operation set from a control's value (or removed when the
     * value is empty). A date and time filter takes the viewer's local day as instants.
     */
    function setFilter(filters, column, op, raw) {
        const out = JSON.parse(JSON.stringify(filters || {}));
        const rule = Object.assign({}, out[column.key] || {});
        const text = raw == null ? '' : String(raw).trim();
        let value = null;
        if (text !== '') {
            if (op === 'min' || op === 'max') {
                const number = Number(text.replace(/[,\s]/g, ''));
                value = Number.isFinite(number) ? number : null;
            } else if (op === 'is') {
                value = text === 'yes' ? true : text === 'no' ? false : null;
            } else if ((op === 'from' || op === 'to') && column.type === 'datetime') {
                value = localDay(text, op === 'to');
            } else if (op === 'from' || op === 'to') {
                value = /^\d{4}-\d{2}-\d{2}$/.test(text) ? text : null;
            } else {
                value = text.slice(0, 200);
            }
        }
        if (value === null) delete rule[op];
        else rule[op] = value;
        if (Object.keys(rule).length) out[column.key] = rule;
        else delete out[column.key];
        return out;
    }

    function numberText(format, value, locale) {
        const fmt = format || {};
        const options = { useGrouping: fmt.thousands !== false };
        if (Number.isInteger(fmt.decimals)) {
            options.minimumFractionDigits = fmt.decimals;
            options.maximumFractionDigits = fmt.decimals;
        } else {
            options.maximumFractionDigits = 6;
        }
        const text = new Intl.NumberFormat(locale, options).format(value);
        const unit = fmt.unit ? String(fmt.unit) : '';
        if (!unit) return text;
        if (fmt.unit_before) return `${unit}${text}`;
        return unit === '%' ? `${text}%` : `${text} ${unit}`;
    }

    /**
     * A cell as the viewer reads it: text for every type, a list of labels for tags.
     * Nothing is interpreted: the value is only ever shown as text.
     */
    function formatCell(column, value, options) {
        const opts = options || {};
        if (value === null || value === undefined) return column.type === 'tags' ? [] : '';
        const fmt = column.format || {};
        switch (column.type) {
            case 'number':
                return typeof value === 'number' ? numberText(fmt, value, opts.locale) : String(value);
            case 'date': {
                const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(value));
                if (!match) return String(value);
                const moment = Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
                return new Intl.DateTimeFormat(opts.locale, {
                    dateStyle: fmt.style || 'medium', timeZone: 'UTC',
                }).format(moment);
            }
            case 'datetime': {
                const moment = new Date(String(value));
                if (Number.isNaN(moment.getTime())) return String(value);
                return new Intl.DateTimeFormat(opts.locale, {
                    dateStyle: fmt.style || 'medium', timeStyle: 'short', timeZone: opts.timeZone,
                }).format(moment);
            }
            case 'boolean':
                return value ? 'Yes' : 'No';
            case 'tags':
                return Array.isArray(value) ? value.map(String) : [String(value)];
            default:
                return String(value);
        }
    }

    /** The pager's line: which rows of how many, and how many the filters left out. */
    function summary(body) {
        if (!body) return '';
        const n = value => Number(value || 0).toLocaleString('en-AU');
        if (!body.matched) {
            return body.total ? `No rows match the filters (${n(body.total)} rows in all).` : 'No rows.';
        }
        const first = (body.page - 1) * body.size + 1;
        const last = Math.min(body.page * body.size, body.matched);
        const filtered = body.matched < body.total ? ` (filtered from ${n(body.total)})` : '';
        return `Rows ${n(first)} to ${n(last)} of ${n(body.matched)}${filtered}`;
    }

    // -- Buttons (logic) ----------------------------------------------------------------

    const SCOPES = ['selected', 'view', 'all'];
    const SCOPE_NAMES = { selected: 'Ticked rows', view: 'Current view', all: 'All rows' };
    const FRESH_ROWS = 10;
    const MOST_ROWS = 200;

    /** The states of these rows' toggles, read as the viewer (fresh: read again now). */
    function rowsUrl(fileId, rows, fresh) {
        const ids = (rows || []).filter(r => Number.isInteger(r) && r >= 0);
        return `/tables/api/${encodeURIComponent(fileId)}/rows?rows=${ids.join(',')}&fresh=${fresh ? 1 : 0}`;
    }

    function bulkUrl(fileId) {
        return `/tables/api/${encodeURIComponent(fileId)}/bulk`;
    }

    /** Rows in groups a request may ask for: at most 10 when read again now. */
    function rowGroups(rows, fresh) {
        const size = fresh ? FRESH_ROWS : MOST_ROWS;
        const out = [];
        for (let i = 0; i < rows.length; i += size) out.push(rows.slice(i, i + size));
        return out;
    }

    /** What a table button sends: its index, the scope, and the ticked rows or the view. */
    function bulkBody(index, scope, selected, state) {
        const body = { button: index, scope };
        if (scope === 'selected') body.rows = [...(selected || [])].sort((a, b) => a - b);
        if (scope === 'view') {
            const query = {};
            if (state && state.sort) {
                query.sort = state.sort;
                query.dir = state.dir === 'desc' ? 'desc' : 'asc';
            }
            if (state && state.filters && Object.keys(state.filters).length) query.filters = state.filters;
            body.query = query;
        }
        return body;
    }

    /** How many rows each scope covers now. */
    function scopeCounts(selectedCount, body) {
        return {
            selected: Number(selectedCount || 0),
            view: body ? Number(body.matched || 0) : 0,
            all: body ? Number(body.total || 0) : 0,
        };
    }

    function scopeLabel(scope, count) {
        return `${SCOPE_NAMES[scope] || scope} (${Number(count || 0).toLocaleString('en-AU')})`;
    }

    /** The scopes the table's buttons offer, in their usual order. */
    function tableScopes(buttons) {
        const offered = new Set();
        (buttons || []).forEach(b => (b.scopes || []).forEach(scope => offered.add(scope)));
        return SCOPES.filter(scope => offered.has(scope));
    }

    /** Whether a table button can act on a scope now, and why not. */
    function bulkState(button, scope, counts) {
        if (!button || !button.enabled) {
            return { enabled: false, reason: (button && button.reason) || 'You cannot use this button.' };
        }
        if (!(button.scopes || []).includes(scope)) {
            return { enabled: false, reason: `This button does not act on ${(SCOPE_NAMES[scope] || scope).toLowerCase()}.` };
        }
        if (!counts || !counts[scope]) {
            return { enabled: false, reason: scope === 'selected' ? 'Tick the rows to act on first.' : 'There are no rows to act on.' };
        }
        return { enabled: true, reason: '' };
    }

    /** A buttons cell as a set view for SparkButtons.draw: one per table, row and column. */
    function cellView(fileId, row, key, buttons) {
        return { id: `table-${fileId}-${row}-${key}`, buttons: Array.isArray(buttons) ? buttons : [], reply: null };
    }

    /** The positions of the buttons columns among the drawn columns. */
    function buttonPlaces(columns) {
        return (columns || []).map((c, i) => (c.type === 'buttons' ? i : -1)).filter(i => i >= 0);
    }

    /**
     * Where focus goes from the button at {row, index} (index along the row's buttons)
     * for a key, given how many buttons each drawn row has; null when it stays.
     */
    function gridMove(key, position, counts) {
        let { row, index } = position;
        if (key === 'ArrowRight') index += 1;
        else if (key === 'ArrowLeft') index -= 1;
        else if (key === 'Home') index = 0;
        else if (key === 'End') index = (counts[row] || 1) - 1;
        else if (key === 'ArrowDown' || key === 'ArrowUp') {
            const step = key === 'ArrowDown' ? 1 : -1;
            let next = row + step;
            while (next >= 0 && next < counts.length && !counts[next]) next += step;
            if (next < 0 || next >= counts.length) return null;
            return { row: next, index: Math.min(index, counts[next] - 1) };
        } else return null;
        if (index < 0 || index >= (counts[row] || 0)) return null;
        return { row, index };
    }

    function confirmText(count) {
        const n = Number(count || 0).toLocaleString('en-AU');
        return `This changes ${n} item${count === 1 ? '' : 's'}. Confirm to go ahead.`;
    }

    const logic = { HEIGHT, PAGE_SIZE, KINDS, SCOPES, FRESH_ROWS, fileName, isTable, newState,
        pageUrl, exportUrl, nextSort, setFilter, formatCell, summary, rowsUrl, bulkUrl, rowGroups,
        bulkBody, scopeCounts, scopeLabel, tableScopes, bulkState, cellView, buttonPlaces,
        gridMove, confirmText };
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = logic;
        return;
    }

    // -- The page ---------------------------------------------------------------------

    const views = new Set();
    const rowHooks = [];

    function element(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    function icon(name) {
        const glyph = element('i', `bi ${name}`);
        glyph.setAttribute('aria-hidden', 'true');
        return glyph;
    }

    function setStatus(view, text, isError) {
        view.status.textContent = text || '';
        view.status.hidden = !text;
        view.status.classList.toggle('table-card-error', !!isError);
    }

    function updateDownloads(view) {
        const which = view.rowsChoice.value === 'current' ? 'current' : 'all';
        const hidden = view.hiddenInput.checked;
        view.downloads.forEach(link => {
            const format = link.dataset.action;
            link.href = exportUrl(view.card.file_id, view.state, format, which, hidden);
            link.setAttribute('download', fileName(view.card.title, format));
        });
    }

    function toolbar(view, inPane) {
        const card = view.card;
        const bar = element('div', 'table-toolbar');
        bar.setAttribute('role', 'toolbar');
        bar.setAttribute('aria-label', `Table actions for ${card.title}`);
        if (!inPane) {
            const open = element('button', 'btn btn-app-ghost btn-sm table-action');
            open.type = 'button';
            open.dataset.action = 'open';
            open.setAttribute('aria-label', `Open in preview: ${card.title}`);
            open.appendChild(icon('bi-layout-sidebar-reverse'));
            open.appendChild(element('span', null, 'Open in preview'));
            open.addEventListener('click', () => {
                if (root.SparkPreview) root.SparkPreview.open(card, { focus: true, from: open });
            });
            bar.appendChild(open);
        }
        view.downloads = [['csv', 'Download CSV', 'bi-filetype-csv'],
            ['xlsx', 'Download Excel', 'bi-file-earmark-spreadsheet']].map(([format, label, glyph]) => {
            const link = element('a', 'btn btn-app-ghost btn-sm table-action');
            link.dataset.action = format;
            link.rel = 'noopener';
            link.setAttribute('aria-label', `${label}: ${card.title}`);
            link.appendChild(icon(glyph));
            link.appendChild(element('span', null, label));
            bar.appendChild(link);
            return link;
        });
        const choice = element('select', 'form-select form-select-sm table-rows-choice');
        choice.setAttribute('aria-label', 'Rows to download');
        [['current', 'Current view'], ['all', 'All rows']].forEach(([value, label]) => {
            const option = element('option', null, label);
            option.value = value;
            choice.appendChild(option);
        });
        choice.addEventListener('change', () => updateDownloads(view));
        bar.appendChild(choice);
        view.rowsChoice = choice;
        const hiddenLabel = element('label', 'table-hidden-choice');
        hiddenLabel.hidden = true;
        const hiddenInput = element('input', 'form-check-input table-hidden-input');
        hiddenInput.type = 'checkbox';
        hiddenInput.addEventListener('change', () => updateDownloads(view));
        hiddenLabel.appendChild(hiddenInput);
        hiddenLabel.appendChild(element('span', null, 'Include hidden columns'));
        bar.appendChild(hiddenLabel);
        view.hiddenInput = hiddenInput;
        view.hiddenLabel = hiddenLabel;
        bar.addEventListener('keydown', event => {
            if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft') return;
            if (event.target && event.target.tagName === 'SELECT') return;
            const items = [...bar.querySelectorAll('.table-action, .table-rows-choice, .table-hidden-input')]
                .filter(item => !item.closest('[hidden]'));
            const index = items.indexOf(document.activeElement);
            if (index < 0) return;
            event.preventDefault();
            const step = event.key === 'ArrowRight' ? 1 : -1;
            items[(index + step + items.length) % items.length].focus();
        });
        return bar;
    }

    function schedule(view) {
        clearTimeout(view.timer);
        view.timer = setTimeout(() => {
            view.state.page = 1;
            load(view);
        }, DEBOUNCE_MS);
    }

    function filterControl(view, column) {
        const cell = element('th', 'table-filter-cell');
        cell.scope = 'col';
        const add = (op, type, label, extra) => {
            const input = element(type === 'select' ? 'select' : 'input', 'form-control form-control-sm table-filter');
            if (type !== 'select') input.type = type;
            input.dataset.key = column.key;
            input.dataset.op = op;
            input.setAttribute('aria-label', `${label}: ${column.name}`);
            if (extra) extra(input);
            const update = () => {
                view.state.filters = setFilter(view.state.filters, column, op, input.value);
                schedule(view);
            };
            input.addEventListener(type === 'select' || type === 'date' ? 'change' : 'input', update);
            cell.appendChild(input);
            return input;
        };
        if (column.type === 'number') {
            add('min', 'number', 'At least', i => { i.placeholder = 'Min'; i.step = 'any'; });
            add('max', 'number', 'At most', i => { i.placeholder = 'Max'; i.step = 'any'; });
        } else if (column.type === 'date' || column.type === 'datetime') {
            add('from', 'date', 'From');
            add('to', 'date', 'To');
        } else if (column.type === 'boolean') {
            add('is', 'select', 'Filter', select => {
                [['', 'Any'], ['yes', 'Yes'], ['no', 'No']].forEach(([value, label]) => {
                    const option = element('option', null, label);
                    option.value = value;
                    select.appendChild(option);
                });
            });
        } else if (column.type === 'tags') {
            add('includes', 'search', 'Has tag', i => { i.placeholder = 'Tag'; });
        } else if (column.type === 'buttons') {
            // Buttons are neither sorted nor filtered.
        } else {
            add('contains', 'search', 'Contains', i => { i.placeholder = 'Filter'; });
        }
        return cell;
    }

    function drawHead(view, columns) {
        const selectable = !!view.selectable;
        const signature = JSON.stringify([selectable, columns.map(c => [c.key, c.name, c.type])]);
        if (view.headSignature === signature) {
            updateSortMarks(view);
            updateTickAll(view);
            return;
        }
        view.headSignature = signature;
        view.columns = columns;
        const head = view.thead;
        head.textContent = '';
        const names = element('tr', 'table-head-row');
        if (selectable) {
            const th = element('th', 'table-head table-select');
            th.scope = 'col';
            const all = element('input', 'form-check-input table-tick-all');
            all.type = 'checkbox';
            all.setAttribute('aria-label', 'Tick every row on this page');
            all.addEventListener('change', () => {
                (view.body ? view.body.rows : []).forEach(r => {
                    if (all.checked) view.selected.add(r.row); else view.selected.delete(r.row);
                });
                view.tbody.querySelectorAll('.table-tick').forEach(box => { box.checked = all.checked; });
                updateBulk(view);
            });
            th.appendChild(all);
            names.appendChild(th);
            view.tickAll = all;
        }
        columns.forEach(column => {
            const th = element('th', `table-head table-type-${column.type}`);
            th.scope = 'col';
            th.dataset.key = column.key;
            if (column.type === 'buttons') {
                th.appendChild(element('span', 'table-sort-name table-buttons-name', column.name));
                names.appendChild(th);
                return;
            }
            const button = element('button', 'table-sort');
            button.type = 'button';
            button.dataset.key = column.key;
            button.appendChild(element('span', 'table-sort-name', column.name));
            button.appendChild(icon('bi-arrow-down-up table-sort-icon'));
            button.addEventListener('click', () => {
                Object.assign(view.state, nextSort(view.state, column.key));
                view.state.page = 1;
                load(view);
            });
            th.appendChild(button);
            names.appendChild(th);
        });
        const filters = element('tr', 'table-filter-row');
        if (selectable) filters.appendChild(element('th', 'table-filter-cell table-select'));
        columns.forEach(column => filters.appendChild(filterControl(view, column)));
        head.appendChild(names);
        head.appendChild(filters);
        updateSortMarks(view);
        updateTickAll(view);
    }

    function updateTickAll(view) {
        if (!view.tickAll || !view.body) return;
        const rows = view.body.rows.map(r => r.row);
        const ticked = rows.filter(r => view.selected.has(r)).length;
        view.tickAll.checked = rows.length > 0 && ticked === rows.length;
        view.tickAll.indeterminate = ticked > 0 && ticked < rows.length;
    }

    function updateSortMarks(view) {
        view.thead.querySelectorAll('th.table-head:not(.table-select):not(.table-type-buttons)').forEach(th => {
            const on = view.state.sort === th.dataset.key;
            const direction = on ? (view.state.dir === 'desc' ? 'descending' : 'ascending') : 'none';
            th.setAttribute('aria-sort', direction);
            const button = th.querySelector('.table-sort');
            const name = th.querySelector('.table-sort-name').textContent;
            button.setAttribute('aria-label', on
                ? `${name}, sorted ${direction}; choose to sort ${direction === 'ascending' ? 'descending' : 'unsorted'}`
                : `${name}; choose to sort ascending`);
            const glyph = th.querySelector('.table-sort-icon');
            glyph.className = `bi ${on ? (view.state.dir === 'desc' ? 'bi-sort-down' : 'bi-sort-up') : 'bi-arrow-down-up'} table-sort-icon`;
        });
    }

    function drawRows(view, body) {
        const tbody = view.tbody;
        tbody.textContent = '';
        const locale = undefined;
        const timeZone = undefined;
        body.rows.forEach(row => {
            const tr = element('tr', 'table-row');
            tr.dataset.row = String(row.row);
            if (view.selectable) {
                const td = element('td', 'table-cell table-select');
                const box = element('input', 'form-check-input table-tick');
                box.type = 'checkbox';
                box.checked = view.selected.has(row.row);
                const first = body.columns.findIndex(c => c.type !== 'buttons');
                const name = first >= 0 ? formatCell(body.columns[first], row.cells[first], {}) : '';
                box.setAttribute('aria-label', `Tick row ${Array.isArray(name) ? name.join(', ') : name}`.trim());
                box.addEventListener('change', () => {
                    if (box.checked) view.selected.add(row.row); else view.selected.delete(row.row);
                    updateTickAll(view);
                    updateBulk(view);
                });
                td.appendChild(box);
                tr.appendChild(td);
            }
            body.columns.forEach((column, index) => {
                const td = element('td', `table-cell table-type-${column.type}`);
                td.dataset.key = column.key;
                if (column.type === 'buttons') {
                    drawButtons(view, td, row.row, column.key, row.cells[index]);
                    tr.appendChild(td);
                    return;
                }
                const shown = formatCell(column, row.cells[index], { locale, timeZone });
                if (column.type === 'tags') {
                    shown.forEach(tag => td.appendChild(element('span', 'table-tag', tag)));
                } else {
                    td.textContent = shown;
                    if (column.type === 'date' || column.type === 'datetime') {
                        td.title = String(row.cells[index] || '');
                    }
                }
                tr.appendChild(td);
            });
            tbody.appendChild(tr);
        });
        if (!body.rows.length) {
            const tr = element('tr', 'table-empty-row');
            const td = element('td', 'table-empty', summary(body));
            td.colSpan = Math.max(1, body.columns.length + (view.selectable ? 1 : 0));
            tr.appendChild(td);
            tbody.appendChild(tr);
        }
    }

    function drawButtons(view, td, row, key, buttons) {
        const set = cellView(view.card.file_id, row, key, buttons);
        if (!set.buttons.length || !root.SparkButtons) return;
        root.SparkButtons.draw(td, set, {
            refresh: false,
            onDone: (model, answer) => afterClick(view, row, model, answer),
        });
    }

    function setTags(td, tags) {
        td.textContent = '';
        (tags || []).forEach(tag => td.appendChild(element('span', 'table-tag', String(tag))));
    }

    /** Show the states and tags the rows endpoint answered, in the rows they belong to. */
    function applyRows(view, answer) {
        const states = {};
        (answer.rows || []).forEach(update => {
            Object.assign(states, update.states || {});
            const tr = view.tbody.querySelector(`tr[data-row="${Number(update.row)}"]`);
            if (!tr) return;
            Object.entries(update.tags || {}).forEach(([key, tags]) => {
                const td = tr.querySelector(`td[data-key="${String(key).replace(/[^A-Za-z0-9_-]/g, '')}"]`);
                if (td && td.classList.contains('table-type-tags')) setTags(td, tags);
            });
        });
        if (root.SparkButtons) root.SparkButtons.apply(states);
    }

    /** Read the toggle states of these rows (the rows on screen), in groups. */
    async function readRows(view, rows, fresh) {
        const wanted = (rows || []).filter(r => Number.isInteger(r));
        if (!wanted.length || !view.hasToggles) return;
        const ticket = view.ticket;
        for (const group of rowGroups(wanted, fresh)) {
            try {
                const resp = await fetch(rowsUrl(view.card.file_id, group, fresh), { credentials: 'same-origin' });
                if (!resp.ok || ticket !== view.ticket) return;
                applyRows(view, await resp.json());
            } catch (err) {
                return;
            }
        }
    }

    function afterClick(view, row, model, answer) {
        if (model.kind === 'open') return;
        // The row is read again in place: the new state, or the state as it is after a
        // failed click, and the tags column the buttons refresh.
        readRows(view, [row], true);
    }

    function drawBulk(view, body) {
        const buttons = body.table_buttons || [];
        view.selectable = buttons.length > 0;
        view.bulk.hidden = !buttons.length;
        if (!buttons.length) return;
        const signature = JSON.stringify(buttons.map(b => [b.index, b.label, b.enabled, b.reason, b.scopes]));
        if (view.bulkSignature !== signature) {
            view.bulkSignature = signature;
            view.bulkButtons.textContent = '';
            view.bulkNodes = buttons.map(button => {
                const node = element('button', 'btn btn-sm spark-button table-bulk-button', button.label);
                node.type = 'button';
                node.dataset.index = String(button.index);
                if (button.class !== 'read') node.classList.add('spark-button-write');
                node.addEventListener('click', () => runBulk(view, button, node));
                view.bulkButtons.appendChild(node);
                return { button, node };
            });
            const scopes = tableScopes(buttons);
            const keep = view.scope.value;
            view.scope.textContent = '';
            scopes.forEach(scope => {
                const option = element('option', null, scope);
                option.value = scope;
                view.scope.appendChild(option);
            });
            view.scope.value = scopes.includes(keep) ? keep : scopes[0];
        }
        updateBulk(view);
    }

    function updateBulk(view) {
        if (!view.bulkNodes || !view.body) return;
        const counts = scopeCounts(view.selected.size, view.body);
        [...view.scope.options].forEach(option => { option.textContent = scopeLabel(option.value, counts[option.value]); });
        const scope = view.scope.value;
        view.bulkNodes.forEach(({ button, node }) => {
            const state = bulkState(button, scope, counts);
            const detail = root.SparkButtons ? root.SparkButtons.detailText(button) : '';
            node.setAttribute('aria-disabled', state.enabled ? 'false' : 'true');
            node.classList.toggle('disabled', !state.enabled);
            node.title = [detail, state.reason].filter(Boolean).join('. ');
            node.setAttribute('aria-label', `${button.label}: ${scopeLabel(scope, counts[scope])}${state.reason ? `. ${state.reason}` : ''}`);
        });
    }

    function bulkNotice(view, text, failed) {
        view.bulkStatus.textContent = text || '';
        view.bulkStatus.classList.toggle('failed', !!failed);
    }

    async function postJson(url, body) {
        const resp = await fetch(url, {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body || {}),
        });
        let data = {};
        try { data = await resp.json(); } catch (err) { data = {}; }
        return { ok: resp.ok, status: resp.status, data };
    }

    async function finishBulk(view, data) {
        const failed = data.status !== 'done';
        const text = root.SparkButtons ? root.SparkButtons.outcomeText(data) : (data.message || '');
        bulkNotice(view, failed ? text : (text || 'Done.'), failed);
        if (!failed && view.body) await readRows(view, view.body.rows.map(r => r.row), true);
    }

    async function runBulk(view, button, node) {
        if (node.getAttribute('aria-disabled') === 'true' || node.dataset.busy === '1') return;
        node.dataset.busy = '1';
        view.confirm.hidden = true;
        bulkNotice(view, 'Working…');
        try {
            const scope = view.scope.value;
            const answer = await postJson(bulkUrl(view.card.file_id), bulkBody(button.index, scope, view.selected, view.state));
            const data = answer.data || {};
            if (data.status === 'confirm' && data.confirmation && data.button) {
                askBulk(view, node, data);
                return;
            }
            await finishBulk(view, data.error ? { status: 'failed', message: data.error } : data);
        } catch (err) {
            bulkNotice(view, 'The button could not be reached.', true);
        } finally {
            delete node.dataset.busy;
        }
    }

    function askBulk(view, node, data) {
        const box = view.confirm;
        box.textContent = '';
        box.hidden = false;
        bulkNotice(view, '');
        const count = data.confirmation.count;
        box.appendChild(element('span', 'table-bulk-confirm-text', confirmText(count)));
        const yes = element('button', 'btn btn-sm btn-app-primary', `Confirm (${Number(count).toLocaleString('en-AU')})`);
        yes.type = 'button';
        const no = element('button', 'btn btn-sm btn-app-ghost', 'Cancel');
        no.type = 'button';
        yes.addEventListener('click', async () => {
            box.hidden = true;
            bulkNotice(view, 'Working…');
            const url = root.SparkButtons ? root.SparkButtons.clickUrl(data.button) : `/buttons/api/${encodeURIComponent(data.button)}/click`;
            try {
                const answer = await postJson(url, { confirmation: data.confirmation.token });
                await finishBulk(view, answer.data || {});
            } catch (err) {
                bulkNotice(view, 'The button could not be reached.', true);
            }
            node.focus();
        });
        no.addEventListener('click', () => {
            box.hidden = true;
            box.textContent = '';
            bulkNotice(view, '');
            node.focus();
        });
        box.appendChild(yes);
        box.appendChild(no);
        yes.focus();
    }

    /** The arrow keys move between the grid's buttons. */
    function gridKeys(view, event) {
        const target = event.target;
        if (!target || !target.classList || !target.classList.contains('spark-button')) return;
        const trs = [...view.tbody.querySelectorAll('tr.table-row')];
        const lists = trs.map(tr => [...tr.querySelectorAll('td.table-type-buttons .spark-button')]);
        const row = trs.indexOf(target.closest('tr'));
        if (row < 0) return;
        const index = lists[row].indexOf(target);
        const next = gridMove(event.key, { row, index }, lists.map(l => l.length));
        if (!next) return;
        event.preventDefault();
        lists[next.row][next.index].focus();
    }

    function drawPager(view, body) {
        view.summary.textContent = summary(body);
        view.prev.disabled = body.page <= 1;
        view.next.disabled = body.page >= body.pages;
        view.pageLabel.textContent = `Page ${body.page} of ${body.pages}`;
    }

    async function load(view) {
        const ticket = ++view.ticket;
        view.element.setAttribute('aria-busy', 'true');
        try {
            const resp = await fetch(pageUrl(view.card.file_id, view.state), { credentials: 'same-origin' });
            if (ticket !== view.ticket) return;
            if (!resp.ok) {
                let message = resp.status === 404 ? 'This table is no longer available to you.'
                    : 'The table could not be loaded.';
                if (resp.status === 400) {
                    try { message = (await resp.json()).error || message; } catch (err) { /* keep */ }
                }
                throw new Error(message);
            }
            const body = await resp.json();
            if (ticket !== view.ticket) return;
            view.body = body;
            view.state.page = body.page;
            if (view.caption) {
                view.caption.textContent = body.caption || '';
                view.caption.hidden = !body.caption;
            }
            view.hiddenLabel.hidden = !body.hidden_columns;
            drawBulk(view, body);
            view.hasToggles = body.rows.some(r => buttonPlaces(body.columns).some(
                place => (r.cells[place] || []).some(b => b && b.kind === 'toggle')));
            drawHead(view, body.columns);
            drawRows(view, body);
            drawPager(view, body);
            readRows(view, body.rows.map(r => r.row), false);
            updateDownloads(view);
            view.scroller.scrollTop = 0;
            view.element.dataset.drawn = 'table';
            setStatus(view, '');
            rowHooks.forEach(hook => {
                try { hook({ view, body, tbody: view.tbody, rows: body.rows }); } catch (err) { /* a hook never breaks the table */ }
            });
        } catch (err) {
            if (ticket !== view.ticket) return;
            view.element.dataset.drawn = 'error';
            setStatus(view, err && err.message ? err.message : 'The table could not be loaded.', true);
        } finally {
            if (ticket === view.ticket) view.element.removeAttribute('aria-busy');
        }
    }

    /**
     * A view of a stored table: the element (a figure) and its state. In the message it
     * has a fixed height; in the pane (inPane) it fills the panel.
     */
    function mount(card, options) {
        const opts = options || {};
        const inPane = !!opts.inPane;
        const figure = element('figure', `table-card${inPane ? ' table-card-pane' : ''}`);
        figure.dataset.fileId = String(card.file_id);
        figure.dataset.kind = 'table';
        const view = { card, element: figure, state: newState(), ticket: 0, inPane, body: null,
            selected: new Set(), selectable: false, hasToggles: false };
        if (!inPane) {
            const header = element('div', 'table-card-header');
            header.appendChild(icon('bi-table table-card-icon'));
            header.appendChild(element('span', 'table-card-title', card.title));
            figure.appendChild(header);
        }
        figure.appendChild(toolbar(view, inPane));
        const bulk = element('div', 'table-bulk');
        bulk.hidden = true;
        bulk.setAttribute('role', 'group');
        bulk.setAttribute('aria-label', `Act on rows of ${card.title}`);
        const scope = element('select', 'form-select form-select-sm table-bulk-scope');
        scope.setAttribute('aria-label', 'Rows to act on');
        scope.addEventListener('change', () => updateBulk(view));
        const bulkButtons = element('span', 'table-bulk-buttons');
        const confirm = element('span', 'table-bulk-confirm');
        confirm.hidden = true;
        const bulkStatus = element('span', 'table-bulk-status');
        bulkStatus.setAttribute('role', 'status');
        bulk.appendChild(scope);
        bulk.appendChild(bulkButtons);
        bulk.appendChild(confirm);
        bulk.appendChild(bulkStatus);
        figure.appendChild(bulk);
        Object.assign(view, { bulk, scope, bulkButtons, confirm, bulkStatus });
        const scroller = element('div', 'table-scroll');
        scroller.tabIndex = 0;
        scroller.setAttribute('role', 'region');
        scroller.setAttribute('aria-label', `Rows of ${card.title}`);
        if (!inPane) scroller.style.height = `${HEIGHT}px`;
        const table = element('table', 'spark-table');
        const thead = element('thead');
        const tbody = element('tbody');
        table.appendChild(thead);
        table.appendChild(tbody);
        tbody.addEventListener('keydown', event => gridKeys(view, event));
        scroller.appendChild(table);
        figure.appendChild(scroller);
        const pager = element('div', 'table-pager');
        const prev = element('button', 'btn btn-app-ghost btn-sm table-page-prev');
        prev.type = 'button';
        prev.setAttribute('aria-label', 'Previous page');
        prev.appendChild(icon('bi-chevron-left'));
        const pageLabel = element('span', 'table-page-label');
        const next = element('button', 'btn btn-app-ghost btn-sm table-page-next');
        next.type = 'button';
        next.setAttribute('aria-label', 'Next page');
        next.appendChild(icon('bi-chevron-right'));
        const summaryLine = element('span', 'table-summary');
        summaryLine.setAttribute('aria-live', 'polite');
        prev.addEventListener('click', () => { view.state.page = Math.max(1, view.state.page - 1); load(view); });
        next.addEventListener('click', () => { view.state.page += 1; load(view); });
        pager.appendChild(prev);
        pager.appendChild(pageLabel);
        pager.appendChild(next);
        pager.appendChild(summaryLine);
        figure.appendChild(pager);
        const caption = element('figcaption', 'table-card-caption');
        caption.hidden = true;
        figure.appendChild(caption);
        const status = element('span', 'table-status');
        status.setAttribute('role', 'status');
        status.hidden = true;
        figure.appendChild(status);
        Object.assign(view, { scroller, table, thead, tbody, prev, next, pageLabel,
            summary: summaryLine, caption, status });
        updateDownloads(view);
        views.add(view);
        load(view);
        return view;
    }

    /**
     * Draw a table card at the end of the conversation. Returns the card's element, or
     * null when the card is not a table of this conversation.
     */
    function appendCard(card) {
        const container = document.getElementById('chat-messages');
        const pane = document.getElementById('preview-pane');
        const conversation = pane ? Number(pane.dataset.conversationId) : NaN;
        if (!isTable(card) || !container || card.conversation_id !== conversation) return null;
        const wrapper = element('div', 'chat-message-wrapper assistant table-card-wrapper');
        const view = mount(card, { inPane: false });
        wrapper.appendChild(view.element);
        container.appendChild(wrapper);
        return view.element;
    }

    /** Ask every drawn view of a table (or of every table) for its current page again. */
    function redraw(fileId) {
        views.forEach(view => {
            if (!document.contains(view.element)) {
                views.delete(view);
                return;
            }
            if (fileId === undefined || fileId === null || Number(fileId) === view.card.file_id) load(view);
        });
    }

    /** Call fn({view, body, tbody, rows}) after each page of any table is drawn. */
    function onRows(fn) {
        if (typeof fn === 'function') rowHooks.push(fn);
    }

    root.SparkTables = {
        ...logic,
        appendCard,
        mount,
        redraw,
        onRows,
        _views: views,
    };
}(typeof window !== 'undefined' ? window : globalThis));
