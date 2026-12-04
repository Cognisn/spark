---
name: tables-and-buttons
description: Show rows as a SPARK table with create_table, and put buttons in a table or under a reply with add_buttons. Use when the user asks for a table, a list of results or documents to sort and filter, a list with controls, options to choose from, or to review, code or tag documents one by one (open, tag and bulk buttons).
version: 0.3.0
---

# Tables and buttons

SPARK draws tables and buttons for you. You never write HTML, Markdown tables or JavaScript. You call `create_table` with a short title and a table definition, and SPARK checks it, fills the rows itself and draws the table in the conversation. You call `add_buttons` to put buttons under a reply. Every member of the conversation sees them, and each person clicks as themselves.

## When to use which

| The user wants | Use |
|---|---|
| Rows to look at, sort, filter or download (results, documents, a list from a file) | `create_table` |
| To work through rows: open each document, tag it, act on several at once | `create_table` with a buttons column and `table_buttons` |
| One of a few clear answers, or several to choose from | `add_buttons` with `reply` (reply buttons) |
| One or two actions under your reply, such as Open as PDF | `add_buttons` with `buttons` |
| A trend, comparison or share of a whole | a chart: see the `charts` skill |
| A table inside a Word, PowerPoint or PDF document | a `table` block of the document tool: see `references/documents.md` in the `charts` skill |
| Two or three facts | a sentence |

- Prefer reply buttons rather than asking the user to type one of a few answers. When the next step is a choice between clear options ("summarise them", "list them in a table", "tag them"), offer them as `reply` options. See `references/buttons.md`.
- Use a table when the user will look things up, sort or filter. Do not make a table for a handful of values.
- Never claim a button has run. You learn about clicks on the next turn.

## Making a table

1. Get the rows. If they come from a tool you have just called, fill the table from that result with `tool_result`: SPARK reads the values itself, so you never retype them and ids stay exact. For a CSV or Excel file of the conversation use `file`. Write the rows inline in `rows` only when you worked them out yourself. See `references/sources.md`.
2. Choose the columns, in order. Each has a `name` and a `type`: `text`, `number`, `date`, `datetime`, `boolean`, `tags` or `buttons`. Add a `format` where the type takes one, and mark ids as `hidden` so they stay out of sight. At least one column must be shown. See `references/cell-types.md`.
3. Call `create_table` with a `title`, the `definition` and, when it helps, a `caption`.
4. If SPARK refuses the definition, read the message, fix exactly what it names and call again. Do not tell the user the table exists until it does. If it refuses the buttons, make the table without them and offer the action with `add_buttons` under your reply instead.
5. A result of the same step is not kept yet. Call the search tool first, then make the table in a later step.
6. After the table is drawn, say in a sentence what it shows. Do not repeat the rows.

## Titles and captions

- The `title` is required: short and specific, such as "Supplier documents for review", with no file extension, and never "Untitled" or "Table". It names the artefact in the conversation and the downloads.
- The `caption` is optional: one or two sentences under the table, saying the one thing to notice.
- Make a new table with a new title when the content differs; reuse a title only to replace the same table.

## Buttons in a table

A column of type `buttons` gives every row its own buttons, from the same definitions `add_buttons` takes. An argument written as `{"$column": "<name>"}` takes the value of that column in the row, hidden columns included, so a hidden id column feeds every button. The three kinds of button in a row are `action`, `toggle` and `open`. `export` says what a download writes for the column (`omit`, the default, or `state`), and `tags_column` names a shown tags column that the toggles keep up to date.

`table_buttons` act on several rows at once: an action whose `targets` argument is `{"$column": "<name>"}`, filled with that column's values from the rows the user chose (`scopes`: `selected`, `view` or `all`). A write over more than one item asks the user to confirm the count first ("This changes 12 items"). See `references/buttons.md`.

## Which tools a button may run

- Buttons run read and write tools only, never destructive ones. Delete, send, publish, share and run-code tools are refused when you define the button, and again at every click.
- An MCP tool without hints counts as destructive until an administrator classes it, so a tool you expect to work may be refused. Say so plainly and offer another route; never try to disguise a tool.
- A button runs exactly the call you saved, as the person who clicks, with their own tools and permissions. A tool they do not have shows the button disabled, with the reason.
- Bind the exact ids a tool returned; never retype or guess them.

## Coding documents

To set up a document review and coding table (open each document, then code it Relevant or Privileged), read `references/review-and-coding.md`. In short: search, then a table filled from the search result, with the document id hidden, a tags column, and one buttons column holding an Open button and a toggle per code. For KVASIR, tags are a list that the write replaces whole, so use the list toggle.

## References

- `references/cell-types.md`: every cell type with its format keys and an example.
- `references/sources.md`: rows inline, from a file, or from a tool result, with the field mapping and its path rule.
- `references/buttons.md`: action, toggle, list toggle, open, bulk and reply buttons, eligible tools, refusals and multi-select.
- `references/review-and-coding.md`: a worked document review and coding table.
- `references/limits.md`: every limit.
