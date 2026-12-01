# Where the rows come from

Give exactly one of `rows`, `file` or `tool_result`. The rows are read once, when the table is made, and kept with it: the table does not change if the source changes later.

## `rows`: inline

A list of rows, each a list with one cell per column in column order. A cell is text, a number, `true`, `false` or `null` (a list of text for a `tags` cell, `null` for a `buttons` cell). Use it only for rows you worked out yourself.

## `file`: a CSV or Excel file of the conversation

`file` is `{"file_id", "sheet", "fields"}`: `file_id` is a file of this conversation or one of the user's own (find it with `list_my_files`), `sheet` names an Excel sheet (the first by default) and `fields` maps a column name to the file's heading. The first row of the file holds the headings; a column without a field takes the heading of its own name. Never retype a file's rows: name the file.

```json
{
  "title": "Staff list",
  "definition": {
    "columns": [
      {"name": "Name", "type": "text"},
      {"name": "Started", "type": "date"}
    ],
    "file": {"file_id": 12, "sheet": "Staff", "fields": {"Started": "Start date"}}
  }
}
```

## `tool_result`: an earlier tool result of this conversation

This is the usual source for lists of documents or search hits. SPARK reads the stored result itself, so you spend no tokens retyping it and the ids are exactly what the tool returned.

`tool_result` is `{"tool_use_id" or "tool", "items", "fields"}`:

- Name the result by `tool_use_id` (the id of the earlier call), or by `tool`, the name of a tool called earlier (its latest result in this conversation).
- `items` is the path to the list of items in the result, such as `"results"` or `"data.documents"`. Leave it out (or empty) when the result is itself the list.
- `fields` maps each column name to the path of its value in an item (the field mapping). A column without a field takes the key of its own name.
- The result must be JSON. A result that was an error, that SPARK's security check withheld, or that was cut short at the tool result limit cannot fill a table: ask the tool for fewer items or a smaller page, or give the rows inline. A path that matches nothing is refused, naming the fields of the first item.
- Only results of this conversation can be used.

A path names keys separated by dots, and list positions as numbers counted from 0 (`title`, `metadata.author`, `authors.0.name`). No wildcards, filters or expressions. A path has at most 8 segments of at most 100 characters.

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
  },
  "caption": "Ranked by relevance to the merger."
}
```

The same table by tool name, when the search was the latest call of that tool:

```json
{
  "title": "Documents about the merger",
  "definition": {
    "columns": [
      {"name": "Title", "type": "text"},
      {"name": "First tag", "type": "text"}
    ],
    "tool_result": {"tool": "search_documents", "items": "results",
                    "fields": {"Title": "title", "First tag": "tags.0"}}
  }
}
```

## Choosing

| Situation | Source |
|---|---|
| You just called a search or list tool | `tool_result` |
| The user attached or named a spreadsheet or CSV | `file` |
| Fewer than a few dozen rows you composed yourself | `rows` |
