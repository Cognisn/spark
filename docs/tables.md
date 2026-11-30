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

There are no link cells: nothing in a table is clickable, and a web address in a cell shows as plain text. Columns can be hidden, for ids that later versions use: a hidden column is never shown and never sent to your browser, and it is left out of downloads unless you choose to include it.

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

Past the row or column limit the table is refused rather than cut short, and the assistant is told to filter or summarise first.

## Access

A table is a file of its conversation in its creator's file area (kind `table`) and counts towards their storage quota. Everyone who can read the conversation (its owner, its contributors and its viewers) can page, sort, filter and download it; anyone else gets "not found". A table made outside a conversation is its creator's alone. Tables are listed in the artefacts panel under Generated or retrieved.

## For developers

- The tool is `create_table` (`spark.tools.tables`), in the documents category. Its definition's vocabulary and limits are data: `spark.tables.schema.describe()`.
- `GET /tables/api/<file id>/page?page&size&sort&dir&filters` answers `{file_id, title, caption, columns: [{key, name, type, format}], hidden_columns, total, matched, page, size, pages, sort, filters, rows: [{row, cells}]}`, where `row` is the row's index in the stored snapshot and `filters` is a JSON object of a column key to its filter (`contains`, `min` and `max`, `from` and `to`, `is`, `includes`).
- `GET /tables/api/<file id>/export?format=csv|xlsx&view=current|all&hidden=0|1` takes the same query for the current view.
- The page draws tables with `static/js/tables.js` (`SparkTables`): `appendCard(card)` draws a card in the message, `mount(card, {inPane})` gives a view of a table, `onRows(fn)` is called after each page is drawn, and `redraw(fileId)` asks every view of a table for its current page again.
