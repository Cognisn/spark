# Configuration

Spark uses [cognisn-konfig](https://pypi.org/project/cognisn-konfig/) for settings, secrets, and logging. Configuration is loaded from a YAML file and can be overridden with environment variables.

## Config File Location

The config file is created automatically on first run at the platform-specific config directory.

| Platform | Config Path |
|----------|-------------|
| macOS | `~/Library/Application Support/spark/config.yaml` |
| Linux | `~/.config/spark/config.yaml` |
| Windows | `%APPDATA%\spark\config.yaml` |

## Data and Log Locations

| Platform | Data Directory | Log Directory |
|----------|---------------|---------------|
| macOS | `~/Library/Application Support/spark/` | `~/Library/Logs/spark/` |
| Linux | `~/.local/share/spark/` | `~/.local/state/spark/logs/` |
| Windows | `%APPDATA%\spark\` | `%LOCALAPPDATA%\spark\logs\` |

The SQLite database (`spark.db`) is stored in the data directory by default.

## Environment Variables

Any setting can be overridden using environment variables with the `SPARK__` prefix. Nested keys use double underscores as separators:

```bash
# Override database host
export SPARK__DATABASE__HOST=localhost

# Override logging level
export SPARK__LOGGING__LEVEL=DEBUG

# Override interface host
export SPARK__INTERFACE__HOST=0.0.0.0
```

An on/off setting accepts `true` or `false`, `1` or `0`, `yes` or `no`, and `on` or `off`, in any case (for example `SPARK__INTERFACE__OPEN_BROWSER=false`). Any other value is refused with an error naming the setting.

## Secrets Management

API keys and passwords can be stored securely using `secret://` URIs in the config file. The konfig secrets backend uses the OS keychain:

- **macOS:** Keychain Access
- **Windows:** Windows Credential Locker
- **Linux:** Secret Service (GNOME Keyring / KDE Wallet)

```yaml
connections:
  - id: work-claude
    name: Work Claude
    settings:
      kind: anthropic
      api_key: secret://connections.work-claude.api_key
```

When Spark encounters a `secret://` URI, it resolves the value from the keychain. Secrets entered via the Settings UI are automatically stored in the keychain: a connection's credential as `connections.<id>.<field>`.

## Settings Managed by the Deployment (Server Mode)

A hosted deployment can own some instance settings, so that no one in Spark can see or change them, administrators included. It lists them in its start-up configuration as `deployment.locked_keys`, in `config.yaml` or the AWS settings document:

```yaml
deployment:
  locked_keys:
    - mail.smtp.*            # every instance setting under mail.smtp.
    - conversation.max_tool_iterations
```

or as `SPARK__DEPLOYMENT__LOCKED_KEYS=mail.smtp.*,conversation.max_tool_iterations`. Each entry is an exact instance setting key or a group prefix ending in `.*`. Entries are matched against the settings Spark knows, so a setting added in a later release can be locked without a code change.

**Where a locked value comes from.** A plain setting is read from the same start-up configuration, at its own dotted path (`mail.smtp.host` under `mail: smtp: host:`, or `SPARK__MAIL__SMTP__HOST`). A secret is read from the konfig secrets store under its usual name (`mail.smtp.password` as `mail_smtp_password`). A value stored in the database for a locked key is ignored; start-up logs the ignored keys once, by name.

**Start-up checks.** Spark refuses to start, naming every problem by key and never showing a value, when an entry is not a setting, names a setting that cannot be locked, is malformed, or is a prefix that matches no instance setting; when a locked setting has no value or an invalid one (a locked value is never replaced by the default); and when `deployment.locked_keys` is set in personal mode. Start-up settings, user preferences and the settings other pages manage (`mcp.servers`, `skills.disabled_builtin`, `buttons.tool_classes`, `buttons.disabled_tools`) cannot be locked. An empty or absent list locks nothing.

**What people see.** The Administration settings pages leave a locked setting out and show "Managed by your provider" in its place (a group or section whose settings are all locked shows only that line). The settings API leaves locked keys out of what it returns, including which secrets are set. A request that names a locked key, from any role, is refused with `403 {"detail": "managed by your provider", "keys": [...]}`, nothing in it is saved, and each refused key is audited as a failed `spark.settings.instance.changed` or `spark.settings.secret.changed` event naming the key, never a value. User bundles carry user preferences only, so a locked setting never travels in one.

**For Spark code.** Read a locked setting through the settings accessor as any other (`spark.instance_settings.get(key)`): it answers with the deployment's value. To ask about the lock, use `spark.instance_settings.is_locked(key)` (whether the deployment owns a key) and `spark.instance_settings.locked_keys()` (every locked key, exact, as a frozenset; empty in personal mode). Every writer of instance settings and secrets refuses a locked key with `spark.instance_settings.locks.LockedSettingError`.

## Complete Configuration Reference

### Logging

```yaml
logging:
  level: INFO                    # DEBUG, INFO, WARNING, ERROR, CRITICAL
  format: text                   # text or json
  retention_runs: 10             # Number of historical log directories to keep
  max_file_size_mb: 50           # Rotate log file at this size
  max_files_per_run: 3           # Rotated files per run directory
  console_output: auto           # auto, stderr, or none
```

Spark creates a new log directory for each run inside the platform log directory. Old run directories are pruned based on `retention_runs`.

### Database

```yaml
database:
  type: sqlite                   # sqlite, mysql, postgresql, mssql
  path: spark.db                 # SQLite file path (relative to data dir)
  # host: localhost              # For mysql/postgresql/mssql
  # port: 5432
  # name: spark
  # user: spark
  # password: secret://db_password
```

SQLite is the default and requires no additional configuration. For other databases, install the appropriate extra (see [Getting Started](getting-started.md)).

### Web Interface

```yaml
interface:
  host: 127.0.0.1               # Bind address (use 0.0.0.0 for network access)
  port: 0                       # 0 picks a random free port each launch; set a
                                # fixed port for a headless/reverse-proxy setup.
                                # Override with SPARK__INTERFACE__PORT
  open_browser: true            # Auto-open the browser at startup. Set false for
                                # a headless run. Override with
                                # SPARK__INTERFACE__OPEN_BROWSER
  ssl:
    enabled: false
    cert_file: /path/to/cert.pem
    key_file: /path/to/key.pem
    auto_generate: true          # Generate self-signed cert if none provided
  session_timeout_minutes: 60   # End a session after this much inactivity (0 = never)
  session_max_age_hours: 24     # End a session this long after sign-in (0 = never)
  login:
    code_ttl_seconds: 300       # A sign-in code works once, within this time
    max_failures: 5             # Failed sign-ins allowed per address...
    failure_window_seconds: 300 # ...within this window...
    lockout_seconds: 900        # ...before the address is locked out this long
  allowed_origins: []           # Further origins allowed to change state, for
                                # example ["https://spark.example.com"] behind a
                                # reverse proxy
  browser_heartbeat:
    enabled: true
    interval_seconds: 30
    miss_threshold: 3            # Shutdown after N missed heartbeats
```

The port is randomly chosen on each startup. In personal mode the browser heartbeat monitor shuts down the server when no browser tabs are connected (after `miss_threshold` consecutive missed heartbeats at `interval_seconds` intervals). A server never runs it, whatever `browser_heartbeat.enabled` says.

#### Sign-in and request checks

The sign-in code is shown in the terminal at start-up and carried by the link Spark opens in your browser. Each code works once and expires after `login.code_ttl_seconds`; if it has been used or has expired, reload the sign-in page and the terminal shows a new one. An address that fails `login.max_failures` times within `login.failure_window_seconds` is refused, even with the right code, for `login.lockout_seconds`.

Spark accepts a state-changing request (POST, PUT, PATCH or DELETE) or an event stream only from its own pages: the browser's `Origin` (or `Referer`) must be the address Spark is served at, and state-changing requests must carry the session's CSRF token. A loopback address accepts `127.0.0.1`, `localhost` and `[::1]` alike. When `host` is `0.0.0.0`, the address in each request's `Host` header counts as Spark's own. Behind a reverse proxy, add the public address to `allowed_origins`. Anything else is refused with a 403 that says which check failed.

#### Theme Persistence

```yaml
interface:
  theme: device                  # device (follow the device), light or dark — persists across restarts
```

The selected theme is saved to `config.yaml` when changed via the UI toggle, so it persists across application restarts.

### Connections

```yaml
connections:
  - id: bedrock-sydney
    name: Bedrock (Sydney)
    settings:
      kind: bedrock
      region: ap-southeast-2
      auth: {mode: credential_chain, profile: default}
    residency: {scopes: [local, in_region], regions: [ap-southeast-2]}
  - id: home-ollama
    name: Home Ollama
    settings:
      kind: ollama
      base_url: http://127.0.0.1:11434
    models:
      - {id: "llama3.1:8b", enabled: true, tier: standard}
```

Each entry is one named model connection: its id, display name, conduit's settings for
the service (`kind` and the service's fields, every credential a `secret://`
reference), an optional residency policy and an optional list of the models it offers.
Personal mode keeps connections here and edits them in **Settings > Connections**; a
server keeps them in the database. See [Connections](connections.md) for every service's
fields. The 0.2 `providers` section is converted into this one on the first start of
0.3.0 and then removed.

### Conversation Settings

```yaml
conversation:
  rollup_threshold: 0.3           # Compact at 30% of context window
  rollup_summary_ratio: 0.3       # Compress to 30% of original size
  emergency_rollup_threshold: 0.95 # Force compaction at 95%
  max_tool_iterations: 25         # Max tool use loops per message
  max_tool_result_tokens: 4000    # Max tokens per tool result
  global_instructions: |          # Prepended to all conversations
    You are a helpful AI assistant.
  prompt_caching: true            # Cache system prompts to reduce input costs

chat:
  max_message_kb: 1024            # Largest chat message request body, in KB (1 to 10240)
```

#### Message Size

`chat.max_message_kb` limits the request body of one chat send: `POST /stream/chat` (the chat page) and `POST /chat/{id}/api/send`. The body holds the message as JSON, so the limit is on its size in bytes. A body over it is refused with `413` and an error that names the limit in KB, before the body is parsed, anything is stored or a model is called, and the chat page shows that text. The limit is read on every request. It does not cover attachments (`files.max_upload_mb`) or the model's own context limit.

- **Personal mode:** read from `config.yaml` (or `SPARK__CHAT__MAX_MESSAGE_KB`), or set on the Settings page under Conversation.
- **Server mode:** an instance setting, changed by administrators on Administration, Instance settings, Conversation (or through `POST /settings/api/instance`), audited like the other instance settings. A change applies to the next send on every replica, without a restart. The default is 1024 KB.

#### Prompt Caching

When enabled (default: on), Spark asks the model service to cache the tool definitions, the system prompt (with any skills loaded in the conversation) and the conversation's history across requests, to reduce input token costs: each call of a tool loop, and each later turn, reads what the call before it sent from the cache. What changes every turn (the date and time, retrieved and knowledge graph context, attached files and button clicks) is sent after the cached part, in the turn context (see [What each model call sends](conversations.md#what-each-model-call-sends-and-prompt-caching)). conduit applies it where its catalogue says the model supports prompt caching; cache reads and writes are recorded apart (see [Metering](metering.md)). Chat turns, scheduled actions, sub-agents, debates and panels cache when the setting is on; compaction summaries and knowledge extraction never do. On a server, a change to this setting applies to the next model call without a restart.

The setting can be overridden per conversation in the conversation settings panel.

### Context Limits

The 0.2 `context_limits` section is no longer read. Each model's context window and
output limit come from conduit's catalogue, or from the declaration saved for a model
the catalogue lacks (see [Connections](connections.md#declaring-a-model-the-catalogue-lacks)).

### Prompt Inspection

```yaml
prompt_inspection:
  enabled: false
  level: standard                # basic, standard, strict
  action: warn                   # block, warn, sanitize, log_only
```

See [Security](security.md) for details.

### Tool Permissions

```yaml
tool_permissions:
  auto_approve: false            # If true, a tool's first use runs without asking
```

With `auto_approve` on, the first use of a tool in a conversation runs without the permission dialogue, for every user of the instance. Nothing is stored, so switching it off asks again. A tool the user has denied (for the conversation or globally) stays denied, `run_command` and `send_email` still ask while their `require_approval` is on, and creating or updating a skill always asks.

- **Server mode:** an instance setting; only an administrator can change it (Settings, Security), and the change applies on the next tool call of every user.
- **Personal mode:** saved to `config.yaml`; the change applies on the next tool call.

### Embedded Tools

```yaml
embedded_tools:
  filesystem:
    enabled: true
    mode: read                   # read or read_write
    allowed_paths: []            # List of accessible directory paths

  documents:
    enabled: true
    mode: read
    max_file_size_mb: 50

  archives:
    enabled: true
    mode: list                   # list or extract

  web:
    enabled: true
    search_engine: duckduckgo    # duckduckgo, brave, google, bing, searxng
    brave_api_key: ""
    google_api_key: ""
    bing_api_key: ""
    searxng_url: ""
```

#### System Commands

```yaml
embedded_tools:
  system_commands:
    enabled: false                 # Disabled by default — must be explicitly enabled
    timeout: 30                    # Default timeout per command (seconds)
    max_timeout: 300               # Maximum allowed timeout
    max_output_chars: 50000        # Truncate output beyond this
    blocked_commands: []            # Additional commands to block (e.g. rm, shutdown)
    require_approval: true         # Always prompt before running
```

OS-aware execution: uses zsh on macOS, bash on Linux, cmd.exe on Windows. Dangerous commands (mkfs, fdisk, dd, format) are always blocked regardless of configuration.

#### Email

```yaml
embedded_tools:
  email:
    enabled: false                 # Disabled by default — requires SMTP configuration
    host: smtp.gmail.com
    port: 587
    username: you@gmail.com
    password: secret://email_password    # Stored in OS keychain
    sender: you@gmail.com
    use_tls: true
    max_attachment_mb: 25
    require_approval: true         # Always prompt before sending
```

Passwords are stored securely in the OS keychain via the secrets backend. Use the **Test Email Connection** button in Settings to verify your SMTP settings.

#### Agents

```yaml
embedded_tools:
  agents:
    enabled: false                 # Disabled by default
    default_mode: orchestrator     # orchestrator or chain
    model_selection: same          # same or auto_select
    max_concurrent: 5              # Maximum concurrent sub-agents
    max_iterations: 15             # Max tool iterations per agent
```

See [Tools](tools.md) and [Web Search](web-search.md) for details.

### Files

```yaml
files:
  # root: /var/lib/spark/files   # storage root (required in server mode)
  quota_mb: 1024                 # per user; 0 means no limit
  max_upload_mb: 50              # largest single upload; 0 means no limit
```

Where the two limits are set depends on the mode:

- **Personal mode:** `files.quota_mb` and `files.max_upload_mb` are read from `config.yaml` (or `SPARK__FILES__QUOTA_MB` and `SPARK__FILES__MAX_UPLOAD_MB`). Without a quota setting a personal install has no quota.
- **Server mode:** both are instance settings, kept in the database and changed by administrators on the Settings page (or through `POST /settings/api/instance`). A change applies to the next upload, project resource, project transfer and bundle import on every replica, without a restart. `config.yaml` and `SPARK__FILES__...` environment variables are not read for them; until an administrator sets one, the defaults are 1024 MB per user and 50 MB per upload. `files.root` remains a start-up setting.

The quota counts every file in a user's area, including a project's resources (charged to the project's owner) and chat attachments.

### Rendering

```yaml
rendering:
  # browser: /path/to/chrome   # Chrome, Chromium or Edge; otherwise an installed one is found
  sandbox: true                # the browser's own sandbox; the container image sets false
  time_limit: 30               # seconds for one chart or diagram image
```

Spark draws charts and diagrams as images for the documents it writes with a headless browser. Personal mode needs Chrome, Chromium or Edge installed (or `rendering.browser` pointing at one); the container image carries Chromium. See [Rendering charts and diagrams](deployment/rendering.md) for how the browser is confined.

### Skills

```yaml
skills:
  disabled_builtin: []   # names of built-in skills switched off for every user
```

`disabled_builtin` lists the built-in skills (`charts`, `mermaid-diagrams`, `projects`, `tables-and-buttons`) an administrator has switched off for the instance. The default is empty: every built-in skill is on. A listed skill is not offered to any user's model, whatever the user has chosen. Set it with the Instance switch on the skills page (see [Built-in skills](tools.md#built-in-skills)); on a server it is an instance setting in the database, changed by administrators only and audited.

### Default Model

```yaml
default_model:
  model_id: home-ollama/llama3.1:8b   # Pre-selected model, as <connection id>/<model id>
  mode: default                  # default = pre-selected, mandatory = locked
```

### MCP Servers

```yaml
mcp:
  servers:
    - name: example-server
      transport: stdio           # stdio, http, sse
      command: npx
      args: ["-y", "@example/mcp-server"]
      env:
        API_KEY: secret://example_api_key
      auth_type: none            # none, bearer, api_key, basic, custom
      timeout: 30
      ssl_verify: true
```

See [MCP Integration](mcp-integration.md) for full details.

### Autonomous Actions

```yaml
autonomous_actions:
  enabled: false
  max_concurrent: 3

daemon:
  enabled: false
  pid_file: spark_daemon.pid
  heartbeat_interval: 30
```

See [Autonomous Actions](autonomous-actions.md) for details.

### Voice

Text-to-speech for voice mode. The browser synthesiser is the default and
remains the fallback whenever ElevenLabs is unavailable. See [Voice](voice.md).

```yaml
voice:
  # "browser" (default, offline, robotic) or "elevenlabs" (natural)
  engine: browser

  elevenlabs:
    # Stored in the OS keychain, never written to config.yaml
    api_key: ""
    # eleven_flash_v2_5 (fast, half price) | eleven_multilingual_v2 | eleven_v3
    model_id: eleven_flash_v2_5
    # Used by chat, and as the fallback for any debate/panel agent with no voice
    default_voice_id: ""
    # Local guard against runaway spend. 0 means unlimited
    monthly_character_cap: 100000
    # Cached audio replays for free — the same text is never billed twice
    cache_enabled: true
    cache_max_mb: 200

  # Voice-mode behaviour in debate and panel
  interaction_mode: listen_along   # listen_along | immersive | listen_only
```

| Key | Default | Description |
|-----|---------|-------------|
| `voice.engine` | `browser` | Speech engine. `elevenlabs` requires an API key |
| `voice.elevenlabs.api_key` | `""` | Stored in the OS keychain |
| `voice.elevenlabs.model_id` | `eleven_flash_v2_5` | Flash is fastest and half price |
| `voice.elevenlabs.default_voice_id` | `""` | Chosen in Settings from the premade voices |
| `voice.elevenlabs.monthly_character_cap` | `100000` | `0` means unlimited |
| `voice.elevenlabs.cache_enabled` | `true` | Cache audio by content hash |
| `voice.elevenlabs.cache_max_mb` | `200` | Cache size cap, least-recently-used eviction |
| `voice.interaction_mode` | `listen_along` | Debate/panel microphone behaviour |

### Token Management

No code reads this section; it is listed because the default `config.yaml` still carries it. Usage limits are monthly credit allowances on a server's metered connections (see [Metering](metering.md)).

```yaml
token_management:
  enabled: false
  limit: 1000000               # Max tokens per rolling window
  window_hours: 24             # Rolling window duration
```
