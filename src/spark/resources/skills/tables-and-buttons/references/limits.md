# Limits

Past a row or column limit the table is refused rather than cut short: filter or summarise first, leave out columns that are not needed, or make the table in parts. Text cells are cut to the cell limit, and tags past the tag limit are left out.

| Limit | Value |
|---|---|
| Rows | 5,000 |
| Columns, hidden ones included | 30 |
| Column name | 80 characters |
| Text cell | 1,000 characters |
| Tags in a cell | 20 |
| Tag | 60 characters |
| Caption | 500 characters |
| Unit (number format) | 12 characters |
| Decimals (number format) | 0 to 6 |
| Field path | 8 segments, each at most 100 characters |
| Rows a page | 50 (the viewer may ask for up to 200) |
| Stored table | 8,388,608 bytes (8 MB) |
| Rows in a table with buttons | 500 |
| Buttons in a cell | 12 |
| Buttons in a table, in all | 3,000 |
| Table buttons (over several rows) | 6 |
| Rows one table button acts on | 500 |

Buttons under a reply: at most 12 action buttons, at most 10 reply options, labels at most 40 characters.

## Working within them

- Ask a search tool for fewer items rather than a table of thousands the user cannot review.
- A table with buttons has at most 500 rows, and 12 buttons a cell: with two toggles and an Open button, that is three buttons a row and 1,500 in all, well inside 3,000.
- A data file for `file` can be up to 20 MB.
