# Tools

Spark provides the AI with a set of built-in tools and supports external tools via the Model Context Protocol (MCP). Tools allow the AI to read files, search the web, manage memories, and more.

## Tool Categories

```mermaid
graph TD
    Tools[All Tools]
    Tools --> Builtin[Built-in Tools]
    Tools --> MCP[MCP Server Tools]

    Builtin --> FS[Filesystem]
    Builtin --> Doc[Documents]
    Builtin --> Arc[Archives]
    Builtin --> Web[Web]
    Builtin --> Cmd[System Commands]
    Builtin --> Email[Email]
    Builtin --> Agent[Agents]
    Builtin --> Mem[Memory]
    Builtin --> DT[DateTime]
    Builtin --> TD[Tool Docs]

    FS --> read_file
    FS --> write_file
    FS --> list_directory
    FS --> search_files
    FS --> get_file_info
    FS --> find_in_file
    FS --> get_directory_tree

    Doc --> read_word
    Doc --> read_excel
    Doc --> read_pdf
    Doc --> read_powerpoint

    Builtin --> DocCreate[Document Creation]
    DocCreate --> create_word
    DocCreate --> create_excel
    DocCreate --> create_powerpoint
    DocCreate --> create_pdf

    Arc --> list_archive
    Arc --> extract_archive
    Arc --> create_zip

    Web --> web_search
    Web --> web_fetch

    Cmd --> run_command

    Email --> send_email
    Email --> draft_email

    Mem --> store_memory
    Mem --> query_memory
    Mem --> list_memories
    Mem --> delete_memory

    Agent --> spawn_agent
    Agent --> list_provider_models

    DT --> get_current_datetime
    TD --> get_tool_documentation
```

## Built-in Tools

### DateTime

Always available. Returns the current date and time in any IANA timezone.

```
get_current_datetime(timezone="Europe/London", format="human")
```

- **timezone:** IANA timezone name (default: UTC)
- **format:** `iso` for ISO 8601 or `human` for readable format

### Filesystem

Requires `allowed_paths` to be configured. Tools are gated by mode: `read` (default) or `read_write`.

| Tool | Mode | Description |
|------|------|-------------|
| `read_file` | read | Read text file contents, optionally limited to N lines |
| `write_file` | read_write | Write text content to a file |
| `list_directory` | read | List files and directories, optionally recursive |
| `search_files` | read | Search for files matching a glob pattern |
| `get_file_info` | read | Get file metadata (size, type, modification time) |
| `find_in_file` | read | Search for text or regex within a file |
| `get_directory_tree` | read | Display a visual directory tree structure |

**Configuration:**

```yaml
embedded_tools:
  filesystem:
    enabled: true
    mode: read                   # read or read_write
    allowed_paths:
      - /Users/you/Documents
      - /Users/you/Projects
```

All file operations are restricted to paths within the `allowed_paths` list. This is a security boundary -- the AI cannot access files outside these directories.

### Documents

Reads common document formats. Requires `allowed_paths` to be configured (documents live on disk).

| Tool | Description |
|------|-------------|
| `read_word` | Extract text from .docx files |
| `read_excel` | Read data from .xlsx spreadsheets (optionally select sheet, limit rows) |
| `read_pdf` | Extract text from PDF files (optionally limit pages) |
| `read_powerpoint` | Extract text from .pptx presentations |

**Configuration:**

```yaml
embedded_tools:
  documents:
    enabled: true
    mode: read
    max_file_size_mb: 50
```

`show_document` belongs to the documents category too, and is offered wherever the user has a file area: it shows a document link from one of the user's MCP servers, or a file in the conversation, in the preview pane beside the conversation. See [Document Preview](conversations.md#document-preview), and the [fetch rules](deployment/index.md#what-the-server-fetches-for-document-previews).

`create_chart` and `create_diagram` belong to the documents category as well, and are offered wherever the user has a file area: they draw a chart from a SPARK chart definition, or a Mermaid diagram, in the conversation and keep it as an artefact with a title. Every create tool (`create_word`, `create_excel`, `create_powerpoint`, `create_pdf`, `create_chart` and `create_diagram`) takes a required title and answers with the new file's id. See [Charts and Diagrams](charts.md). `create_table` (documents category too) shows rows as a sortable, filterable table, filled inline, from a CSV or Excel file or from an earlier tool result of the conversation, and kept as an artefact; see [Tables](tables.md).

### Document Creation

Create Word, Excel, PowerPoint, and PDF documents with advanced formatting. Requires `allowed_paths` to be configured and Documents mode set to `read_write`.

| Tool | Description |
|------|-------------|
| `create_word` | Create .docx files with headings, paragraphs, formatted tables, lists, images, charts, diagrams, and custom styles |
| `create_excel` | Create .xlsx spreadsheets with multiple sheets, formulas, column widths, and cell formatting |
| `create_powerpoint` | Create .pptx presentations with titled slides, bullet points, formatted tables, images, charts, diagrams, and speaker notes |
| `create_pdf` | Create PDF documents with headings, paragraphs, formatted tables, images, charts, diagrams, and page layout options |

**Charts and diagrams in documents.** `create_word` and `create_pdf` take `chart` and `diagram` blocks, and `create_powerpoint` takes `chart` and `diagram` slides. A block names a chart or diagram the user may read by its file id or title (one of the conversation's, by any member, or one of the user's own files), or carries a chart definition or Mermaid source inline, checked as `create_chart` and `create_diagram` check them. Spark draws it on the server with the same scripts and theme as the conversation (see [Rendering Charts and Diagrams](deployment/rendering.md)) and places the picture with an optional caption, width and alignment; on a slide it is sized to fit under the title. Every chart and diagram is drawn before anything is written: one that cannot be found, read or drawn refuses the document, naming the block and the reason, and no file is made.

**Tables in documents.** A table has a header row (shaded and bold, and repeated at the top of each page in Word and PDF), and optionally column widths, alignment per column, number formats (integer, decimal, percent and currency, with places), banded rows, borders (all, horizontal, outer or none), a header colour, cell shading, bold or italic cells, merged cells (`colspan` and `rowspan`, placed as in HTML) and a caption. Rows of plain strings work as before. `get_tool_documentation` gives the model each tool's full guide.

**Refusals are errors.** When a document tool refuses a document (a template, block, table, chart or diagram it cannot use, or an error while making it), nothing is written and the answer reaches the model as a tool error, with the reason, so the model fixes the call rather than reporting success.

#### Report templates

A skill can carry your organisation's Word or PowerPoint template, so that the reports and decks the assistant makes for that skill look like yours: your styles, fonts, colours, page setup, headers and footers, and for PowerPoint your slide masters and layouts.

1. Make a skill that says what the report is and how to write it (its `SKILL.md`), and add the template to it as a file, for example `templates/report.dotx` (open the skill under My Skills and add the file, or import the whole skill folder as a ZIP).
2. Turn the skill on. When you ask for that kind of report, the assistant loads the skill and calls `create_word` (or `create_powerpoint`) with `template: {"skill": "<skill name>", "file": "<path in the skill>"}`.
3. The document starts from the template. The assistant's headings, paragraphs, lists, tables, charts and diagrams follow it, and it fills the places the template marks for names, dates and references.

A template is used only from a skill you can see (your own, or one shared with you) and have turned on, for yourself and for the conversation. Naming another user's skill that is not shared with you is answered exactly as a skill that does not exist.

| | Word | PowerPoint |
|---|---|---|
| File types | `.docx`, `.dotx` | `.pptx`, `.potx` |
| Carried over | styles (paragraph, character, table and list), theme, page size and margins, headers and footers, and any cover page in the body | slide masters, layouts, theme and slide size; the template's own slides are left out |
| Places to fill | content controls (by tag or title) and bookmarks, in the body, headers and footers | placeholders on a layout, by name |

**Limits.** At most 10 templates in a skill; each at most 10 MB (the limit for any skill file), unpacking to at most 50 MB in at most 1,000 parts.

**Safety.** A template is checked every time it is used:

- **Macros are never kept.** A template with a VBA project or a macro-enabled content type is refused, and a skill that holds a macro-enabled Office file (`.docm`, `.dotm`, `.pptm`, `.potm`, `.ppsm`, `.xlsm`, `.xltm`) cannot be imported. Save the template as `.dotx` or `.potx` without macros.
- **Embedded objects are refused**: OLE objects (such as an embedded spreadsheet or a chart's embedded workbook), ActiveX controls and embedded documents.
- **Links to outside files are refused**, such as a picture linked rather than inserted. Hyperlinks are kept. Word's link to the template a file was made from (its attached template) is removed.
- Template XML is read without DTDs, entities or network access.

**Word.** A block may name a style the template defines (`"style": "Body Text"`), and a table a table style; a style the template lacks is refused, with the styles it has. Headings use the template's `Heading 1` to `Heading 4` and lists its `List Bullet` and `List Number`; a template without them still takes headings (bold text) and lists (marked items). `fields` fills the places the template marks, by a content control's tag or title or a bookmark's name, case ignored: `{"client": "Wattle Creek Council", "report_date": "4 December 2026"}`. A name the template lacks is refused, with the names it has. In Word, add content controls from the Developer tab (Properties gives the tag and title), or bookmarks from Insert, Bookmark. The document's content follows whatever the template's body already holds, such as a cover page.

**PowerPoint.** A slide chooses a layout by name with `layout_name`, such as `"Section Header"`; `layout` still says what the slide holds. Without `layout_name` each kind takes the layout of the usual name (`Title Slide`, `Title and Content`, `Two Content`, `Title Only`, `Blank`) when the template has it. `title`, `subtitle` and `bullets` go into the layout's title, subtitle and body placeholders, and `placeholders` fills others by name (`{"Client": "Wattle Creek Council"}`, or a list for one line each). Placeholder names are set in PowerPoint's Selection Pane in Slide Master view. Tables, charts and diagrams are placed to fit the template's slide size.

**An example report skill.** This skill belongs to an invented organisation, Bellbird Analytics Pty Ltd. Copy it, change the names, and put your own templates beside it:

```
bellbird-client-report/
  SKILL.md
  templates/report.dotx
  templates/deck.potx
```

```markdown
---
name: bellbird-client-report
description: Write a Bellbird Analytics client report in Word, or its summary deck in PowerPoint, from the firm's templates. Use when the user asks for a client report, findings report or client summary deck.
---

# Bellbird client report

1. Ask for the client's name, the report date and the reference number if the user has not given them.
2. Make the report with `create_word` and
   `template: {"skill": "bellbird-client-report", "file": "templates/report.dotx"}`.
   - Fill `fields`: `client` (the client's name), `report_date` (such as 4 December 2026)
     and `reference` (such as BA-0042).
   - Sections, in order: Summary, Findings, Recommendations, Next steps. Each section
     starts with a level 1 `heading` block.
   - Body text uses the style `Bellbird Body`; tables use the table style `Bellbird Grid`.
3. For a summary deck, use `create_powerpoint` with
   `template: {"skill": "bellbird-client-report", "file": "templates/deck.potx"}`.
   - The first slide is a `title` slide with `layout_name` `Bellbird Cover`, the report's
     title and `placeholders: {"Client": "<client name>"}`.
   - Each finding gets a `content` slide with `layout_name` `Bellbird Content`: a short
     title and at most five bullets.
4. Title the document "<client name> findings report" (or "<client name> summary deck").
```

**Configuration:**

```yaml
embedded_tools:
  documents:
    enabled: true
    mode: read_write               # Must be read_write for document creation
    max_file_size_mb: 50
```

> **Note:** When the documents mode is set to `read` (the default), only the read tools (`read_word`, `read_excel`, etc.) are available. Set the mode to `read_write` to enable both reading and creation tools.

### Archives

List and optionally extract ZIP and TAR archives, and create ZIP archives for the user to download. Listing and extracting require `allowed_paths` (personal mode) or the user's file area (server mode); creating needs only the user's file area.

| Tool | Mode | Description |
|------|------|-------------|
| `list_archive` | list | List contents of a ZIP or TAR archive |
| `extract_archive` | extract | Extract files from an archive to a destination |
| `create_zip` | create setting | Build a ZIP archive, with folders, from the user's files, MCP document links, public web addresses and text, kept in the user's files and offered for download |

**Configuration:**

```yaml
embedded_tools:
  archives:
    enabled: true
    mode: list                   # list or extract
    create: true                 # create_zip on or off (default on)
```

#### create_zip

Each entry is a path inside the archive (folders with `/`) and one source:

- `file_id`: one of the user's files, a file of this conversation, or a resource the conversation inherits from its project, as `read_my_file` reaches them. Another person's file is left out as a file that does not exist.
- `link`: a document link one of the user's MCP servers returned, fetched under the document preview's fetch guard, only from the hosts of those servers.
- `url`: a public web address (http or https), fetched under the same guard for its own host: a private, loopback or link-local address, a user name or password in the address, and a redirect to another host are refused. In server mode a `url` also needs the web tools permission (`spark.tools.web`).
- `text`: text the model writes, stored as UTF-8.

A path ending in `/` with no source is an empty folder.

Limits and refusals:

- At most 100 entries. Paths are relative, with `/` between folders, at most 240 characters, with no `.` or `..` parts, no drive letter, colon or backslash, no control characters, and no name that starts or ends with a space or ends with a dot. A duplicate path (letter case aside) or a file and a folder of the same name refuses the whole archive, before anything is fetched.
- Each entry, and all entries together, are held to the attachment limit (`files.max_upload_mb`). Each fetch has 30 seconds, and all fetches for one archive 120 seconds.
- A source that cannot be read (not found, refused by the guard, too large, out of time) is left out, and the answer names it with the reason. When no file is left, no archive is made.
- The archive counts towards the user's storage quota; past it, no archive is made.

The archive is kept in the user's files as a file of the conversation (kind `archive`, `application/zip`). The answer names it, its file id and each entry with its size, and the chat page shows a card with a download.

### Web

Search the web and fetch page content. No path configuration required.

| Tool | Description |
|------|-------------|
| `web_search` | Search the web using the configured engine |
| `web_fetch` | Fetch and convert a web page to readable text |

See [Web Search](web-search.md) for search engine configuration.

### System Commands

Execute shell commands on the host system. Disabled by default — must be explicitly enabled in Settings. OS-aware: uses zsh on macOS, bash on Linux, cmd.exe on Windows.

| Tool | Description |
|------|-------------|
| `run_command` | Execute a shell command, returning stdout and stderr |

### Agents

Spawn independent sub-agents within conversations. Disabled by default.

| Tool | Description |
|------|-------------|
| `spawn_agent` | Spawn a sub-agent to work on a task independently |
| `list_provider_models` | List models from the current provider for agent model selection |

**Configuration:**

```yaml
embedded_tools:
  agents:
    enabled: true
    default_mode: orchestrator    # orchestrator or chain
    model_selection: same         # same or auto_select
    max_concurrent: 5
    max_iterations: 15
```

**Modes:**
- **Orchestrator-Workers:** Each agent gets fresh context with just the task description. Best for independent research, data gathering, and parallel work.
- **Chain:** Agents inherit the full conversation history. Best for contextual follow-up tasks.

**Model Selection:**
- **Same:** Agents use the conversation's current model.
- **Auto-select:** The LLM chooses the best model from the same provider. The user approves via a modal before the agent starts.

### Email

Send and draft emails via SMTP. Disabled by default — requires SMTP configuration in Settings.

| Tool | Description |
|------|-------------|
| `send_email` | Send an email with to/cc/bcc recipients, subject, HTML or plain text body, and file attachments |
| `draft_email` | Compose an email and save it as a .eml file instead of sending |

**Configuration:**

```yaml
embedded_tools:
  system_commands:
    enabled: true
    timeout: 30                    # Default timeout per command (seconds)
    max_timeout: 300               # Maximum allowed timeout
    max_output_chars: 50000        # Truncate output beyond this
    blocked_commands: []            # Commands to block (e.g. rm, shutdown)
    require_approval: true         # Always prompt before running
```

**Security:**
- Disabled by default — must be explicitly enabled
- Dangerous commands (mkfs, fdisk, dd, format) are always blocked
- Configurable blocked command list for additional restrictions
- When `require_approval` is enabled (default), every command prompts for user approval
- Commands run under the same OS permissions as the Spark process
- Output is truncated to prevent excessive token usage

### Email

**Configuration:**

```yaml
embedded_tools:
  email:
    enabled: true
    host: smtp.gmail.com
    port: 587
    username: you@gmail.com
    password: secret://email_password    # Stored in OS keychain
    sender: you@gmail.com
    use_tls: true
    max_attachment_mb: 25
    require_approval: true               # Always prompt before sending
```

**Settings UI:** Configure SMTP credentials in **Settings → Embedded Tools → Email**. The password is stored securely in the OS keychain via the secrets backend. Use the **Test Email Connection** button to verify your SMTP settings and optionally send a test email.

**Security:**
- `send_email` is a high-stakes mutation tool. When `require_approval` is enabled (default), it always prompts for user approval before sending — even if the tool has been globally approved.
- File attachments are restricted to the filesystem `allowed_paths`. The attachment size is capped by `max_attachment_mb`.
- When `require_approval` is disabled, `send_email` respects the standard tool permission system. This is required for autonomous actions where no user is present to approve.
- `draft_email` saves to disk instead of sending, providing a lower-risk alternative for composing emails.

### Memory

Always available. Manages persistent cross-conversation memories.

| Tool | Description |
|------|-------------|
| `store_memory` | Store information with a category and importance score |
| `query_memory` | Search memories by semantic similarity |
| `list_memories` | List all memories, optionally filtered by category |
| `delete_memory` | Delete a specific memory by ID |

See [Memory](memory.md) for full details.

### Canned prompts

Proposals the user saves from a card, and what the model needs to propose well (the
`canned_prompts` category, permission `spark.tools.canned_prompts`). Nothing here writes:
the user saves a proposal from its card with the ordinary create route. See
[Canned Prompts](canned-prompts.md#proposed-by-the-model).

| Tool | Description |
|------|-------------|
| `propose_canned_prompt` | Show a card with a draft (title, folder, instructions) to edit, then Save or Dismiss. A request must be in the user's own message; an unprompted suggestion is allowed once per conversation, and only while the user's "Suggest canned prompts" is on |
| `list_canned_prompts` | The titles and folders the user can see (System, Mine, Shared), never the instructions |
| `recent_user_prompts` | Short excerpts (200 characters) of the user's own messages over the last days (30 by default, at most 90): never the model's or other people's; withheld while suggestions are off |

### Tool Documentation

Always available. The AI can retrieve detailed documentation for any tool before using it.

```
get_tool_documentation(tool_name="_index")    # Full tool index
get_tool_documentation(tool_name="read_file") # Specific tool docs
```

Documentation files are stored in `src/spark/resources/tool_docs/` as markdown files. Available documentation covers all built-in tools with parameters, return values, examples, and best practices.

## Skills

A skill is a folder holding a `SKILL.md` (front matter and instructions) and any
resource files, bundled with Spark or added by a user on the skills page. Skills are
listed and loaded through conduit's skill layer; a bundled skill wins its name, and each
user is offered only the skills they can see and have turned on, globally and for the
conversation.

The skills page has three sections:

- **System Provided Skills**: the built-in skills (below). Every user sees them, each
  with its state; only an administrator switches one off for the whole instance.
- **My Skills**: the skills you made or imported. Only you see one until you share it.
  You can edit its instructions and files, share it, transfer it and delete it.
- **Shared Skills** (server mode): skills other users have shared with you, each with
  its owner and your role. You can turn one on or off, download it, and edit it when
  you are a modifier.

**Sharing (server mode).** The owner shares a skill with everyone on the instance or with
named active users (picked by name or email), each as **Read-only** (see, use and
download) or **Modifier** (also change its instructions and files). Only the owner
changes or removes a share, deletes the skill, or transfers it to another active user;
after a transfer the former owner keeps modifier access until the new owner removes it.
A skill that is not shared with you is invisible to you everywhere, the administrator
included. Sharing, a change of role, removing a share, a transfer and a delete are
audited (`spark.skill.shared`, `spark.skill.share_changed`, `spark.skill.unshared`,
`spark.skill.transferred`, `spark.skill.deleted`).

**Names.** A skill name is unique for its owner, and no user skill may take a built-in
skill's name. When two skills you can see have the same name, one is offered: a built-in
skill first, then your own, then the skill shared with you that was created first. The
others stay listed under Shared Skills as "Not offered" and cannot be turned on. Your on
and off choices follow the name.

**Storage.** In personal mode My Skills is the skills folder in the data directory. On a
server a user's skills are kept in the database (`user_skills`, `user_skill_files`,
`skill_shares`), so every replica and the worker see the same skills; each process keeps
a copy of the skills it uses in a cache folder (`skill-cache` beside the skills folder),
where conduit lists and loads them. A skill may carry binary files, such as a document
template (see [Report templates](#report-templates)): up to 10 MB a file and 20 MB a skill, and a skill ZIP of up to 20 MB can be
imported. The model reads only text resources (up to 256 KB each).

**After upgrading a server.** Skills an administrator added to the instance skills folder
in earlier releases move, on the first visit to the skills page, to the My Skills of the
earliest-created active administrator, shared read-only with everyone. The folders are
set aside in a `.adopted-<time>` folder inside the skills folder, not deleted. Until the
move has run they stay offered to every user as before.

- **`use_skill`** loads a skill. In chat, the skill's instructions join the system
  prompt (before its cache breakpoint) and stay loaded for the rest of the conversation,
  across compactions too; the tool result only says the skill is loaded. Debates,
  panels, sub-agents and scheduled actions receive the instructions as the tool result.
- **`read_skill_resource`** reads one of a loaded skill's files. In chat the skill must
  be loaded first.
- **`create_skill`** and **`update_skill`** let the model write a skill to your My Skills after you approve the call. `update_skill` changes your own skill or one shared with you as a modifier, never a built-in skill, and keeps any binary file (a template) the update does not name. Every role may use them (permission `spark.tools.skill_authoring`); on a server they write to the database for the user whose turn it is.
- **Validation** is conduit's, on the skills page, on import and when a skill is
  authored. The front matter may hold `name`, `description`, `version`, `license`,
  `compatibility`, `allowed-tools` (a list) and `metadata`. Any other key, a block value
  (`|` or `>`) or an empty body makes the skill invalid, with the reason shown. A skill
  written for 0.2 that uses other keys shows as invalid until it is edited.

### Built-in skills

Spark carries five skills of its own, so the model you have chosen knows how to use the chart, diagram, project, table, button and canned prompt tools. They are bundled in the package, read-only and updated with each release. They are available in personal and server mode, to every user.

| Skill | What it teaches the model |
|---|---|
| `canned-prompts` | When to propose a canned prompt (when you ask, or at most once in a conversation when you keep repeating a request), how to notice repetition from your own recent messages, how to write a reusable title and instructions with no one-off details or personal data, choosing a folder, and never saying a prompt was saved. |
| `charts` | When a chart helps, how to choose among the twelve types, the whole chart definition with a worked example for every type, reading data from a CSV or Excel file of the conversation, limits, and titles and captions. It also holds the title guidance for the document tools (`create_word`, `create_excel`, `create_powerpoint`, `create_pdf`). |
| `mermaid-diagrams` | The Mermaid diagram types, the mistakes that most often break a diagram, when to draw a diagram rather than a chart, and `create_diagram`. |
| `projects` | When to suggest a project (instructions you keep repeating, the same files across conversations, one subject over several chats), how to draft its name, description and instructions, when to create one directly and when to suggest, how update and move cards work, and never pressing a suggestion after you dismiss it. |
| `tables-and-buttons` | How to make a table with `create_table` (a column per cell type, rows filled from a tool result, a file or inline), how to put buttons in its rows or under a reply with `add_buttons` (action, toggle, open, bulk and reply buttons), which tools buttons may run (read and write, never destructive), the list toggle for KVASIR tags, when to offer reply buttons rather than asking in text, a worked document review and coding table, and titles. |

The model sees each skill's one-line description in every conversation and loads the full skill when your request matches it, for example when you ask for a chart, a diagram, a project, a table, buttons or a canned prompt. You can also load one yourself by starting a message with `/canned-prompts`, `/charts`, `/mermaid-diagrams`, `/projects` or `/tables-and-buttons`.

Built-in skills cannot be edited or deleted, and a skill you import or create with the name of a built-in skill is refused (a built-in skill always wins its name). Like any skill, each user can turn a built-in skill off for themselves, globally or for a conversation, on the skills page.

**The administrator's switch.** An administrator can switch a built-in skill off for the whole instance, for example to keep a deployment's prompts small. A skill switched off is offered to nobody, whatever each user has chosen, and shows as "Switched off for everyone" on the skills page. Switch skills on and off with the Instance switch beside each built-in skill on the skills page. The switch saves the instance setting `skills.disabled_builtin` (a list of skill names; empty by default, so every built-in skill is on):

- **Server mode:** only an administrator sees the switch and can save the setting. It is stored in the database and every change is recorded in the audit log (`spark.settings.instance.changed`). A change applies to each user's next message.
- **Personal mode:** the one local user is the administrator. The setting is saved to `config.yaml` under `skills:` as `disabled_builtin`.

## Tool Permissions

When the AI first uses a tool in a conversation, Spark prompts for permission with four options:

- **Deny** -- Block this tool call
- **Approve Once** -- Permit this single invocation only (not persisted)
- **Always (Conversation)** -- Approve this tool and all tools in the same category for the rest of this conversation
- **Always (Global)** -- Approve this tool and its category across all conversations

Conversation-level permissions are checked first, then global permissions. When you approve with either "Always" option, all tools in the same category are also approved. The categories are:

| Category | Tools |
|----------|-------|
| filesystem | read_file, write_file, list_directory, search_files, get_file_info, find_in_file, get_directory_tree |
| documents | read_word, read_excel, read_pdf, read_powerpoint, create_word, create_excel, create_powerpoint, create_pdf |
| archives | list_archive, extract_archive, create_zip |
| web | web_search, web_fetch |
| system_commands | run_command |
| email | send_email, draft_email |
| memory | store_memory, query_memory, list_memories, delete_memory |
| agents | spawn_agent, list_provider_models |
| core | get_current_datetime, get_tool_documentation |

To let a tool's first use run without prompting (**Auto-approve Tools** on the Settings page; an administrator's instance setting in server mode, for every user):

```yaml
tool_permissions:
  auto_approve: true
```

A tool the user has denied stays denied, `run_command` and `send_email` still prompt while their `require_approval` is on, and creating or updating a skill always prompts. The setting is read at each tool call, so a change applies on the next call.

### Unanswered prompts

A prompt nobody answers (it times out, the turn is stopped, or the page has gone) refuses that one call only. Nothing is stored, so the tool is asked about again at its next use. The model is told the prompt went unanswered, that the user may not have seen it, that nothing was run, and that this is not a restriction on the tool or its input. The server log records a WARNING naming the tool and the conversation, never the tool's input.

A prompt raised while another is on screen (agents running tools side by side) waits its turn in the page instead of replacing the first. A page in a background tab shows "(Permission needed)" in its title while a prompt waits.

### Stored denies and clearing them

**Deny** is stored for the conversation. A later call to the tool is refused without a prompt, and the model is told the user denied it earlier in this conversation, that it is not a restriction on the tool, its input or the SPARK instance, and that the user can allow it again from the conversation's tools panel. The server log records a WARNING "Tool <name> refused by a stored deny in conversation <id>".

The conversation's tools panel (**Conversation settings**, **Tools**) lists **Stored tool decisions**: each tool the owner allowed (**Always (Conversation)**) or denied in this conversation, with **Clear**. Clearing a decision makes the tool ask again at its next use. Decisions kept for all conversations (**Always (Global)**) are listed there too, read only. Only the conversation's owner sees and clears these, and only their own decisions; the clear is behind the page's CSRF protection.

Before this release an unanswered prompt was stored as a deny. Those stored denies stay until they are cleared from the tools panel.

## Per-Conversation Tool Control

In any conversation's settings (gear icon), the **Tools** tab lets you:

- Enable or disable individual embedded tools
- Enable or disable entire MCP servers
- View which tools are currently active

This allows you to tailor tool availability for specific conversations.

## Tool Result Handling

Tool results are automatically:

1. **Truncated** if they exceed `max_tool_result_tokens * 4` characters
2. **Indexed** in the conversation's vector store for RAG retrieval
3. **Recorded** in the `mcp_transactions` table with execution time and error status
4. **Streamed** to the UI as real-time status events
