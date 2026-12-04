# Development

This guide covers contributing to Spark, project structure, testing, and releasing.

## Prerequisites

- Python 3.12 or later
- Git

## Setting Up a Development Environment

```bash
# Clone the repository
git clone https://github.com/Cognisn/spark.git
cd spark

# Create a virtual environment
python -m venv .venv
source .venv/bin/activate   # macOS/Linux
# .venv\Scripts\activate    # Windows

# Install in development mode with dev dependencies
pip install -e ".[dev]"
```

## Project Structure

```
spark/
├── src/spark/
│   ├── __init__.py
│   ├── _version.txt                  # Version file (read by hatchling)
│   ├── launch.py                     # Entry point
│   ├── core/
│   │   ├── application.py            # Bootstrap and lifecycle
│   │   ├── conversation_manager.py   # Central orchestration
│   │   ├── context_compaction.py     # LLM-driven summarisation
│   │   ├── updater.py                # GitHub update checker
│   │   └── user_guid.py              # Persistent user identifier
│   ├── web/
│   │   ├── server.py                 # FastAPI app creation and startup
│   │   ├── auth.py                   # Sign-in codes and the authenticator interface
│   │   ├── session.py                # Session management
│   │   ├── security.py               # Origin and CSRF request guard
│   │   ├── ssl_utils.py              # Self-signed certificate generation
│   │   ├── endpoints/
│   │   │   ├── auth.py               # Login and auto-login
│   │   │   ├── main_menu.py          # Dashboard / home
│   │   │   ├── conversations.py      # Conversation CRUD
│   │   │   ├── chat.py               # Chat page and message API
│   │   │   ├── streaming.py          # SSE streaming endpoint
│   │   │   ├── settings.py           # Settings page and API
│   │   │   ├── memories.py           # Memory management
│   │   │   ├── actions.py            # Autonomous action management
│   │   │   ├── mcp_servers.py        # MCP server configuration
│   │   │   └── help.py               # Built-in user guide
│   │   ├── templates/                # Jinja2 HTML templates
│   │   └── static/
│   │       ├── css/                  # base.css, cognisn.css
│   │       ├── js/                   # ui.js, chat.js, sse-client.js
│   │       └── fonts/                # Syne, DM Sans, Nesobrite
│   ├── connections/
│   │   ├── model.py                  # Connection, the nine services, residency defaults
│   │   ├── store.py                  # Database (server) and config.yaml (personal) stores
│   │   ├── runtime.py                # One per process: conduit loop and providers
│   │   ├── service.py                # A model on a connection, through conduit's sync facade
│   │   ├── catalogue.py              # conduit's catalogue plus SPARK's overlay rows
│   │   ├── discovery.py              # Model discovery and the models view
│   │   ├── usage.py                  # Event sink: usage rows from conduit's events
│   │   └── upgrade.py                # 0.2 providers to connections
│   ├── usage/
│   │   ├── credits.py                # Credits per call (weights, base rate, tiers)
│   │   └── budgets.py                # Monthly allowances, the 80% warning, the 100% stop
│   ├── tools/
│   │   ├── registry.py               # Tool assembly and dispatch
│   │   ├── filesystem.py             # File read/write/search tools
│   │   ├── documents.py              # Word/Excel/PDF/PowerPoint
│   │   ├── archives.py               # ZIP/TAR listing and extraction
│   │   ├── web.py                    # Web search and fetch
│   │   ├── memory_tools.py           # Memory CRUD tools
│   │   └── datetime_tool.py          # Current date/time
│   ├── mcp_integration/
│   │   └── manager.py                # MCP server connection manager
│   ├── safety/
│   │   ├── inspector.py              # Prompt inspection engine
│   │   └── patterns.py               # Attack pattern definitions
│   ├── db/
│   │   ├── engine.py                 # Async Database (psycopg 3 pool / aiosqlite), transactions
│   │   ├── bridge.py                 # SyncDatabase: the bridge for worker threads
│   │   ├── dialect.py                # Placeholders, upsert, RETURNING
│   │   ├── loop.py                   # Selector loop, loop thread
│   │   ├── migrate.py                # Alembic chain, legacy upgrade, head checks
│   │   └── standalone.py             # Database for processes without a loop
│   ├── migrations/                   # Alembic environment and revisions (0001 = 0.2.0)
│   ├── database/                     # Async repositories (one module per area)
│   │   ├── conversations.py          # Conversation CRUD
│   │   ├── messages.py               # Message CRUD, compaction
│   │   ├── memories.py               # Memory CRUD
│   │   ├── autonomous_actions.py     # Action CRUD
│   │   ├── conversation_links.py     # Conversation linking
│   │   ├── mcp_ops.py                # MCP transaction recording
│   │   ├── tool_permissions.py       # Tool permission CRUD
│   │   ├── usage.py                  # Token usage tracking
│   │   ├── files.py                  # Conversation file attachments
│   │   └── context_index.py          # Vector index storage
│   ├── index/
│   │   ├── embeddings.py             # Sentence-transformer model
│   │   ├── memory_index.py           # Persistent memory index
│   │   └── vector_index.py           # Conversation vector index
│   ├── scheduler/
│   │   ├── runner.py                 # APScheduler action scheduler
│   │   ├── executor.py               # Single action executor
│   │   └── creation_tools.py         # AI-assisted action creation
│   ├── daemon/
│   │   ├── tray.py                   # System tray daemon
│   │   ├── manager.py                # Daemon lifecycle management
│   │   └── app.py                    # Daemon entry point
│   └── resources/
│       ├── config.yaml.template      # Default configuration template
│       └── tool_docs/                # Markdown tool documentation
│           ├── _index.md
│           ├── read_file.md
│           ├── web_search.md
│           └── ...
├── tests/
├── docs/
├── pyproject.toml
├── CLAUDE.md
├── README.md
├── LICENSE
└── CHANGELOG.md
```

## Code Style

The project uses:

- **black** for code formatting (line length: 100, target: Python 3.12)
- **isort** for import sorting (profile: black)
- **mypy** for type checking (lenient mode -- `ignore_missing_imports: true`)

```bash
# Format code
black src/ tests/

# Sort imports
isort src/ tests/

# Type check
mypy src/spark/
```

## Testing

```bash
# Run all tests
pytest

# Run with coverage
pytest --cov=spark --cov-report=term-missing

# Run a specific test file
pytest tests/test_conversation_manager.py

# Run with verbose output
pytest -v
```

Test configuration is in `pyproject.toml`:

- Test paths: `tests/`
- Async mode: `auto` (via pytest-asyncio)
- Timeout: 60 seconds per test
- Output: verbose with short tracebacks

## Adding a Model Service

Model services are conduit's, reached only through `spark.connections`; no provider SDK
is imported anywhere else in Spark. A new service needs:

1. An adapter in conduit (a provider kind and its settings model), or one already
   there (see conduit's [providers guide](https://github.com/Cognisn/conduit/blob/release/v0.1.0/docs/guides/providers.md)).
2. A `Service` entry in `spark.connections.model.SERVICES` mapping it onto the conduit
   kind, with its default residency.
3. Its form fields in `FORMS` in `spark.web.endpoints.connections`, at the dotted paths
   of conduit's settings for the kind.
4. Its conduit extra in the `cognisn-conduit` dependency in `pyproject.toml`.

Tests use conduit's stub provider (`tests/model_helpers.py`); the default suite makes no
live model call.

## Adding a New Built-in Tool

1. Create `src/spark/tools/your_tool.py`
2. Define tool schema as a list of dicts with `name`, `description`, and `inputSchema`
3. Implement `get_tools()` and `execute()` functions
4. Register in `registry.py::get_builtin_tools()` and `execute_builtin_tool()`
5. Add tool documentation in `resources/tool_docs/your_tool.md`
6. Add the tool name to the appropriate category in `conversation_manager.py::_TOOL_CATEGORIES`

## Building

```bash
# Install build tools
pip install build twine

# Build source distribution and wheel
python -m build

# Verify the build
twine check dist/*
```

## Releasing

1. Update the version in `src/spark/_version.txt`
2. Update `CHANGELOG.md`
3. Build: `python -m build`
4. Upload to PyPI: `twine upload dist/*`
5. Create a GitHub release with the version tag
6. Optionally build PyApp binaries for each platform

## Dependencies

### Core Runtime

| Package | Purpose |
|---------|---------|
| cognisn-konfig | Settings, secrets, logging |
| fastapi, uvicorn | Web server |
| opentelemetry-api | Pinned below 1.46: fastapi 0.165.1 calls it in a way 1.46.0 rejects, so every request fails; lift when fastapi or opentelemetry fixes it |
| jinja2 | Template rendering |
| sse-starlette | SSE streaming |
| httpx, aiohttp | HTTP clients |
| pyyaml | Config file parsing |
| tiktoken | Token counting |
| cryptography | SSL certificate generation |

### Model Services

| Package | Provides |
|---------|----------|
| cognisn-conduit, with its `anthropic`, `bedrock`, `bedrock-mantle`, `gemini`, `konfig`, `mcp`, `ollama` and `openai` extras | Every model service, the catalogue, residency checks, usage events, MCP client, skills and compaction layers; the extras bring each service's SDK |

### Tools and Features

| Package | Purpose |
|---------|---------|
| mcp | Model Context Protocol |
| python-docx, openpyxl, python-pptx, pdfplumber | Document reading |
| sentence-transformers, numpy | Embeddings and vector search |
| beautifulsoup4, markdownify | Web content parsing |
| APScheduler | Action scheduling |
| pystray, Pillow | System tray daemon |

### Database Drivers

| Package | Database |
|---------|----------|
| aiosqlite | SQLite (personal mode) |
| psycopg[binary,pool] | PostgreSQL (server mode) |
| alembic | Schema migrations |
