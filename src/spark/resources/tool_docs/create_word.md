# Tool: create_word

## Purpose

Creates a Microsoft Word (.docx) document with rich formatting. Use for generating reports, letters, documentation, proposals, and any structured text documents.

## Parameters

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| path | string | Yes | Output file path (must end in .docx, within allowed paths) |
| content | array | Yes | Array of content blocks in document order |
| title | string | Yes | A short, specific title such as "Quarterly sales review" (no file extension, at most 120 characters). It names the document in the conversation, is stored with the file and is set as its title metadata |
| author | string | No | Document author metadata |
| template | object | No | Start from a Word template a skill carries: `{"skill": "<skill name>", "file": "<path in the skill>"}`, as the skill's instructions give it. See "Templates" below |
| fields | object | No | With a template: text for the places it marks, by name, such as `{"client": "Wattle Creek Council"}` |

### Content Block Types

Each block in the `content` array must have a `type` field. Available types:

#### heading
| Property | Type | Description |
|----------|------|-------------|
| type | "heading" | Required |
| text | string | Heading text |
| level | integer | 1 (largest) to 4 (smallest). Default: 1 |
| alignment | string | "left", "center", "right", "justify" |

#### paragraph
| Property | Type | Description |
|----------|------|-------------|
| type | "paragraph" | Required |
| text | string | Paragraph text |
| bold | boolean | Bold text |
| italic | boolean | Italic text |
| underline | boolean | Underlined text |
| colour | string | Hex colour e.g. "#FF0000" for red |
| font_size | integer | Font size in points (default ~11) |
| alignment | string | "left", "center", "right", "justify" |

#### table
| Property | Type | Description |
|----------|------|-------------|
| type | "table" | Required |
| rows | array | Array of row arrays e.g. [["H1","H2"],["A","B"]] |
| header_row | boolean | The first row is the header: shaded, bold, and repeated at the top of each page (default: true) |
| column_widths | array | Column widths in inches, from the first column; the rest share what is left |
| column_alignment | array | Per column: "left", "center" or "right". Formatted number columns default to right |
| column_formats | array | Per column: "text", "integer", "decimal", "percent" or "currency", with places as "decimal:1" or "currency:0" (defaults: integer 0, decimal 2, percent 1, currency 2). Give numbers: 1234.5 in a currency column shows $1,234.50. percent adds % to the number given (12.5 shows 12.5%) |
| currency_symbol | string | For currency columns (default: "$") |
| banded | boolean | Shade alternate body rows light grey (default: true) |
| borders | string | "all" (default), "horizontal", "outer" or "none" |
| header_colour | string | Header background hex colour (default: "#4472C4", with white text) |
| caption | string | Caption text, placed above the table in the Caption style |

A cell is text, a number, or an object: `{"text": "Total", "bold": true, "italic": true, "shading": "#FFF2CC", "align": "right", "colspan": 2, "rowspan": 2}`. Spans work as in HTML: leave out the cells a span covers. Short rows are filled out with empty cells. A table that cannot be built (a span past the last row, an unknown format, a colour that is not hex) is refused with the reason, and no document is made.

#### list
| Property | Type | Description |
|----------|------|-------------|
| type | "list" | Required |
| items | array | Array of list item strings |
| ordered | boolean | true = numbered, false = bullets (default) |

#### image
| Property | Type | Description |
|----------|------|-------------|
| type | "image" | Required |
| image_path | string | Path to image file (must be within allowed paths) |
| width_inches | number | Image width in inches (default: 5) |

#### chart and diagram
| Property | Type | Description |
|----------|------|-------------|
| type | "chart" or "diagram" | Required |
| artefact | string or integer | A chart or diagram you made with create_chart or create_diagram: its file id (such as 12) or its exact title. It must be in this conversation or your own files |
| definition | object | chart only, instead of artefact: a whole create_chart definition, checked as create_chart checks it |
| source | string | diagram only, instead of artefact: Mermaid text, checked as create_diagram checks it |
| caption | string | Placed under the picture. Named by artefact, it defaults to the artefact's caption or else its title; "" for none |
| width_inches | number | Width in inches (default 6, at most 6.5). A small diagram is never enlarged past its natural size |
| alignment | string | "left", "center" (default) or "right" |

SPARK draws the chart or diagram on the server as the conversation draws it, without its title, and places the picture. If it cannot be found, is not one you may read, or cannot be drawn, no document is made and the answer names the block and the reason.

#### page_break
| Property | Type | Description |
|----------|------|-------------|
| type | "page_break" | Required. Inserts a page break. |


The answer names the title, where the document was written and its file id (`file 12`), which `show_document` and `read_my_file` take. In personal mode the document is written to the allowed folder and a copy is kept in your files for its id. A missing or blank title is refused before anything is written.

## Templates

A report skill can carry its organisation's template (`.docx` or `.dotx`). When a skill you loaded names one, pass it as `template` exactly as the skill gives it:

- The document starts from the template: its styles, theme, page setup, headers and footers, and any cover page in its body. Your blocks follow.
- Give a heading, paragraph, list or table block a `style` the skill names (such as `"style": "Body Text"`, or a table style for a table). Leave `style` out to use the template's `Normal`, `Heading 1` to `Heading 4`, `List Bullet` and `List Number`. Avoid `colour` and `font_size` with a template: its styles carry the look.
- `fields` fills the places the template marks (content controls by tag or title, and bookmarks), such as the client's name and the date. The skill says which fields there are.
- Only a template from a skill the user has turned on can be used. A template that cannot be used (not found, a style or field it lacks, macros, embedded objects or links to outside files) refuses the document with the reason: fix the call, or tell the user what is wrong with the template.

```json
{
  "tool": "create_word",
  "input": {
    "path": "reports/wattle-creek-findings.docx",
    "title": "Wattle Creek Council findings report",
    "template": {"skill": "bellbird-client-report", "file": "templates/report.dotx"},
    "fields": {"client": "Wattle Creek Council", "report_date": "4 December 2026", "reference": "BA-0042"},
    "content": [
      {"type": "heading", "text": "Summary", "level": 1},
      {"type": "paragraph", "text": "Water quality improved at four of five sites.", "style": "Bellbird Body"},
      {"type": "table", "style": "Bellbird Grid", "rows": [["Site", "Turbidity (NTU)"], ["Creek mouth", 4.2]]}
    ]
  }
}
```

## Examples

### Professional Report

```json
{
  "tool": "create_word",
  "input": {
    "path": "/documents/quarterly_report.docx",
    "title": "Q1 2026 Report",
    "author": "Spark",
    "content": [
      {"type": "heading", "text": "Quarterly Performance Report", "level": 1, "alignment": "center"},
      {"type": "paragraph", "text": "Q1 2026 — Confidential", "alignment": "center", "italic": true, "colour": "#666666"},
      {"type": "heading", "text": "Executive Summary", "level": 2},
      {"type": "paragraph", "text": "Revenue exceeded targets by 15% driven by strong growth in the enterprise segment."},
      {"type": "heading", "text": "Key Metrics", "level": 2},
      {"type": "table", "rows": [
        ["Metric", "Target", "Actual", "Status"],
        ["Revenue", "$1.0M", "$1.15M", "Above"],
        ["Users", "10,000", "12,500", "Above"],
        ["Churn", "< 5%", "3.2%", "On Track"]
      ]},
      {"type": "chart", "artefact": "Monthly revenue, Q1 2026", "caption": "Figure 1. Revenue by month"},
      {"type": "table", "caption": "Table 2. Revenue by region",
       "column_formats": ["text", "integer", "currency", "percent"],
       "rows": [
        ["Region", "Customers", "Revenue", "Share"],
        ["North", 1240, 512000, 44.5],
        ["South", 980, 638000, 55.5],
        [{"text": "Total", "bold": true}, 2220, 1150000, 100]
      ]},
      {"type": "heading", "text": "Priorities for Q2", "level": 2},
      {"type": "list", "items": [
        "Launch enterprise self-service portal",
        "Expand into APAC market",
        "Reduce infrastructure costs by 20%"
      ]},
      {"type": "page_break"},
      {"type": "heading", "text": "Detailed Analysis", "level": 2},
      {"type": "paragraph", "text": "The following sections provide detailed breakdowns by segment..."}
    ]
  }
}
```

### Simple Letter

```json
{
  "tool": "create_word",
  "input": {
    "path": "/documents/letter.docx",
    "content": [
      {"type": "paragraph", "text": "13 April 2026", "alignment": "right"},
      {"type": "paragraph", "text": "Dear Client,"},
      {"type": "paragraph", "text": "Thank you for your enquiry. Please find below our proposal for the project scope discussed."},
      {"type": "paragraph", "text": "The total estimated cost is $25,000.", "bold": true},
      {"type": "paragraph", "text": "Kind regards,"},
      {"type": "paragraph", "text": "Matthew Westwood-Hill", "bold": true}
    ]
  }
}
```

## Best Practices

- Use heading levels consistently (H1 for title, H2 for sections, H3 for subsections)
- Use tables for structured data comparisons; give numbers as numbers with `column_formats` rather than pre-formatted text
- Put a chart or diagram where it supports the text, with a caption that says what to notice
- Use bullet lists for unordered items, numbered lists for sequential steps
- Set alignment to "center" for title pages
- Use page breaks to separate major sections
- Keep colour usage minimal and purposeful (e.g. red for warnings)

## Common Pitfalls

- Path must be within allowed_paths or the tool will deny access
- Image paths must also be within allowed paths and the file must exist
- A chart or diagram block needs exactly one of artefact, or definition (chart) or source (diagram)
- Very large tables may affect document performance
- Font colours must be hex format with # prefix (e.g. "#FF0000")

## Related Tools

- `read_word` — Read existing Word documents
- `create_pdf` — Create PDF documents (similar content structure)
- `create_excel` — Create spreadsheets for tabular data
