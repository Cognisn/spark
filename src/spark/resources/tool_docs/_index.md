# Spark Embedded Tools Documentation Index

This directory contains comprehensive documentation for all embedded tools available in Spark.

## Tool Categories

### Core Tools
| Tool | Description |
|------|-------------|
| `get_current_datetime` | Get current date/time in various formats and timezones |
| `get_tool_documentation` | Retrieve detailed documentation for any tool |
| `add_buttons` | Put buttons under your reply: action buttons that run one saved read or write call when clicked, toggles, open buttons and reply options |

### File System - Reading
| Tool | Description |
|------|-------------|
| `read_file` | Read text file contents with optional line limit |
| `list_directory` | List files and subdirectories |
| `search_files` | Search for files matching glob patterns |
| `get_file_info` | Get file metadata (size, type, dates) |
| `find_in_file` | Search for text patterns within a file |
| `get_directory_tree` | Get directory structure as visual tree |

### File System - Writing
| Tool | Description |
|------|-------------|
| `write_file` | Write content to a file (when write mode enabled) |

### Office Documents — Reading
| Tool | Description |
|------|-------------|
| `read_word` | Extract text from Word documents (.docx) |
| `read_excel` | Read Excel spreadsheet data (.xlsx) |
| `read_pdf` | Extract text from PDF documents |
| `read_powerpoint` | Extract content from PowerPoint presentations (.pptx) |

### Your Files (attachments)
| Tool | Description |
|------|-------------|
| `list_my_files` | List the files in your own file area, with their ids and keys |
| `read_my_file` | Read one of your own files by id (attachments and created documents) |
| `show_document` | Show a document in the preview pane beside the conversation: a link from one of your MCP servers, or a file by id |
| `create_chart` | Draw a chart (bar, line, area, scatter, pie, heatmap, treemap, Sankey, network, radar, funnel, box plot) from inline data or a CSV or Excel file, kept as an artefact |
| `create_diagram` | Draw a Mermaid diagram, kept as an artefact with a title |
| `create_table` | Show tabular results as a sortable, filterable table (inline rows, a CSV or Excel file, or an earlier tool result), downloadable as CSV or Excel, kept as an artefact |

Files attached in chat are named at the end of the message by file id: read them with `read_my_file` and the id. In server mode the document and archive tools take a key in the user's own file area, as `list_my_files` shows it, not an attachment's bare name.

### Office Documents — Creating (when read_write mode enabled)
| Tool | Description |
|------|-------------|
| `create_word` | Create Word documents with headings, tables, lists, images, formatting |
| `create_excel` | Create Excel workbooks with multiple sheets, headers, formulas, formatting |
| `create_powerpoint` | Create PowerPoint presentations with multiple slide layouts |
| `create_pdf` | Create PDF documents with headings, tables, lists, images, page layout |

### Archives
| Tool | Description |
|------|-------------|
| `list_archive` | List contents of ZIP/TAR archives |
| `extract_archive` | Extract archive contents (when extract mode enabled) |
| `create_zip` | Create a ZIP archive, with folders, from files, links, web addresses and text, for download |

### System Commands (when enabled)
| Tool | Description |
|------|-------------|
| `run_command` | Execute shell commands, CLI tools, and scripts on the host system |

### Web Search & Retrieval (when enabled)
| Tool | Description |
|------|-------------|
| `web_search` | Search the web using configured engine (DuckDuckGo, Brave, Google, Bing, SearXNG) |
| `web_fetch` | Fetch a URL and return clean, readable text content |

### Agents (when enabled)
| Tool | Description |
|------|-------------|
| `spawn_agent` | Spawn a sub-agent to work on an independent task |
| `list_provider_models` | List available models from the current provider |

### Projects
| Tool | Description |
|------|-------------|
| `create_project` | Create a project the user asked for, with its name, description and instructions (optionally a sub-project) |
| `suggest_project` | Suggest a project with a card (Create, Edit, Dismiss); once per conversation, never after Dismiss |
| `update_project` | Propose a change to a project the user owns, shown before and after, applied when they confirm |
| `move_conversation_to_project` | Propose moving this conversation into or out of a project, with who would gain or lose sight of it |

### Canned prompts
| Tool | Description |
|------|-------------|
| `propose_canned_prompt` | Propose a canned prompt on a card the user can edit, then Save or Dismiss; nothing is saved by the tool |
| `list_canned_prompts` | List the canned prompts the user can see (System, Mine, Shared) by title and folder |
| `recent_user_prompts` | Short excerpts of the user's own recent messages, to notice a request they keep repeating |

### Memory (always available)
| Tool | Description |
|------|-------------|
| `store_memory` | Store information for future conversations |
| `query_memory` | Search stored memories using semantic search |
| `list_memories` | List all stored memories with filtering |
| `delete_memory` | Remove outdated memories |

## Working with Large Files

When working with large files or datasets:

1. **Inspect before loading**: Use `get_file_info` to check file size first
2. **Use line limits**: `read_file` supports a `max_lines` parameter
3. **Search first**: Use `find_in_file` to locate relevant content before reading entire files
4. **Use tree view**: `get_directory_tree` gives a quick overview of project structure

## Documentation Format

Each tool documentation file follows a standard format:
- **Purpose**: What the tool does
- **Parameters**: Full parameter reference with types and defaults
- **Return Value**: Structure of the response
- **Handling Large Data**: Tool-specific guidance for large files
- **Examples**: Basic and advanced usage examples
- **Best Practices**: Recommended approaches
- **Common Pitfalls**: Issues to avoid
- **Related Tools**: Other tools that work well together
