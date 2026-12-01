# Cell types and columns

A table definition holds `columns` and exactly one source of rows: `rows`, `file` or `tool_result`. Optional `table_buttons` add buttons over several rows.

Each column is an object with these fields:

| Field | Required | Meaning |
|---|---|---|
| `name` | Yes | The heading: plain text, different from every other column's |
| `type` | Yes | One of the seven cell types below |
| `format` | No | The format keys the type takes (none for `text`, `boolean`, `tags` and `buttons`) |
| `hidden` | No | `true` keeps the column out of sight and out of downloads (for ids) |
| `buttons` | `buttons` columns | The button definitions of each row |
| `export` | `buttons` columns | `omit` (the default) or `state` |
| `tags_column` | `buttons` columns | A shown `tags` column the toggles refresh |

A value that cannot be read as its column's type is left empty, and SPARK tells you how many in each column. There are no link cells and no HTML cells: a web address in a cell shows as plain text.

### `text`

Plain text, one line. No HTML or Markdown: markup shows as typed. Takes no format.

```json
{
  "title": "Supplier contacts",
  "definition": {
    "columns": [{"name": "Supplier", "type": "text"}, {"name": "Contact", "type": "text"}],
    "rows": [["Example Freight", "ops@example.com"], ["Example Timber", "sales@example.org"]]
  }
}
```

### `number`

A number, or numeric text such as `"1,234"`. Format keys: `decimals` (0 to 6), `unit` (such as `"%"` or `"kg"`), `unit_before` (`true` puts the unit first, as for a currency symbol) and `thousands` (`false` for no separators).

```json
{
  "title": "Invoice totals",
  "definition": {
    "columns": [
      {"name": "Invoice", "type": "text"},
      {"name": "Total", "type": "number", "format": {"decimals": 2, "unit": "$", "unit_before": true}},
      {"name": "Share", "type": "number", "format": {"decimals": 1, "unit": "%"}},
      {"name": "Reference", "type": "number", "format": {"thousands": false}}
    ],
    "rows": [["INV-001", 1250.5, 41.7, 20260001], ["INV-002", 1749.5, 58.3, 20260002]]
  }
}
```

### `date`

A calendar date, `YYYY-MM-DD` (a date and time gives its date). Format key `style`: `short`, `medium` (the default) or `long`. Shown in each viewer's locale.

```json
{
  "title": "Filing deadlines",
  "definition": {
    "columns": [
      {"name": "Matter", "type": "text"},
      {"name": "Due", "type": "date", "format": {"style": "long"}}
    ],
    "rows": [["Example Pty Ltd v Sample Co", "2026-12-18"], ["Sample Co review", "2027-01-15"]]
  }
}
```

### `datetime`

A moment in ISO 8601, such as `2026-12-01T09:15:00Z`. Without an offset it is taken as UTC. Shown in each viewer's own time zone. Format key `style`: `short`, `medium` or `long`.

```json
{
  "title": "Document sent times",
  "definition": {
    "columns": [
      {"name": "Document", "type": "text"},
      {"name": "Sent", "type": "datetime", "format": {"style": "short"}}
    ],
    "rows": [["Board minutes", "2026-11-30T09:15:00Z"], ["Draft agreement", "2026-12-01T14:40:00+10:00"]]
  }
}
```

### `boolean`

Yes or no: `true`, `false`, `"yes"`, `"no"`, `1` or `0`. Takes no format.

```json
{
  "title": "Release checklist",
  "definition": {
    "columns": [{"name": "Step", "type": "text"}, {"name": "Done", "type": "boolean"}],
    "rows": [["Write notes", true], ["Stamp the build", false]]
  }
}
```

### `tags`

A list of short labels shown as chips and filtered by tag: `["urgent", "legal"]`, or text separated by commas or semicolons. Takes no format.

```json
{
  "title": "Documents and their tags",
  "definition": {
    "columns": [{"name": "Document", "type": "text"}, {"name": "Tags", "type": "tags"}],
    "rows": [["Supply agreement", ["relevant", "contract"]], ["Lunch menu", []]]
  }
}
```

### `buttons`

Buttons that act on the row. A buttons column holds no data (its cell is `null` in inline rows), is always shown and takes no format. Its `buttons` are `add_buttons` definitions (`action`, `toggle` and `open`), with `{"$column": "<name>"}` for the row's values. Give `export` and `tags_column` where they help. See `buttons.md`.

```json
{
  "title": "Documents to open",
  "definition": {
    "columns": [
      {"name": "Title", "type": "text"},
      {"name": "Document id", "type": "text", "hidden": true},
      {"name": "Actions", "type": "buttons", "buttons": [
        {"kind": "open", "label": "Open PDF",
         "call": {"tool": "get_document_binary", "arguments": {"document_id": {"$column": "Document id"}}},
         "link_path": ["url"]}
      ]}
    ],
    "rows": [["Supply agreement", "doc-101", null], ["Board minutes", "doc-102", null]]
  }
}
```

## Formatting rules of thumb

- Give columns short headings, and put units in `unit` rather than in the heading or the cells.
- Use `number` for anything the user may sort or filter by size, and `date` or `datetime` for anything by time; never leave them as `text`.
- Put every id a button or a later step needs in a `hidden` column, so it is exact and out of the way.
- `date` and `datetime` take the same `style` values: `short`, `medium` and `long`.
