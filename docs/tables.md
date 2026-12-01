# Tables

Ask the assistant to list things, such as "list the documents about the merger", and it can show the rows as a SPARK table in the conversation: every column can be sorted and filtered, and the table can be opened full size and downloaded as CSV or Excel. Each table is kept as an artefact of the conversation, with a title, and every member of a shared conversation sees it.

## What the assistant can show

The assistant describes a table with a SPARK table definition and the `create_table` tool. It never writes HTML or code for it: SPARK checks the definition, fills the rows itself and draws the table, so nothing the assistant writes runs in your browser.

### Where the rows come from

- **Written into the definition**, for rows the assistant has worked out itself.
- **A CSV or Excel (.xlsx) file in the conversation**, such as a spreadsheet you attached, or one of your own files by its id. A file someone else keeps outside the conversation cannot be used: SPARK answers as if it did not exist.
- **An earlier tool result in the same conversation**, such as a search through an MCP server. The assistant names the result and says which field of each item goes in which column; SPARK reads the stored result and fills the rows itself, so the values (and any ids) are exactly what the tool returned and no tokens are spent retyping them. Only results of the same conversation can be used, and only by someone who can read it. A result that was an error, that SPARK's security check withheld, or that was cut short because it passed the tool result limit cannot fill a table; the assistant is told to ask the tool for fewer items, or to give the rows itself.

The rows are read once, when the table is made, and kept with it: the table does not change if the file or the source changes later.

### Cell types

| Type | Shows |
|------|-------|
| Text | Plain text. Markup such as HTML or Markdown shows exactly as typed, never as formatting |
| Number | A number, with the decimals, unit and thousands separators the assistant chose |
| Date | A calendar date, in your locale |
| Date and time | A moment, shown in your own time zone |
| Yes or no | Yes or No |
| Tags | Short labels shown as chips |
| Buttons | The row's own buttons (see [Buttons in rows](#buttons-in-rows)) |

There are no link cells: no text in a table is clickable, and a web address in a cell shows as plain text. Columns can be hidden, for ids such as a document's id: a hidden column is never shown as a column and never sent to your browser as one, and it is left out of downloads unless you choose to include it. A button that acts on a row names the item it acts on when you hover over it, so a hidden id a button uses can appear there.

A value that cannot be read as its column's type (a word in a number column, for example) is left empty, and the assistant is told how many in each column.

## Sort, filter and pages

The table shows 50 rows at a time, at a fixed height in the message (scroll inside it) or full size in the preview pane. The rows stay on the server: each page, sort and filter is worked out by SPARK over every row and only the rows on screen are sent.

- **Sort:** choose a column's heading to sort by it, ascending; again for descending; again to return to the original order. Empty cells always come last.
- **Filter:** the row under the headings filters each column. Text: rows containing the words (any case). Number: at least and at most. Date and date and time: from and to (whole days, in your time zone). Yes or no: any, yes or no. Tags: rows with that tag. Filters on several columns all apply; a filtered column leaves out empty cells.
- **Pages:** the arrows under the table move between pages; the line beside them says which rows are shown and how many the filters left.

Everything is reachable by keyboard: Tab moves to each heading, filter and button (Enter or Space sorts), the arrow keys move along the toolbar, and the rows scroll with the arrow keys once the table area has focus.

## The toolbar

| Action | Does |
|--------|------|
| Open in preview | Opens the table full size in the preview pane beside the conversation (a full-screen overlay at phone width) |
| Download CSV | The rows as CSV (UTF-8, opens in Excel) |
| Download Excel | The rows as an Excel workbook |
| Rows to download | The current view (with the filters and sort, every page) or all rows |
| Include hidden columns | Adds the hidden columns to the download (shown only when the table has some) |

Downloads are named from the table's title. Headings carry the unit (`Score (%)`), and date and time columns are in UTC (`Seen (UTC)`). No cell is ever a spreadsheet formula: in CSV a text cell starting with `=`, `+`, `-` or `@` is written after an apostrophe, and in Excel every text cell is written as text. In server mode each download is recorded in the audit log.

## Buttons in rows

A table can give each row its own buttons, so you can work through the rows without typing further prompts. The common case is coding documents: ask the assistant to "list the supplier documents so I can code them as relevant or privileged", and each row gets **Open PDF** (or **Open**, for the native file) and one toggle per tag.

- **Open** fetches the row's document and opens it in the preview pane, where it is kept under Generated or retrieved.
- **A toggle** shows whether the row's document carries the tag and turns it on or off. When the table names a tags column for the toggles, that column shows the document's tags as they are now, and changes with each click.
- **An action** runs one call for that row.

These are the same buttons the assistant can put under a reply ([Buttons in replies](buttons.md)): each is checked when the table is made and kept on the server, a click sends only the button's id, and the server runs the saved call as the person who clicked. The buttons stay with their own row when you sort, filter or move between pages. A buttons column cannot be sorted or filtered.

Toggle states are read for the rows on screen only: when a page is drawn, after a sort, filter or page change, and for a row again after each click on it. A reading is kept for 15 seconds. When a click fails, the button says why and the row shows the state as it is.

The arrow keys move between the buttons of the table: left and right along a row, up and down to the same button of the row above or below. Tab, Enter and Space work as for any button, and hovering over a button, or moving to it with the keyboard, shows what it does: the tool, the item and the change.

### Acting on several rows

A table can also have buttons that act on several rows at once, such as **Tag as reviewed**. Tick the rows in the first column (the box in the heading ticks every row on the page), or choose the current view (the filters and sort, every page) or all rows, then press the button. The choice shows how many rows each covers. A button that changes more than one item asks once, with the count ("This changes 12 items"), before anything changes. A button acts on at most 500 rows at once.

### Who can use the buttons

Each person clicks as themselves, with their own tools and permissions, and buttons never lock. The conversation's owner and Contributors can use every button; Read-only members can use read buttons (such as Open) and see the toggles' states, and the other buttons show as disabled with the reason. Anyone who cannot read the conversation cannot see the table or use its buttons, and a member removed from the conversation is refused at once.

### Downloads

Downloads leave a buttons column out. When the table asks for it, the column is written instead as the labels of its toggles that are on for the person downloading (for example `Relevant; Privileged`).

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
| Rows a page | 50 (the page may ask for up to 200) |
| Rows in a table with buttons | 500 |
| Buttons in a cell | 12 |
| Buttons in a table | 3,000 |
| Buttons acting on several rows | 6 a table, at most 500 rows at once |

Past the row or column limit the table is refused rather than cut short, and the assistant is told to filter or summarise first.

## Access

A table is a file of its conversation in its creator's file area (kind `table`) and counts towards their storage quota. Everyone who can read the conversation (its owner, its contributors and its viewers) can page, sort, filter and download it; anyone else gets "not found". A table made outside a conversation is its creator's alone. Tables are listed in the artefacts panel under Generated or retrieved.

## For developers

- The tool is `create_table` (`spark.tools.tables`), in the documents category. Its definition's vocabulary and limits are data: `spark.tables.schema.describe()`.
- `GET /tables/api/<file id>/page?page&size&sort&dir&filters` answers `{file_id, title, caption, columns: [{key, name, type, format}], hidden_columns, total, matched, page, size, pages, sort, filters, rows: [{row, cells}]}`, where `row` is the row's index in the stored snapshot and `filters` is a JSON object of a column key to its filter (`contains`, `min` and `max`, `from` and `to`, `is`, `includes`).
- `GET /tables/api/<file id>/export?format=csv|xlsx&view=current|all&hidden=0|1` takes the same query for the current view. A buttons column is left out, or written as the labels of its toggles that are on when its `export` is `state`.
- A buttons column (`type: buttons`) holds `buttons`, a list of `add_buttons` definitions whose arguments take the row's values with `{"$column": "<name>"}` (hidden columns included), with an optional `export` (`omit` or `state`) and `tags_column` (a shown tags column the toggles refresh). `table_buttons` are action buttons over several rows: the argument named by `targets` is `{"$column": "<name>"}` and is filled with that column's values from the rows chosen, and `scopes` lists any of `selected`, `view` and `all`. `create_table` checks them through the buttons validator with the sender's tools (`spark.tables.buttons.plan`, reached through the tool configuration key `spark.tables.buttons.TOOLS_KEY`), and keeps one button set in the conversation with one saved button per row and button (`spark.buttons.store.create_set`). The stored table keeps the set's id and each row's button ids, never a call.
- In a page, a buttons cell is the row's buttons as the viewer sees them (`id`, `kind`, `label`, `class`, `count`, `enabled`, `reason`, `detail`), and `table_buttons` lists the table-level buttons (`index`, `label`, `class`, `scopes`, `enabled`, `reason`, `detail`, `counts`).
- `GET /tables/api/<file id>/rows?rows=3,7&fresh=0|1` answers the toggle states of those rows' buttons for the viewer, and the tags column each buttons column refreshes: `{file_id, rows: [{row, states: {button id: on|off|unknown}, tags: {column key: [tags]}}]}`. A row id is the row's position in the table's snapshot; one outside it answers 400. At most 200 rows, or 10 with `fresh=1`. Toggles whose state read is the same call share one read.
- `POST /tables/api/<file id>/bulk` with `{button, scope: selected|view|all, rows, query}` runs a table-level button over the rows chosen, checked again for the person clicking. A write over more than one item answers `{status: confirm, confirmation: {token, count}, count, button}`; confirm with `POST /buttons/api/<button>/click` and `{"confirmation": token}`.
- Clicks on a row's buttons go to `POST /buttons/api/<button id>/click` with `{}`, exactly as buttons in replies.
- `SparkTables.mount` draws buttons cells with `SparkButtons.draw(cell, view, {refresh: false, onDone})`, reads the states of the rows on screen and shows them with `SparkButtons.apply(states)`.
- The page draws tables with `static/js/tables.js` (`SparkTables`): `appendCard(card)` draws a card in the message, `mount(card, {inPane})` gives a view of a table, `onRows(fn)` is called after each page is drawn, and `redraw(fileId)` asks every view of a table for its current page again.
