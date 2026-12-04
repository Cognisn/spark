# Titles for documents

The document tools make files the user can open and download, and each one is an artefact of the conversation, listed in the conversation panel by its title. A chart, a diagram and a document are named the same way.

## The tools

| Tool | Makes | Top-level parameters |
|---|---|---|
| `create_word` | a Word document (.docx) | `path`, `title`, `content`, `author`, `template`, `fields` |
| `create_excel` | an Excel workbook (.xlsx) | `path`, `title`, `sheets`, `author` |
| `create_powerpoint` | a PowerPoint presentation (.pptx) | `path`, `title`, `slides`, `author`, `template` |
| `create_pdf` | a PDF document (.pdf) | `path`, `title`, `content`, `author`, `page_size` |

Each tool's own documentation (`get_tool_documentation`) holds the full formatting guide for `content`, `sheets` and `slides`. This page covers only what is shared.

## The title

- `title` is required on every one of these tools. A missing or blank title is refused before anything is written.
- Make it short and specific, such as "Quarterly sales review" or "Onboarding checklist": no file extension, and never "Untitled", "Document" or "New file".
- The title is a name for people, not a path. The file's name comes from `path`.
- `author` is optional metadata and is not shown as the title.

## Charts and diagrams in documents

`create_word`, `create_powerpoint` and `create_pdf` place charts and diagrams as pictures. SPARK draws them on the server exactly as the conversation draws them, then places them with a caption.

- In `create_word` and `create_pdf`, add a block to `content` with `type` `chart` or `diagram`. In `create_powerpoint`, give a slide the `layout` `chart` or `diagram` with its `title`: the picture is sized to fit under the title.
- Name one you already made with `artefact`: its file id (`12`) or its exact title. It must be a chart or diagram of this conversation or one of the user's own files.
- Or give it inline: `definition` (a whole `create_chart` definition) for a chart, `source` (Mermaid text, as for `create_diagram`) for a diagram. Inline charts are checked exactly as `create_chart` checks them, and are not kept as artefacts of their own.
- `caption` is placed under the picture. A chart or diagram named by `artefact` takes its own caption, or else its title, unless you give one; give `""` for none. The picture itself has no title.
- `width_inches` (in `create_pdf`, `width`) sets the width: 6 inches by default on a page (6.5 at most), 9 on a slide. A small diagram is never enlarged past its natural size. `alignment` is `left`, `center` (the default) or `right`.
- When the user asks for a report with a chart, make the chart with `create_chart` first when they will want it in the conversation too, then name it by `artefact`; otherwise give the `definition` inline.
- If a chart or diagram cannot be found or drawn, no document is made and the answer says which block failed and why. Fix that block and call the tool again.

```json
{"type": "chart", "artefact": "Monthly sign-ups, 2026", "caption": "Figure 1. Sign-ups by month", "width_inches": 6}
```

## Tables in documents

A `table` block (a `table` slide in `create_powerpoint`) takes `rows`, a list of rows of cells. The first row is the header unless `header_row` is false: it is shaded, bold, and in Word repeated at the top of each page.

- A cell is text, a number, or an object `{"text": ..., "bold": true, "italic": true, "shading": "#FFF2CC", "align": "right", "colspan": 2, "rowspan": 2}`. Spans work as in HTML: leave out the cells a span covers.
- `column_formats`, one per column: `text`, `integer`, `decimal`, `percent` or `currency`, with places as `decimal:1` or `currency:0`. Give numbers, not formatted text: `1234.5` in a `currency` column shows `$1,234.50` (`currency_symbol` changes the `$`). `percent` adds % to the number given: give `12.5` for 12.5%.
- `column_alignment`, one per column: `left`, `center` or `right`. Formatted number columns are right-aligned unless you say otherwise.
- `column_widths`, in inches, from the first column; the rest share what is left.
- `banded` (default true) shades alternate rows; `borders` is `all` (the default), `horizontal`, `outer` or `none`; `header_colour` sets the header's background (default `#4472C4`).
- `caption` goes above a table in Word and PDF, and under it on a slide.

```json
{"type": "table", "caption": "Table 1. Sales by region", "column_formats": ["text", "integer", "currency", "percent"], "rows": [["Region", "Units", "Revenue", "Share"], ["North", 1234, 98765.4, 41.2], [{"text": "Total", "bold": true}, 1234, 98765.4, 100]]}
```

When the user wants the figures to work with in a spreadsheet, put the rows in `create_excel` instead.

## Templates from a skill

A skill may carry a Word or PowerPoint template so its reports look like the user's organisation's. Use one only when a skill you loaded says to, and name it exactly as the skill does: `template: {"skill": "<skill name>", "file": "<path in the skill>"}` on `create_word` or `create_powerpoint`.

- The document takes the template's styles, theme, page setup, headers and footers (and in PowerPoint its masters and layouts). Leave colours and font sizes to the template.
- In Word, a block's `style` names one of the template's styles, and `fields` fills the places the template marks (content controls and bookmarks), such as the client's name and the date.
- In PowerPoint, a slide's `layout_name` picks one of the template's layouts and `placeholders` fills its placeholders by name.
- When a template is refused (not found, a style, field, layout or placeholder it lacks, or macros, embedded objects or links to outside files), no document is made and the answer says why: fix the call, or tell the user what to change in the template.
