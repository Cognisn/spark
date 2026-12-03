# Security

Spark includes multiple security layers to protect against prompt injection, unauthorised tool use, and configuration tampering.

## Prompt Inspection

The prompt inspection system scans user messages for security threats before they are sent to the LLM.

### Enabling

```yaml
prompt_inspection:
  enabled: true
  level: standard         # basic, standard, strict
  action: warn            # block, warn, sanitize, log_only
```

### Inspection Levels

| Level | Detection Methods |
|-------|-------------------|
| **basic** | Fast regex pattern matching only |
| **standard** | Patterns + suspicious keyword heuristics |
| **strict** | Patterns + keyword heuristics (with lower thresholds) |

### Threat Categories

| Category | Examples | Severity |
|----------|----------|----------|
| **Prompt injection** | "Ignore previous instructions", "Override system prompt", format string markers | High |
| **Jailbreak** | "DAN mode", "Enable developer mode", "Bypass safety filters" | High |
| **Code injection** | `exec()`, `eval()`, SQL injection patterns, shell injection | High |
| **PII** | Social Security numbers, credit card numbers, exposed API keys | Medium |
| **Suspicious keywords** | "jailbreak", "bypass", "unrestricted", "no limitations" | Low |

### Actions

| Action | Behaviour |
|--------|-----------|
| **block** | Reject the message entirely. The user sees a security warning. |
| **warn** | Flag the message but allow it through. A warning is logged. |
| **sanitize** | Attempt to remove the threatening content before processing. |
| **log_only** | Record the violation but take no action. |

For `warn` and `sanitize` modes, low-severity detections are logged without intervention while medium and high severity triggers the configured action.

### Violation Logging

All detected violations are recorded in the `prompt_inspection_violations` database table with:

- User GUID
- Violation type and severity
- Prompt snippet (first 200 characters)
- Detection method (level)
- Action taken
- Timestamp

## Tool Permissions

### Per-Conversation Permissions

When the AI first invokes a tool in a conversation, the user is prompted to approve or deny:

- **Allow Once** -- Permit this single invocation
- **Always Allow** -- Approve the tool and all tools in the same category
- **Deny** -- Block the tool and record the denial

Permissions are stored in the `conversation_tool_permissions` table and persist across sessions for the same conversation.

A prompt nobody answers (a timeout, a stopped turn, a closed page) refuses that one call and stores nothing; it is not a deny. A call refused by a stored deny tells the model it was the user's earlier choice in this conversation, not a restriction of the environment, and logs a WARNING with the tool name and conversation id (never the tool's input). The conversation owner can list and clear their own stored decisions from the conversation's tools panel (`GET /chat/<id>/api/tools/decisions` and `POST /chat/<id>/api/tools/decisions/clear`, both needing the conversation's manage capability, the clear behind CSRF). Denies stored by an unanswered prompt before this release stay until cleared.

#### When a prompt times out

A prompt waits for the user who sent the message, and only that user's pages count:

- **While none of their pages can be seen:** up to 10 minutes. A page counts only while the user can see it, so a tab in the background, a minimised browser window or a page they have closed does not count. The tab's title starts with "(Permission needed)" while a prompt waits behind it.
- **Once a page with the conversation open can be seen:** 2 minutes from that moment. The time runs on if the page is hidden again.

Each page tells Spark whether it can be seen: with the message it sends, when it opens the conversation's live view, and whenever that changes (`POST /stream/presence`, behind CSRF, for a conversation the user may read; nothing is stored or audited). In a shared conversation another member's pages never count, even when they report. A page that cannot say whether it can be seen (one opened before this release, or one whose script fails) counts as seen while it is open, as before. A prompt that times out refuses that one call, as above.

#### Notifications for a waiting prompt

A person who is working in another application can ask the browser to tell them when a prompt is waiting. It is off until they choose it: the **Alerts** button in the conversation's toolbar asks the browser for notification permission when it is clicked, and never on load or because a prompt arrived. The choice is kept in that browser (local storage) and nowhere on the server. When it is on and the browser has allowed it, a prompt that arrives while the page is hidden shows one notification titled "Permission needed" whose text is the tool's name and nothing else: never the tool's arguments, results, or any conversation text, so a lock screen or shared display shows no more than the tab's own title does. Clicking it brings the page forward. It closes when the prompt is answered or ends (on any of the person's pages) and when the page is seen again. Prompts queued behind another do not each notify while one notification is showing. Only the sender's pages are offered a prompt, so only they notify, in a shared conversation as in any other. If the browser blocks notifications, or does not have them (or the page is not on a secure connection), the button says so and nothing else changes.

### Category-Based Approval

Approving a tool with "Always Allow" also approves all tools in the same category:

- Approving `web_search` also approves `web_fetch`
- Approving `read_file` also approves `list_directory`, `search_files`, etc.

### Auto-Approve Mode

To let a tool's first use in a conversation run without the permission dialogue:

```yaml
tool_permissions:
  auto_approve: true
```

The setting is **Auto-approve Tools** on the Settings page. In server mode it is an instance setting: only an administrator can change it, and it applies to every user of the instance. It is read at each tool call, so a change applies on the next call without a restart. An auto-approved call is not stored as a permission, so switching the setting off asks again.

What still asks or refuses while it is on:

- A tool the user has denied, for the conversation or globally, stays denied.
- `run_command` and `send_email` ask every time while their `require_approval` is on.
- Creating or updating a skill (`create_skill`, `update_skill`) always asks.

This is convenient for trusted environments but removes most of the permission safety net.

### Action Tool Permissions

Autonomous actions have their own tool permission table (`action_tool_permissions`) separate from conversation permissions.

## Settings Lock

The Settings page can be password-protected to prevent unauthorised configuration changes.

### Setting a Lock

1. Go to **Settings**
2. Click the lock icon
3. Enter a password

### How It Works

- The password hash (SHA-256) is stored in the OS keychain via the konfig secrets backend
- When locked, settings cannot be modified without entering the password
- The lock can be removed by entering the current password

## Authentication

### Web UI Authentication

Spark uses one-time authentication codes for local browser access:

1. On startup, an 8-character alphanumeric code is generated
2. The code is logged to the terminal
3. The browser auto-opens with the code in the URL for automatic login
4. Manual login is available at `/login` if auto-login fails

Authentication codes are validated via SHA-256 hash comparison. Sessions are managed with cookies.

### Session Management

- Sessions have a configurable timeout (default: 60 minutes)
- Session IDs are stored as HTTP-only cookies with `SameSite=Lax`
- The `/auto-login` endpoint is used for browser auto-open on startup

### User GUID

Each Spark installation generates a unique user GUID stored in the OS keychain. This GUID:

- Associates conversations, memories, and actions with the user
- Is generated once on first use and reused across all sessions
- Falls back to "default" if keychain access is unavailable

## Secret Management

All sensitive values (API keys, passwords, database credentials) should use `secret://` URIs:

```yaml
connections:
  - id: work-claude
    name: Work Claude
    settings:
      kind: anthropic
      api_key: secret://connections.work-claude.api_key
```

Secrets are stored in the OS keychain and resolved at runtime. The config file never contains plaintext secrets. A model connection's credential is write-only: typed into the Connections form, it goes straight to the keychain (konfig's store on a server) and is shown afterwards only as set or not set. conduit refuses a connection whose credential is not a `secret://` reference.

## SSL/TLS

Enable HTTPS for the web interface:

```yaml
interface:
  ssl:
    enabled: true
    cert_file: /path/to/cert.pem
    key_file: /path/to/key.pem
    auto_generate: true           # Generate a self-signed cert if none provided
```

With `auto_generate: true`, Spark generates a self-signed certificate on startup. This provides encryption but browsers will show a certificate warning.

## Data Security

- **Database:** SQLite with WAL journal mode and foreign keys enabled. For network databases, credentials are stored as secrets.
- **Filesystem access:** Restricted to configured `allowed_paths` only
- **Tool results:** Large results are automatically truncated
- **Heartbeat shutdown:** The server automatically shuts down when no browser is connected (configurable)
