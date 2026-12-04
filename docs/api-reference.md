# API Reference

Spark exposes a web API through FastAPI. All endpoints except authentication require a valid session cookie (`spark_session`).

Every POST, PUT, PATCH and DELETE must also send an `Origin` header naming the instance and the session's CSRF token in an `X-CSRF-Token` header (or a `csrf_token` form field); every request to `/stream/...` must send an `Origin` or `Referer` naming the instance. Spark's own pages do this for you: the token is in each page's `<meta name="csrf-token">`. A request that fails either check gets `403` with a `detail` message.

## Authentication

### GET /login

The sign-in page. Sets the `spark_login_csrf` cookie and the matching form field. If no sign-in code is live, a new one is shown in the terminal.

### POST /api/auth

Redeem a sign-in code and create a session. Each code works once, within `interface.login.code_ttl_seconds`.

**Form data:**
- `code` (string) -- The authentication code displayed in the terminal
- `csrf_token` (string) -- The token from the sign-in form

**Response:** Redirect to `/loading` with the session cookie set (`HttpOnly`, `SameSite=Strict`, `Secure` over HTTPS); `401` for a wrong, used or expired code; `429` while the address is locked out after repeated failures.

### GET /auto-login

Auto-login via URL query parameter. Used by browser auto-open on startup. The code is spent by its first use.

**Query params:**
- `code` (string) -- The authentication code

**Response:** Redirect to `/loading` with session cookie set, or redirect to `/login` on failure.

### POST /logout

End the session and clear its cookie. Needs the CSRF token.

**Response:** Redirect to `/login`.

## Conversations

### GET /conversations/api/list

List all active conversations.

**Response:**
```json
[
  {
    "id": 1,
    "name": "My Conversation",
    "model_id": "claude-sonnet-4-20250514",
    "created_at": "2026-03-15T10:00:00",
    "last_updated": "2026-03-15T12:00:00",
    "total_tokens": 5200,
    "is_favourite": 0
  }
]
```

### POST /conversations/api/create

Create a new conversation.

**Body:**
```json
{
  "name": "My Conversation",
  "model_id": "claude-sonnet-4-20250514",
  "instructions": "Optional custom system prompt",
  "web_search_enabled": false
}
```

**Response:**
```json
{
  "id": 1,
  "name": "My Conversation"
}
```

### DELETE /conversations/api/{conversation_id}

Soft-delete a conversation.

**Response:**
```json
{"status": "ok"}
```

### GET /conversations/api/search

Search conversations by keyword.

**Query params:**
- `q` (string) -- Search query

**Response:** Array of matching conversation objects (the caller's own and those shared with them).

## Sharing (server mode)

Every route that takes a conversation id answers `404` to someone who is not a member of the conversation and `403` to a member whose role does not allow the request. Reading (history, tool activity, agents, info, export, members) is open to every member; sending to the owner and contributors; settings, tools, links, rename, model, deletion, sharing and transfer to the owner. In personal mode the routes below answer `404`.

### GET /conversations/api/shared

The conversations shared with the caller: `{"conversations": [...], "unseen": N}`. Each carries `role` (`contributor` or `viewer`), `owner_name`, `is_new` (1 until opened) and the caller's own `is_favourite`.

### GET /conversations/api/people?q=

Active users whose name or email contains `q` (at least two characters), at most ten, never the caller: `[{"id": "<user id>", "name": "...", "email": "..."}]`.

### GET /conversations/api/{conversation_id}/members

`{"role": "<caller's role>", "members": [...]}`, owner first; each member has `user_guid`, `role`, `name`, `initials`, `colour` (1 to 6) and `is_me`.

### POST /conversations/api/{conversation_id}/members

The owner shares with a person or changes a member's role. Body: `{"user_id": "<user id>", "role": "viewer"}` to add someone, or `{"user_guid": "...", "role": "contributor"}` to change a member's role. Answers `{"status": "added" | "changed" | "unchanged", "members": [...]}`.

### DELETE /conversations/api/{conversation_id}/members/{user_guid}

The owner removes a person, or a member leaves (their own guid). Takes effect at once.

### POST /conversations/api/{conversation_id}/transfer

The owner hands the conversation to a member (`{"user_guid": "..."}`) or to a person added in the transfer (`{"user_id": "<user id>"}`); the previous owner becomes a contributor.

### GET /stream/conversation?conversation_id=

Server-sent events for everyone viewing a conversation, in both modes (personal mode on the app's own process): `ready` (`me`, the caller's guid, and the running `turn`, if any: `user_guid`, `name`, `stream_id`, `started_at`), `turn_started` (`user_guid`, `name`, `stream_id`), `delta` (`seq`, `text`), `tool` (`phase` `start`, `end` or `approval`, `tool_name`), `turn_finished` (`status`, `user_guid`, `stream_id`), `members_changed`, `member_removed`, `typing` (`user_guid`, `name`, `typing`: a member typing in the composer, or stopping; see `POST /stream/typing`); the stream ends with `removed` when the caller loses access and `deleted` when the conversation is deleted.

When the running turn is the caller's own (they came back to the conversation, or it runs in another tab), these follow to the caller's pages only:

- `turn_state`: `stream_id`, `started_at`, `activity` (`kind` `thinking`, `tool` with `tool_name`, or `compaction`), `agents` (`agent_id`, `agent_name`) and `prompts` (the held prompts, as `prompt` gives them), then `turn_text` (`stream_id`, `text`: the reply since the last tool started);
- `prompt`: a held tool permission prompt (`kind` `permission`, `request_id`, `stream_id`, `tool_name`, `params`) or agent model approval (`kind` `agent_model`, with `agent_name`, `task`, `suggested_model`, `available_models`, `justification`); `prompt_closed` (`request_id`) when it is answered or ends;
- `agent` (`phase` `start` or `end`, `agent_id`, `agent_name`) and `compaction` (`phase`).

A held prompt waits 10 minutes while no page of the sender's has the conversation open, and 120 seconds from the moment one is; then a tool permission is denied and an agent model approval takes the suggested model. A turn runs to its own end however long no page is open.

### POST /stream/typing

Tell the others watching a shared conversation that the caller is typing in its composer (server mode). Body: `{"conversation_id": 12, "typing": true}`, or `"typing": false` when they stop (cleared the box, sent, or left the page); anything else in the body is ignored, and the text typed is never sent on. Every page watching the conversation, on every replica, receives `typing` (`user_guid`, `name`, `typing`) on `GET /stream/conversation`; the caller's own pages ignore it. Answers 204. Only a member who may send is heard: 403 for a read-only member (nothing is sent on), 404 for a stranger, an unknown conversation and in personal mode. Checked for CSRF like every POST; nothing is stored and nothing is audited. The chat page sends at most one signal every three seconds while its user types, and lets another member's dots go after seven seconds without one.

### GET /stream/running

The conversations where a turn of the caller's is running: `{"conversations": [12]}` (the working marker of the Conversations page and the projects tree).

## Chat

### GET /chat/{conversation_id}/api/history

Get message history for a conversation.

**Response:**
```json
[
  {
    "id": 1,
    "role": "user",
    "content": "Hello",
    "token_count": 5,
    "timestamp": "2026-03-15T10:00:00"
  },
  {
    "id": 2,
    "role": "assistant",
    "content": "Hi! How can I help?",
    "token_count": 12,
    "timestamp": "2026-03-15T10:00:01"
  }
]
```

### GET /chat/{conversation_id}/api/info

The conversation's settings and token totals, with the caller's place in it: `my_role`, `may_send` (and `send_refusal`, the reason when they may not), `may_manage`, `sharing` (server mode), `shared`, the running turn's holder (`turn`: `user_guid`, `name`), `members` (the conversation's own members, as the Share dialog lists them) and `participants` (everyone who can read it, those who reach it through its project too). Each person: `user_guid`, `role`, `name`, `initials`, `colour` (1 to 6; the owner is 1) and `is_me`. The chat page names each message's sender from `participants`.

### POST /chat/{conversation_id}/api/send

Send a message without streaming. Body: `{"message": "...", "attachments": [12, 13]}`; `attachments` is optional, follows the same rules as on `POST /stream/chat`, and may stand without a message. In a shared conversation a read-only member is answered `403`, a sender who may not use the conversation's model `403`, and a send while another participant's turn runs `409` with `{"error": "Waiting for <name>'s turn to finish", "holder": {...}}`; `POST /stream/chat` answers the same way before it streams. In personal mode a send while an earlier one in the same conversation is still being answered is refused with `409` too. A body larger than the instance setting `chat.max_message_kb` (default 1024 KB) is refused with `413` and `{"error": "The message is too large. The limit is 1024 KB."}` before it is parsed or anything is stored; the same limit and answer apply to `POST /stream/chat`.

### GET /chat/{conversation_id}/api/export

Export a conversation in various formats.

**Query params:**
- `format` (string) -- `markdown`, `html`, `csv`, or `json`

**Response:** File download in the requested format.

## Streaming

### POST /stream/chat

Send a chat message and stream the turn as Server-Sent Events. The message travels in the JSON body:

```json
{"conversation_id": 12, "message": "...", "attachments": [12, 13]}
```

The whole body is held to `chat.max_message_kb` (an instance setting, default 1024 KB, 1 to 10240; see [Configuration](configuration.md#conversation-settings)). A body over it, by `Content-Length` or counted while reading, answers `413` with a JSON error that names the limit in KB (for example `{"error": "The message is too large. The limit is 1024 KB."}`), without echoing the message, before anything is parsed, stored or locked and before a model is called. The chat page shows that text.

- `conversation_id` (integer) -- The conversation ID (a string of digits is accepted too)
- `message` (string) -- The user message
- `attachments` (list of integers, or a comma-separated string, optional) -- Ids of the user's own files (uploaded first with `POST /files/api`), at most 20. Another user's id, or one that does not exist, answers 404 and nothing runs; ids that are not numbers answer 400. The message the model receives ends with a note naming each file by id and name (never its content):

  ```
  [Attached files: call read_my_file with the file id to read each one]
  - file 12: report.pdf
  ```

  Messages stored by 0.3.0rc43 and earlier open the note with `[Attached files: read them with the read_my_file tool]`; the chat page reads both into chips.

**A prompt is never sent in a URL.** Proxies, load balancers and web application firewalls refuse long URLs (limits of 2 to 8 KB are common, and some managed rule sets refuse a query string over 2 KB), and every URL is written in full to their access logs, whether the request is allowed or refused. A prompt can carry personal or confidential material, so it travels in the request body, which those logs do not record.

As every POST, the request needs the session's CSRF token in the `X-CSRF-Token` header (the chat page's fetch adds it), and it must come from the instance's own origin; a bearer API key needs no token. Before the stream starts it is refused with a JSON error:

| Status | When |
|--------|------|
| `400` | The body is not a JSON object, `conversation_id` is missing or not a whole number, `message` is not text, or `attachments` is not a list of file ids. The error never repeats what was sent. |
| `403` | The CSRF token or the origin is wrong (`{"detail": "..."}`), the member's role is read-only, or the sender may not use the conversation's model. Both refusals of a send are audited. |
| `404` | The conversation, or an attached file, is not the caller's to use. |
| `409` | Another participant's turn is running: `{"error": "Waiting for <name>'s turn to finish", "holder": {...}}`. In personal mode, an earlier message in the conversation is still being answered. |

**SSE Events:**

| Event | Data | Description |
|-------|------|-------------|
| `status` | `{"status": "processing", "stream_id": "..."}` | The turn started; `stream_id` names it for `/stream/cancel` and the prompt answers |
| `response` | `{"content": "...", "final": false}` | Reply text so far; the last one has `"final": true` with `usage`, `tool_calls`, `iterations` and `budget` |
| `reasoning` | `{"text": "..."}` | The model's reasoning, shown beside the reply |
| `tool_start` | `{"tool_use_id": "...", "tool_name": "...", "params": {...}}` | Tool invocation |
| `tool_complete` | `{"tool_use_id": "...", "tool_name": "...", "result": "...", "status": "success"}` | Tool result |
| `permission_request` | `{"request_id": "...", "tool_name": "...", "params": {...}}` | Tool permission prompt |
| `compaction_status` | `{"status": "start"}` or `{"status": "complete", "original_tokens": N, "new_tokens": N, "messages_rolled_up": N}` | Context compaction |
| `agent_start`, `agent_tool_call`, `agent_tool_result`, `agent_complete`, `agent_model_approval` | The agent's id, name and step | Sub-agent activity |
| `budget_exceeded` | The budget standing and a message | Refused at 100% of the monthly budget; nothing was stored |
| `cancelled` | `{"reason": "user"}` | The turn was stopped |
| `removed` | `{}` | The sender was removed from the conversation |
| `complete` | `{"status": "..."}` | The turn is over |
| `error` | `{"message": "..."}` | The turn failed |

The turn runs on when the page closes the stream (it is a background turn); a page that comes back follows it with `GET /stream/conversation`.

### GET /stream/chat

The chat stream as pages from 0.3.0rc82 and earlier opened it, with the message in the query string. It no longer starts a turn, in either mode: it answers with one event, `error` with `{"message": "Spark has been updated. Reload the page, then send your message again.", "reload": true}`, and closes. The query string is never read, logged or echoed, nothing is stored and no turn lock is taken. The path stays registered so that a page left open across an upgrade shows that message rather than failing.

### POST /chat/permission/respond

Respond to a tool permission request.

**Body:**
```json
{
  "request_id": "abc12345",
  "decision": "allowed",
  "stream_id": "<the turn's stream id>",
  "conversation_id": 12
}
```

`decision` is one of: `allowed` (always allow), `once` (allow this time), or `denied`. `stream_id` and `conversation_id` let a server with several replicas pass the answer to the replica running the turn; there, an id that is not the caller's running turn answers `404`. `POST /chat/agent/model-approve` (`request_id`, `model_id`) and `POST /chat/agent/cancel` (`agent_id`) take the same two fields.

### POST /stream/cancel

Stop a running turn and every agent of it, from any of the sender's pages: `{"stream_id": "...", "conversation_id": 12}`. On a server another user's turn, or one that has ended, answers `404`.

## Settings

### GET /settings

Render the settings page (HTML).

### POST /settings/api/save

Save settings changes.

**Body:** JSON object with the settings to update.

### POST /settings/api/lock

Set or update the settings lock password.

**Body:**
```json
{
  "password": "new-password",
  "current_password": "old-password"
}
```

### POST /settings/api/unlock

Verify the lock password.

**Body:**
```json
{
  "password": "the-password"
}
```

## MCP Servers

### GET /settings/mcp/api/list

List all configured MCP servers with connection status.

**Response:**
```json
[
  {
    "name": "my-server",
    "transport": "stdio",
    "enabled": true,
    "connected": true,
    "tool_count": 5
  }
]
```

### POST /settings/mcp/api/save

Save a new or updated MCP server configuration.

**Body:**
```json
{
  "name": "my-server",
  "transport": "stdio",
  "command": "npx",
  "args": ["-y", "@example/mcp-server"],
  "env": {},
  "auth_type": "none",
  "timeout": 30,
  "ssl_verify": true,
  "enabled": true
}
```

### POST /settings/mcp/api/test

Test an MCP server connection without saving it.

### POST /settings/mcp/api/toggle

Enable or disable a server: `{"name": "my-server", "enabled": false}`.

### GET /settings/mcp/api/{server_name}/config

One server's configuration, for editing.

### GET /settings/mcp/api/{server_name}/tools

The tools a server offers.

### POST /settings/mcp/api/{server_name}/tools/refresh

Re-list one server's tools, reconnecting it first if it has dropped. Answers `{"name", "status": "ok", "tools", "added", "removed", "changed"}`, the three change lists being tool names. A server that fails or times out keeps its old tools and answers 502 with `"status": "failed"` and an `error`; an unknown server answers 404. On a server this needs `spark.settings.instance` and is audited as `spark.mcp.tools.refreshed`.

### GET /settings/mcp/api/roles

The roles a server can be granted to (server mode's editor).

### DELETE /settings/mcp/api/{server_name}

Delete an MCP server configuration.

### Server mode

On a server these endpoints need `spark.settings.instance` (401 signed out, 403 without it) and work on the `mcp.servers` instance setting, never `config.yaml`:

- `transport` must be `http` or `sse`; a stdio server answers 400 with the reason.
- `name` is lower-case letters, digits, `-` and `_`.
- `roles` lists the roles the server is granted to (see `/api/roles`); an unknown role answers 400.
- `auth_token`, `basic_password` and `custom_headers` are written to the secrets store; an empty value keeps the stored one, and `clear_secrets` (a list of those field names) removes them. Responses never contain a credential: `config` and `list` report `secrets_set` instead.
- Toggling or deleting a server that does not exist answers 404; deleting a server removes its credentials.

## Memories

### GET /memories/api/list

List all memories.

**Query params:**
- `category` (string, optional) -- Filter by category
- `limit` (integer, default: 100) -- Maximum results

**Response:**
```json
{
  "memories": [
    {
      "id": 1,
      "content": "User prefers dark mode",
      "category": "preferences",
      "importance": 0.7,
      "created_at": "2026-03-15T10:00:00"
    }
  ],
  "total": 1
}
```

### GET /memories/api/stats

Get memory statistics.

**Response:**
```json
{
  "total": 25,
  "by_category": {
    "preferences": 5,
    "facts": 12,
    "projects": 8
  },
  "avg_importance": 0.55
}
```

### POST /memories/api/import

Import memories from a JSON file upload.

### GET /memories/api/export

Export all memories as JSON.

### DELETE /memories/api/{memory_id}

Delete a specific memory.

### DELETE /memories/api/all

Delete all memories (requires confirmation).

## Autonomous Actions

### GET /actions/api/list

List all actions (enabled and disabled).

### POST /actions/api/create

Create a new autonomous action.

**Body:**
```json
{
  "name": "Daily Summary",
  "description": "Generate a daily briefing",
  "prompt": "Summarise the latest developments...",
  "model_id": "claude-sonnet-4-20250514",
  "schedule_type": "recurring",
  "schedule_config": "{\"cron\": \"0 8 * * 1-5\"}",
  "context_mode": "fresh",
  "max_failures": 3,
  "max_tokens": 8192
}
```

### PUT /actions/api/{action_id}

Update an existing action.

### DELETE /actions/api/{action_id}

Delete an action.

### POST /actions/api/{action_id}/toggle

Enable or disable an action.

### GET /actions/api/{action_id}/runs

Get the run history for an action.

## Canned Prompts

Every route needs a signed-in user (401 signed out on a server) and every write the CSRF
token. Another user's prompt or folder that is not shared with you answers 404; one you see
without the right answers 403. System prompts and folders are changed only with the
`spark.canned_prompts.system` permission. See [Canned Prompts](canned-prompts.md).

### GET /canned-prompts

The management page.

### GET /api/canned-prompts

Everything the user sees, in three sections:

```json
{
  "server": true, "sharing": true, "can_manage_system": false,
  "limits": {"title": 200, "instructions": 20000, "folder_name": 100, "folder_depth": 3},
  "system": {"folders": [Folder], "prompts": [Prompt]},
  "mine": {"folders": [Folder], "prompts": [Prompt]},
  "shared": {"owners": [{"owner_guid": "...", "owner": "Rita", "prompts": [Prompt]}]}
}
```

- `Folder`: `id`, `name`, `parent_id`, `folders` (its subfolders) and `prompts`.
- `Prompt`: `id`, `title`, `instructions`, `folder_id`, `section` (`system`, `mine` or
  `shared`), `role` (`owner`, `modifier` or `reader`), `can_edit` (may change the title and
  instructions) and `can_manage` (may also move and delete it). Own prompts on a server
  carry `shared` (`{"everyone": role or null, "people": count}`); shared prompts carry
  `owner_guid` and `owner`.
- A section's `prompts` are those at its top level. Folders and prompts are sorted by name
  and title. `shared` is null in personal mode.

### POST /api/canned-prompts

Create a prompt: `title`, `instructions`, optional `folder_id`, and `system: true` for a
System prompt. **Response:** `{"status": "ok", "id": 12}`.

### GET /api/canned-prompts/preferences

The signed-in user's "Suggest canned prompts" preference: `{"suggest": true}` (on by
default).

### POST /api/canned-prompts/preferences

Turn the model's unprompted canned prompt suggestions on or off for the signed-in user:
`{"suggest": false}`. A server keeps it as the user's preference `canned_prompts.suggest`;
personal mode writes it to `config.yaml`. 400 unless `suggest` is true or false.

### GET /api/canned-prompts/{id}

One prompt: `id`, `title`, `instructions`, `folder_id` (null for a prompt shared with you),
`system` and `role`.

### PATCH /api/canned-prompts/{id}

Change `title` and/or `instructions` (owner or modifier).

### POST /api/canned-prompts/{id}/move

Move a prompt to `folder_id` (null for the top level) in its own section (owner).

### DELETE /api/canned-prompts/{id}

Delete a prompt and its shares (owner).

### GET /api/canned-prompts/{id}/shares

Who a prompt is shared with (owner, server only): `{"everyone": role or null, "people":
[{"user_guid", "name", "role"}]}`.

### POST /api/canned-prompts/{id}/share

Share with `everyone: true`, an active user by warden `user_id`, or change the role of an
existing share by `user_guid`; `role` is `reader` or `modifier`. **Response:** `{"status":
"ok", "outcome": "added" | "changed" | "unchanged"}`.

### POST /api/canned-prompts/{id}/unshare

Remove the everyone share (`everyone: true`) or one person's (`user_guid`).

### POST /api/canned-prompts/{id}/transfer

Give the prompt to the active user `user_id`; you keep a modifier share.

### POST /api/canned-prompts/folders

Create a folder: `name`, optional `parent_id`, and `system: true` for a System folder.

### PATCH /api/canned-prompts/folders/{id}

Rename a folder: `name`.

### POST /api/canned-prompts/folders/{id}/move

Move a folder and its contents to `parent_id` (null for the top level).

### DELETE /api/canned-prompts/folders/{id}?contents=move|delete

Delete a folder. One that holds prompts or folders answers **409** with
`{"error", "prompts", "folders", "choices": ["move", "delete"]}` until `contents` says to
move them to the folder's parent or delete them all. **Response:** `{"status": "ok",
"deleted_prompts": [ids]}`.

## Help

### GET /help

Render the built-in user guide (HTML).

### GET /help/api/search

Search help topics.

**Query params:**
- `q` (string) -- Search query

**Response:** Array of matching help topic objects.

## System

### GET /loading/api/status

Get the server initialisation status (available without authentication).

**Response:**
```json
{
  "ready": true,
  "error": false,
  "stage": "Ready"
}
```

### GET /health

Liveness probe for load balancers and container health checks. Answers 200 whenever the
process serves, with no dependency and no sign-in (personal and server mode).

```json
{"status": "ok", "version": "0.3.0"}
```

### GET /ready

Readiness probe. Answers 200 only when the database answers, the schema is at both Alembic
heads (Spark's and warden's) and the secrets store is readable; otherwise 503. It needs no
sign-in, and its body names each check as `ok` or `failed` and never carries a secret, URL,
host name or stack trace.

```json
{"status": "ready", "version": "0.3.0", "checks": {"database": "ok", "schema": "ok", "secrets": "ok"}}
```

### POST /api/heartbeat

Browser heartbeat to keep the server alive.

### GET /api/update-info

Get update availability information.

**Response:**
```json
{
  "available": true,
  "current_version": "0.1.0",
  "latest_version": "0.2.0",
  "release_url": "https://github.com/Cognisn/spark/releases/tag/v0.2.0",
  "install_method": "pip"
}
```

### POST /api/update

Apply an available update.
