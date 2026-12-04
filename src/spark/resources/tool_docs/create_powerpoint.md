# Tool: create_powerpoint

## Purpose

Creates a Microsoft PowerPoint (.pptx) presentation. Use for generating slide decks, briefings, training materials, and visual presentations.

## Parameters

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| path | string | Yes | Output file path (must end in .pptx, within allowed paths) |
| slides | array | Yes | Array of slide definitions |
| title | string | Yes | A short, specific title such as "Quarterly sales review" (no file extension, at most 120 characters). It names the document in the conversation, is stored with the file and is set as its title metadata |
| author | string | No | Presentation author metadata |
| template | object | No | Start from a PowerPoint template a skill carries: `{"skill": "<skill name>", "file": "<path in the skill>"}`, as the skill's instructions give it. See "Templates" below |

Every slide may also take `layout_name` (the name of a layout in the template, or in the default deck, such as `"Section Header"`) and `placeholders` (text for the layout's placeholders by name, such as `{"Client": "Wattle Creek Council"}`; a list gives one line each).

### Slide Layouts

Each slide requires a `layout` field. Available layouts:

#### title
Title slide with large title and subtitle. Use as the first slide.

| Property | Type | Description |
|----------|------|-------------|
| layout | "title" | Required |
| title | string | Main title text |
| subtitle | string | Subtitle or author line |
| notes | string | Speaker notes |

#### content
Standard slide with title and bullet points. The most common layout.

| Property | Type | Description |
|----------|------|-------------|
| layout | "content" | Required |
| title | string | Slide title |
| bullets | array | Array of bullet point strings |
| notes | string | Speaker notes |

#### two_column
Slide with title and two columns of bullet points.

| Property | Type | Description |
|----------|------|-------------|
| layout | "two_column" | Required |
| title | string | Slide title |
| left_bullets | array | Left column bullet points |
| right_bullets | array | Right column bullet points |
| notes | string | Speaker notes |

#### table
Slide with a title and data table.

| Property | Type | Description |
|----------|------|-------------|
| layout | "table" | Required |
| title | string | Slide title |
| rows | array | Table rows. First row is the header unless header_row is false |
| header_row | boolean | The first row is the header: shaded, bold (default: true) |
| column_widths | array | Column widths in inches, from the first column; the rest share what is left |
| column_alignment | array | Per column: "left", "center" or "right". Formatted number columns default to right |
| column_formats | array | Per column: "text", "integer", "decimal", "percent" or "currency", with places as "decimal:1" or "currency:0" (defaults: integer 0, decimal 2, percent 1, currency 2). Give numbers: 1234.5 in a currency column shows $1,234.50. percent adds % to the number given (12.5 shows 12.5%) |
| currency_symbol | string | For currency columns (default: "$") |
| banded | boolean | Shade alternate body rows light grey (default: true) |
| borders | string | "all" (default), "horizontal", "outer" or "none" |
| header_colour | string | Header background hex colour (default: "#4472C4", with white text) |
| caption | string | Caption text, placed under the table |
| notes | string | Speaker notes |

A cell is text, a number, or an object: `{"text": "Total", "bold": true, "italic": true, "shading": "#FFF2CC", "align": "right", "colspan": 2, "rowspan": 2}`. Spans work as in HTML: leave out the cells a span covers. Short rows are filled out with empty cells. A table that cannot be built (a span past the last row, an unknown format, a colour that is not hex) is refused with the reason, and no document is made.

#### chart and diagram
A slide with a title and a chart or diagram, sized to fit under the title.

| Property | Type | Description |
|----------|------|-------------|
| layout | "chart" or "diagram" | Required |
| title | string | Slide title |
| artefact | string or integer | A chart or diagram you made with create_chart or create_diagram: its file id (such as 12) or its exact title. It must be in this conversation or your own files |
| definition | object | chart only, instead of artefact: a whole create_chart definition, checked as create_chart checks it |
| source | string | diagram only, instead of artefact: Mermaid text, checked as create_diagram checks it |
| caption | string | Placed under the picture. Named by artefact, it defaults to the artefact's caption or else its title; "" for none |
| width_inches | number | Width in inches (default and at most 9; it is shrunk to fit under the title). A small diagram is never enlarged past its natural size |
| alignment | string | "left", "center" (default) or "right" |
| notes | string | Speaker notes |

SPARK draws the chart or diagram on the server as the conversation draws it, without its title, and places the picture. If it cannot be found, is not one you may read, or cannot be drawn, no document is made and the answer names the slide and the reason.

#### image
Slide with a title and full-width image.

| Property | Type | Description |
|----------|------|-------------|
| layout | "image" | Required |
| title | string | Slide title |
| image_path | string | Path to image file (must be within allowed paths) |
| notes | string | Speaker notes |

#### blank
Empty slide. Use for custom content or as a separator.

| Property | Type | Description |
|----------|------|-------------|
| layout | "blank" | Required |
| notes | string | Speaker notes |


The answer names the title, where the document was written and its file id (`file 12`), which `show_document` and `read_my_file` take. In personal mode the document is written to the allowed folder and a copy is kept in your files for its id. A missing or blank title is refused before anything is written.

## Templates

A report skill can carry its organisation's template (`.pptx` or `.potx`). When a skill you loaded names one, pass it as `template` exactly as the skill gives it:

- The deck starts from the template: its slide masters, layouts, theme and slide size. The template's own sample slides are left out.
- `layout` still says what a slide holds; `layout_name` picks the template's layout for it by name (case ignored). Without `layout_name`, a slide takes the layout of the usual name (`Title Slide`, `Title and Content`, `Two Content`, `Title Only`, `Blank`) when the template has one.
- `title`, `subtitle` and `bullets` fill the layout's title, subtitle and body placeholders; `placeholders` fills any other placeholder by its name, as the skill gives the names.
- A layout or placeholder the template lacks, or a template that cannot be used, refuses the deck with the reason and the names it has.

```json
{
  "tool": "create_powerpoint",
  "input": {
    "path": "decks/wattle-creek-summary.pptx",
    "title": "Wattle Creek Council summary deck",
    "template": {"skill": "bellbird-client-report", "file": "templates/deck.potx"},
    "slides": [
      {"layout": "title", "layout_name": "Bellbird Cover", "title": "Water quality review", "placeholders": {"Client": "Wattle Creek Council"}},
      {"layout": "content", "layout_name": "Bellbird Content", "title": "Findings", "bullets": ["Turbidity fell at four sites", "Nitrates held steady"]}
    ]
  }
}
```

## Examples

### Executive Briefing

```json
{
  "tool": "create_powerpoint",
  "input": {
    "path": "/presentations/q1_briefing.pptx",
    "title": "Q1 2026 Executive Briefing",
    "author": "Spark",
    "slides": [
      {
        "layout": "title",
        "title": "Q1 2026 Executive Briefing",
        "subtitle": "Prepared by Spark — 13 April 2026"
      },
      {
        "layout": "content",
        "title": "Agenda",
        "bullets": [
          "Financial Performance",
          "Product Updates",
          "Market Analysis",
          "Q2 Priorities"
        ]
      },
      {
        "layout": "table",
        "title": "Financial Performance",
        "rows": [
          ["Metric", "Target", "Actual", "Variance"],
          ["Revenue", "$1.0M", "$1.15M", "+15%"],
          ["Gross Margin", "70%", "72%", "+2%"],
          ["New Customers", "50", "63", "+26%"]
        ],
        "notes": "Key talking point: revenue growth driven by enterprise segment"
      },
      {
        "layout": "two_column",
        "title": "Product Updates",
        "left_bullets": [
          "v2.0 launched in March",
          "API redesign complete",
          "Mobile app in beta"
        ],
        "right_bullets": [
          "99.9% uptime achieved",
          "Response time < 200ms",
          "Zero security incidents"
        ]
      },
      {
        "layout": "content",
        "title": "Q2 Priorities",
        "bullets": [
          "Launch enterprise self-service portal",
          "Expand into APAC market",
          "Achieve SOC 2 Type II certification",
          "Reduce infrastructure costs by 20%"
        ]
      }
    ]
  }
}
```

### Security Report Presentation

```json
{
  "tool": "create_powerpoint",
  "input": {
    "path": "/reports/security_review.pptx",
    "slides": [
      {
        "layout": "title",
        "title": "Weekly Security Review",
        "subtitle": "Week of 7 April 2026"
      },
      {
        "layout": "content",
        "title": "Threat Summary",
        "bullets": [
          "142 blocked attacks (down 12% from last week)",
          "3 new attack signatures detected",
          "SQL Injection remains the top attack vector",
          "No successful breaches"
        ]
      },
      {
        "layout": "table",
        "title": "Top Attack Vectors",
        "rows": [
          ["Vector", "Count", "Blocked", "Success Rate"],
          ["SQL Injection", "68", "68", "0%"],
          ["XSS", "42", "42", "0%"],
          ["Path Traversal", "21", "21", "0%"],
          ["Brute Force", "11", "11", "0%"]
        ]
      }
    ]
  }
}
```

## Best Practices

- Start with a "title" layout slide
- Use "content" layout for most informational slides
- Keep bullet points concise — 4-6 items maximum per slide
- Use "table" layout for data comparisons (keep tables small — max 6-8 rows)
- Add speaker notes for context the presenter needs
- Use "two_column" for comparisons (before/after, pros/cons)
- Limit presentations to 10-15 slides for executive audiences

## Common Pitfalls

- Path must be within allowed_paths
- Image paths must also be within allowed paths
- Very long bullet text may overflow the slide area
- The "two_column" layout requires both left_bullets and right_bullets
- Table cells are plain text — no formatting within cells

## Related Tools

- `read_powerpoint` — Read existing presentations
- `create_word` — Create Word documents for detailed reports
- `create_pdf` — Create PDF documents
