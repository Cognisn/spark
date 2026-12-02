"""Flowcharts for the create_diagram check (:mod:`spark.charts.flowchart_lint`).

``VALID`` are diagrams Mermaid (the vendored 11.17.2) draws: every node shape, every
edge form, subgraphs, quoted and markdown labels, entity codes, comments, styling lines,
front matter, and the other diagram types. The check must pass every one, and
``tests/test_flowchart_lint_browser.py`` proves in a real browser that Mermaid parses
every one.

``MISTAKES`` are the unambiguous mistakes the check refuses, each with the line it
names and the rule it reports; the browser test proves Mermaid refuses every one too.
"""

from __future__ import annotations

from typing import Final

VALID: Final[dict[str, str]] = {
    "every shape": (
        "flowchart TD\n"
        "  A[Rectangle] --> B(Rounded)\n"
        "  B --> C([Stadium])\n"
        "  C --> D[[Subroutine]]\n"
        "  D --> E[(Database)]\n"
        "  E --> F((Circle))\n"
        "  F --> G>Asymmetric]\n"
        "  G --> H{Rhombus}\n"
        "  H --> I{{Hexagon}}\n"
        "  I --> J[/Parallelogram/]\n"
        "  J --> K[\\Back parallelogram\\]\n"
        "  K --> L[/Trapezoid\\]\n"
        "  L --> M[\\Back trapezoid/]\n"
        "  M --> N(((Double circle)))"
    ),
    "quoted labels with punctuation in every shape": (
        "flowchart LR\n"
        '  A["Sign in (SSO)"] --> B("Check (MFA)")\n'
        '  B --> C(["Stadium (x)"]) --> D[["Sub (y)"]]\n'
        '  D --> E[("DB (z)")] --> F(("Circle (w)"))\n'
        '  F --> G>"Flag (v)"] --> H{"Ready (u)?"}\n'
        '  H --> I{{"Hex (t)"}} --> J[/"Para (s)"/]\n'
        '  J --> K[\\"Back (r)"\\] --> L(((" Double (q) ")))'
    ),
    "every edge form": (
        "flowchart LR\n"
        "  A --> B\n"
        "  B --- C\n"
        "  C -.-> D\n"
        "  D ==> E\n"
        "  E --o F\n"
        "  F --x G\n"
        "  G <--> H\n"
        "  H ~~~ I\n"
        "  I ---> J\n"
        "  J -.- K\n"
        "  K === L\n"
        "  L o--o M\n"
        "  M x--x N\n"
        "  N -->|yes| O\n"
        "  O -- text (any) --> P\n"
        "  P -. dotted (x) .-> Q\n"
        "  Q == thick (y) ==> R\n"
        '  R -->|"quoted (z)"| S\n'
        "  S -->|plain|T\n"
        "  T e1@--> U"
    ),
    "chains, ampersands and semicolons": (
        "flowchart TD\n"
        "  A --> B --> C; C --> D\n"
        "  A & B --> E & F\n"
        "  E:::warn --> G\n"
        "  classDef warn fill:#f9f,stroke:#333;\n"
        "  class F warn"
    ),
    "subgraphs": (
        "flowchart TB\n"
        "  subgraph one [Ingest]\n"
        "    direction LR\n"
        "    a1 --> a2\n"
        "  end\n"
        '  subgraph two["Store (cold)"]\n'
        "    b1 --> b2\n"
        "  end\n"
        '  subgraph "Serve (hot)"\n'
        "    c1 --> c2\n"
        "  end\n"
        "  subgraph Plain\n"
        "    d1\n"
        "  end\n"
        "  one --> two\n"
        "  a2 --> b1"
    ),
    "graph keyword": "graph LR\n  A[Start] --> B{Done?}\n  B -->|no| A\n  B -->|yes| C[End]",
    "graph with no direction": "graph\n  A --> B",
    "flowchart with no direction": "flowchart\n  A --> B",
    "flowchart-elk": "flowchart-elk TD\n  A --> B",
    "entity codes and other punctuation": (
        "flowchart TD\n"
        '  A["Say #quot;hello#quot;"] --> B[Hash #35; here]\n'
        "  B --> C[a;b and a # b]\n"
        "  C --> D{a#b}\n"
        "  D --> E(x;y)\n"
        "  E --> F[it's: a, b & c]\n"
        "  F --> G[line one<br/>line two]\n"
        "  G --> H[café ünïcode]\n"
        "  H --> I[a\\nb]"
    ),
    "markdown strings": 'flowchart LR\n  A["`**Bold** (and) _italic_`"] --> B["`Two\nlines`"]',
    "the word end": (
        "flowchart TD\n"
        "  A --> End\n"
        "  A --> endpoint\n"
        "  A --> end1 & End2\n"
        "  B[end] --> C\n"
        "  C -- the end --> D\n"
        "  D -->|the end| E\n"
        '  E --> F["end"]\n'
        "  subgraph S\n"
        "    G --> H\n"
        "  end\n"
        "  S --> I"
    ),
    "comments, styles and accessibility": (
        '%% a comment (with) "quotes" before the type\n'
        "flowchart LR\n"
        "  accTitle: Release (flow)\n"
        '  accDescr: How a merge (x) reaches a "stamp"\n'
        '  %% a comment (with) "quotes"\n'
        "  A --> B\n"
        "  style A fill:#f9f,stroke:#333,stroke-width:4px\n"
        "  linkStyle 0 stroke:#ff3,stroke-width:4px\n"
        '  click A callback "Tip (x)"'
    ),
    "multi-line accessibility description": (
        "flowchart LR\n"
        "  accDescr {\n"
        '    A long (description) with "quotes"\n'
        "    over two lines\n"
        "  }\n"
        "  A --> B"
    ),
    "front matter title": "---\ntitle: Release (flow)\n---\nflowchart TD\n  A --> B",
    "new shape syntax": (
        "flowchart TD\n"
        '  A@{ shape: rect, label: "Process (x)" } --> B@{ shape: diamond, label: "ok?" }'
    ),
    "text on links": (
        "flowchart TD\n"
        "  A -- text(x) --> B\n"
        "  B-- text -->C\n"
        "  C -- go[x] --> D\n"
        "  D == x(y) ==> E\n"
        "  E -. x(y) .-> F\n"
        "  F[x] -- end --> G\n"
        '  G -- "quoted (z)" --> H'
    ),
    "quoted label then spaces": 'flowchart TD\n  A["a"   ] --> B("b (c)"  )',
    "sequence diagram": 'sequenceDiagram\n  Alice->>Bob: Hello (there)\n  Bob-->>Alice: Hi; # "ok"',
    "class diagram": "classDiagram\n  Animal <|-- Duck\n  Animal : +int age (years)",
    "state diagram": "stateDiagram-v2\n  [*] --> Still\n  Still --> [*]",
    "entity relationship": "erDiagram\n  CUSTOMER ||--o{ ORDER : places",
    "gantt": (
        "gantt\n  title Plan (draft)\n  dateFormat YYYY-MM-DD\n"
        "  section A\n  Task (one) :a1, 2026-03-01, 3d"
    ),
    "timeline": "timeline\n  title History (short)\n  2025 : Start (alpha)\n  2026 : Release",
    "mind map": "mindmap\n  root((Topic))\n    Branch (a)\n    Branch (b)",
    "pie": 'pie title Pets (adopted)\n  "Dogs" : 386\n  "Cats" : 85',
    "journey": "journey\n  title A day (typical)\n  section Morning\n    Coffee: 5: Me",
    "git graph": "gitGraph\n  commit\n  branch develop\n  commit\n  checkout main\n  merge develop",
    "quadrant": (
        "quadrantChart\n  title Reach (x)\n  x-axis Low --> High\n  y-axis Low --> High\n"
        "  A: [0.3, 0.6]"
    ),
    "xy chart": 'xychart-beta\n  title "Sales"\n  x-axis [jan, feb]\n  bar [5, 6]',
}

# (source, line the check names, the rule it reports)
MISTAKES: Final[dict[str, tuple[str, int, str]]] = {
    "unquoted parentheses in a rectangle": (
        "flowchart TD\n  A[Sign in (SSO)] --> B",
        2,
        "parentheses",
    ),
    "unquoted parentheses in a rounded node": (
        "flowchart TD\n  A --> B\n  B(Check (MFA)) --> C",
        3,
        "parentheses",
    ),
    "unquoted parentheses in a rhombus": (
        "flowchart TD\n  A{Is it (x)?} --> B",
        2,
        "parentheses",
    ),
    "a lone closing parenthesis": ("flowchart TD\n  A[a ) b] --> B", 2, "parentheses"),
    "a lone opening parenthesis": ("flowchart TD\n  A[a ( b] --> B", 2, "parentheses"),
    "parentheses in a subroutine": (
        "flowchart TD\n  A[[a (b)]] --> B",
        2,
        "parentheses",
    ),
    "parentheses in a database": ("flowchart TD\n  A[(a (b))] --> B", 2, "parentheses"),
    "parentheses in a circle": ("flowchart TD\n  A((a (b))) --> B", 2, "parentheses"),
    "parentheses in a hexagon": ("flowchart TD\n  A{{a (b)}} --> B", 2, "parentheses"),
    "parentheses in a parallelogram": (
        "flowchart TD\n  A[/a (b)/] --> B",
        2,
        "parentheses",
    ),
    "parentheses in an asymmetric node": (
        "flowchart TD\n  A>a (b)] --> B",
        2,
        "parentheses",
    ),
    "parentheses in a later node of a chain": (
        "graph LR\n  A[x] -->|y| B(z (w))",
        2,
        "parentheses",
    ),
    "parentheses in an edge label": (
        "flowchart TD\n  A -->|a (b)| B",
        2,
        "parentheses",
    ),
    "parentheses in an open edge label": (
        "flowchart TD\n  A---|a (b)|B",
        2,
        "parentheses",
    ),
    "parentheses in a subgraph title": (
        "flowchart TD\n  subgraph one [Title (x)]\n    A\n  end",
        2,
        "parentheses",
    ),
    "parentheses in a bare subgraph title": (
        "flowchart TD\n  subgraph Title (x)\n    A\n  end",
        2,
        "parentheses",
    ),
    "a space before a quoted label": (
        'flowchart TD\n  A[ "a (x)" ] --> B',
        2,
        "parentheses",
    ),
    "a double quote in an unquoted label": (
        'flowchart TD\n  A[say "hi"] --> B',
        2,
        "double quote",
    ),
    "a double quote in an edge label": (
        'flowchart TD\n  A -->|a "b"| B',
        2,
        "double quote",
    ),
    "a double quote inside a quoted label": (
        'flowchart TD\n  A["a "b" c"] --> B',
        2,
        "double quote",
    ),
    "an escaped double quote inside a quoted label": (
        'flowchart TD\n  A["a \\"b\\" c"] --> B',
        2,
        "double quote",
    ),
    "end as a target": ("flowchart TD\n  A --> end", 2, "end"),
    "end as a source": ("flowchart TD\n  A --> B\n  end --> C", 3, "end"),
    "end with a shape": ("flowchart TD\n  end[Finish] --> B", 2, "end"),
    "end after an ampersand": ("flowchart TD\n  A --> B & end", 2, "end"),
    "end before a semicolon": ("flowchart TD\n  A --> end;", 2, "end"),
    "end after an edge label": ("flowchart TD\n  A -->|done| end", 2, "end"),
    "end after text on a link": ("flowchart TD\n  A -- x --> end", 2, "end"),
    "no diagram type": ("A --> B", 1, "diagram type"),
    "a capitalised type": ("Flowchart TD\n  A --> B", 1, "diagram type"),
    "prose first": ("Here is the diagram:\nflowchart TD\n  A --> B", 1, "diagram type"),
}
