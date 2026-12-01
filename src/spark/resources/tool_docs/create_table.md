# create_table

Show tabular results as a SPARK table in the conversation, and keep it as an artefact.

## Purpose

Shows rows of results as a table the whole conversation can see: for example "list the documents about xyz", filled straight from a search result. You describe the table with a SPARK table definition; SPARK checks it, fills the rows itself and draws it. Never write HTML, Markdown tables or JavaScript for it: the definition is a closed vocabulary, and anything outside it is refused with a message saying what to change.

The table is drawn in the message at a fixed height, a page of rows at a time. Every column can be sorted (click its heading) and filtered (the row under the headings). Its toolbar opens it full size in the preview pane and downloads it as CSV or Excel, either the current view (filtered and sorted) or all rows. It is kept as a file of the conversation in your file area (its columns and a snapshot of its rows) and counts towards your storage quota.

## Parameters

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| title | string | Yes | A short, specific title such as "Documents about the merger" (no file extension, at most 120 characters). It names the table and its downloads |
| definition | object | Yes | The table definition (below) |
| caption | string | No | One or two sentences shown under the table (at most 500 characters) |

## The definition

| Field | Required | Description |
|-------|----------|-------------|
| columns | Yes | The columns, in order: each `{"name", "type", "format", "hidden"}`, and for a buttons column `{"buttons", "export", "tags_column"}` |
| rows | One of these three | Inline rows: a list of rows, each a list of cells in column order |
| file | | A CSV or Excel file of this conversation: `{"file_id": 12, "sheet": "Data", "fields": {"Score": "Mark"}}` |
| table_buttons | No | Up to 6 action buttons over several rows: `{"kind": "action", "label", "call", "targets", "scopes"}`; `targets` names the argument whose value is `{"$column": "<name>"}`, filled with that column's values from the rows chosen; `scopes` is any of `selected`, `view`, `all` |
| tool_result | | An earlier tool result of this conversation: `{"tool_use_id": "toolu_...", "items": "results", "fields": {"Title": "title"}}` |

### Columns

| Field | Required | Description |
|-------|----------|-------------|
| name | Yes | The heading, plain text, at most 80 characters, different from every other column's |
| type | Yes | `text`, `number`, `date`, `datetime`, `boolean`, `tags` or `buttons` (below) |
| format | No | The format keys the type takes (below) |
| buttons | buttons columns | Button definitions as `add_buttons` takes them (`action`, `toggle`, `open`), at most 12 a cell; an argument `{"$column": "<name>"}` takes the value of that column in the row, hidden columns included |
| export | No | buttons columns: `omit` (default) leaves the column out of downloads; `state` writes the labels of its toggles that are on |
| tags_column | No | buttons columns: a shown `tags` column that shows the list the toggles read, refreshed after each click |
| hidden | No | `true` keeps the column out of sight (for ids): never shown, left out of downloads unless the person chooses to include it. At least one column must be shown |

### Cell types

| Type | Cells | Format keys |
|------|-------|-------------|
| text | Plain text, one line, at most 1,000 characters (longer text is cut). No HTML or Markdown: markup shows as typed | none |
| number | A number, or numeric text (`"1,234"` reads as 1234) | `decimals` (0 to 6), `unit` (such as `"%"` or `"kg"`, at most 12 characters), `unit_before` (`true` for `"$"`), `thousands` (`false` for no separators) |
| date | A calendar date, `YYYY-MM-DD` (a date and time gives its date) | `style`: `short`, `medium` (default) or `long` |
| datetime | A moment, ISO 8601 such as `2026-11-30T09:15:00Z`; without an offset it is taken as UTC. Shown in each viewer's own time zone | `style`: `short`, `medium` (default) or `long` |
| boolean | Yes or no: `true`, `false`, `"yes"`, `"no"`, `1`, `0` | none |
| tags | A list of short labels, shown as chips and filtered by tag: `["urgent", "legal"]`, or text separated by commas or semicolons. At most 20 a cell, 60 characters each | none |

There are no link cells and no HTML cells: nothing in a table is clickable, and a web address in a cell shows as plain text. A value that cannot be read as its column's type is left empty, and the result tells you how many in each column. A `buttons` column gives each row its own buttons (see Buttons below); nothing else in a table is clickable.

### Buttons

A buttons column puts buttons in every row, and `table_buttons` act on the rows the user chooses. Buttons run read and write tools only, never destructive ones, and each is checked when the table is made and again at every click. A table with buttons holds at most 500 rows, and a write over more than one row asks the user to confirm the count. The `tags` column named by `tags_column` shows a document's tags as they are now. See the `tables-and-buttons` skill for toggles, the list toggle, open buttons and a worked review and coding table.

### Rows inline

`rows` is a list of rows; each row is a list with one cell per column, in column order. A cell is text, a number, `true`, `false` or `null` (a list of text in a tags column).

### Rows from a file

`file_id` is a CSV or Excel (.xlsx) file in this conversation, or one of your own from `list_my_files`. `sheet` names an Excel sheet (default: the first). The first row of the file holds the headings. Each column takes the heading of its own name, or the heading `fields` names for it (`{"column name": "heading"}`).

### Rows from an earlier tool result

SPARK reads the values from the stored result itself, so you never retype them and the ids in the table are exactly what the tool returned.

- Name the result by `tool_use_id` (the id of the earlier tool call), or by `tool` (the tool's name: its latest result in this conversation). Only results of this conversation can be used. A result of the same step as `create_table` is not kept yet: call the tool first, then create the table in a later step.
- `items` is the field path to the list of items in the result, such as `"results"` or `"data.documents"`. Leave it out when the result is itself a list.
- `fields` maps each column to the field path of its value in an item: `{"Title": "title", "Author": "metadata.author", "First tag": "tags.0"}`. A column without a field takes the key of its own name.
- A field path names keys separated by dots, and list positions as numbers counted from 0. No wildcards, filters or expressions.
- The result must be JSON. A result that was an error, that SPARK's security check withheld, or that was cut short because it passed the tool result limit cannot fill a table: ask the tool for fewer items or a smaller page, or give the rows inline. A field path that matches nothing in any item is refused, naming the fields of the first item.

## Limits

| Limit | Value |
|-------|-------|
| Rows | 5,000 |
| Columns (hidden ones included) | 30 |
| Column name | 80 characters |
| Text cell | 1,000 characters (longer text is cut) |
| Tags | 20 a cell, 60 characters each |
| Caption | 500 characters |
| Stored table | 8 MB |
| A data file | 20 MB |

Past the row or column limit the table is refused rather than cut short: filter or summarise first, or leave out columns that are not needed.

## Return Value

A sentence naming the table, the file id it is kept as and its rows and columns, a note for each column that lost values, then a line beginning `[spark-preview]` that the chat page draws as the table. A definition SPARK cannot draw is refused with the reason, for example `Column 2 (Score): type is one of: text, number, ...`.

## Examples

### Inline rows
```json
{
  "title": "Release checklist",
  "definition": {
    "columns": [
      {"name": "Step", "type": "text"},
      {"name": "Done", "type": "boolean"},
      {"name": "Due", "type": "date", "format": {"style": "long"}},
      {"name": "Effort", "type": "number", "format": {"decimals": 1, "unit": "h"}}
    ],
    "rows": [["Stamp", false, "2026-12-03", 0.5], ["Notes", true, "2026-12-02", 2]]
  },
  "caption": "Two steps left before the release."
}
```

### Documents from an earlier search result
```json
{
  "title": "Documents about the merger",
  "definition": {
    "columns": [
      {"name": "Title", "type": "text"},
      {"name": "Date", "type": "date"},
      {"name": "Score", "type": "number", "format": {"decimals": 2}},
      {"name": "Tags", "type": "tags"},
      {"name": "Document id", "type": "text", "hidden": true}
    ],
    "tool_result": {
      "tool_use_id": "toolu_01AbCd",
      "items": "results",
      "fields": {"Title": "title", "Date": "metadata.date", "Score": "score",
                 "Tags": "tags", "Document id": "document_id"}
    }
  }
}
```

### An attached spreadsheet
```json
{
  "title": "Staff list",
  "definition": {
    "columns": [{"name": "Name", "type": "text"}, {"name": "Started", "type": "date"}],
    "file": {"file_id": 12, "sheet": "Staff", "fields": {"Started": "Start date"}}
  }
}
```

## Best Practices

- Use a table when the person will look things up, sort or filter; for a trend or comparison use `create_chart`.
- Fill rows from the tool result rather than retyping them: it is exact and costs no tokens.
- Put ids in hidden columns, and give columns short headings.
- Give a title that says what the rows are, and a caption with the one thing to notice.

## Related Tools

- `create_chart` - Draw a chart from data
- `list_my_files` - Find a file's id
- `show_document` - Show a table again in the preview pane by its file id
