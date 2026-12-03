# MCP Integration

Spark supports the [Model Context Protocol (MCP)](https://modelcontextprotocol.io/) for connecting external tool servers. MCP tools appear alongside built-in tools and can be used in any conversation.

Spark reaches MCP servers through conduit's MCP client (`cognisn-conduit[mcp]`, over the official MCP SDK), on the same conduit loop the model connections use. Spark keeps its own policy above it: which servers a user may use, approvals, the audit trail, and the untrusted-content framing and inspection of every result.

## Overview

```mermaid
graph LR
    Spark[Spark]
    Spark -->|stdio| S1[MCP Server A]
    Spark -->|HTTP| S2[MCP Server B]
    Spark -->|SSE| S3[MCP Server C]

    S1 --> T1[Tools from A]
    S2 --> T2[Tools from B]
    S3 --> T3[Tools from C]
```

## Transport Types

MCP servers can be connected using three transport methods:

### stdio

The server runs as a child process. Spark launches the command and communicates over standard input/output.

```yaml
mcp:
  servers:
    - name: filesystem-server
      transport: stdio
      command: npx
      args: ["-y", "@modelcontextprotocol/server-filesystem", "/path/to/allowed"]
```

### HTTP (Streamable HTTP)

The server runs as an HTTP service. Spark connects to the URL and uses the streamable HTTP transport.

The URL must use `https`, except for a server on this machine: plain `http` is accepted only to a loopback host (`127.0.0.1`, `::1` or `localhost`). The same rule applies to SSE.

```yaml
mcp:
  servers:
    - name: remote-server
      transport: http
      url: https://mcp.example.com/api
      auth_type: bearer
      auth_token: secret://mcp_remote_token
```

### SSE (Server-Sent Events)

The server runs as an SSE endpoint. This is the legacy MCP transport method.

```yaml
mcp:
  servers:
    - name: sse-server
      transport: sse
      url: https://mcp.example.com/sse
```

## Server Mode

A multi-user server (`mode: server`) treats MCP servers as administrator configuration:

- **HTTP and SSE only.** A stdio server runs a command on the host, so a server refuses one wherever it is configured: the instance page, the `/settings/mcp/*` API and the `mcp.servers` instance setting itself. A stdio entry already stored is ignored with a warning in the log, and the other servers are kept.
- **Instance settings, not `config.yaml`.** The servers are the `mcp.servers` instance setting, edited by an administrator (`spark.settings.instance`) on **Administration > Tools and MCP servers** (`/admin/tools`). `config.yaml`'s `mcp` section is ignored on a server, with a warning. A change reconnects the servers whose entry or credentials changed, on every web replica, without a restart.
- **https off this machine.** An entry whose URL is plain `http` to any host but loopback is refused when saved (`url was refused: plain http is accepted on a loopback host only`); one already stored is ignored, with a warning in the log, and the other servers are kept.
- **Names.** Each server name is lower-case letters, digits, `-` and `_` (at most 63 characters), because it is part of the server's permission.
- **Grants by role.** Each server lists the roles it is granted to. A signed-in user holds the `spark.mcp.<server>` permission while one of their roles is listed, sees only those servers (tool panel, main menu, action tool lists) and the model is offered only their tools; calling any other server's tool is refused. A server granted to no role is offered to no one, administrators included. Requests made with an API key are granted no MCP server. An autonomous action is offered only the servers the user it runs as holds `spark.mcp.<server>` for (its owner when `spark worker` runs it, the signed-in user for **Run now**), read when the run starts. The worker resolves the owner's grants from their roles and `mcp.servers` by the same rule a request uses, so a scheduled run reaches the same servers as **Run now**; an owner without a granted role gets none, and a suspended or deactivated owner's actions do not run.
- **Credentials.** A bearer token or API key, a basic password and custom headers are written to konfig's secrets store (`mcp_server_<name>_<field>`), never to the database. The page shows only whether each is set; leaving a field empty keeps the stored value. A server's credentials are removed with the server.
- **Audit.** Every tool call is recorded in the audit trail (`spark.mcp.tool.called`) with the user, conversation, server, tool and outcome (`success`, `error`, `failed`, `unavailable`), and every refusal as `spark.mcp.tool.refused`. Arguments and results are never recorded. Results still reach the model as untrusted content (see [Security](security.md)).

```yaml
# The mcp.servers instance setting (edited on the instance page; shown for reference)
- name: search
  transport: http
  url: https://mcp.example.com/mcp
  auth_type: bearer          # the token itself is in the secrets store
  roles: [user, power_user]
```

## Adding a Server via the UI

1. Go to **Settings > MCP Servers** (on a server: **Administration > Tools and MCP servers**)
2. Click **Add Server**
3. Fill in the configuration:
   - **Name** -- Unique identifier for the server
   - **Transport** -- stdio, HTTP, or SSE
   - **Command/Args** (stdio) or **URL** (HTTP/SSE)
   - **Environment variables** (stdio) -- passed to the child process
   - **Authentication** -- none, bearer token, API key, basic auth, custom headers, or OAuth (see [OAuth](#oauth))
   - **Timeout** -- Connection timeout in seconds (default: 30)
   - **SSL Verify** -- Whether to verify TLS certificates (default: true)
4. Click **Test Connection** to verify the server is reachable
5. Click **Save**

The server connects immediately and its tools become available in all conversations.

## Adding a Server via config.yaml

```yaml
mcp:
  servers:
    - name: my-server
      transport: stdio
      command: npx
      args: ["-y", "@example/mcp-server"]
      env:
        API_KEY: secret://example_api_key
      timeout: 30

    - name: remote-tools
      transport: http
      url: https://tools.example.com/mcp
      auth_type: bearer
      auth_token: secret://remote_bearer_token
      ssl_verify: true
      timeout: 60
```

Servers configured in `config.yaml` are automatically connected on startup.

## Authentication

MCP servers can require authentication. Spark supports multiple auth methods:

| Auth Type | Description | Config Fields |
|-----------|-------------|---------------|
| `none` | No authentication | (none) |
| `bearer` | Bearer token in Authorization header | `auth_token` |
| `api_key` | API key in a custom header | `auth_token`, `auth_header_name` (default: X-API-Key) |
| `basic` | HTTP Basic Authentication | `basic_username`, `basic_password` |
| `custom` | Custom headers | `custom_headers` (dict) |
| `oauth` | OAuth 2.1 sign-in (HTTP and SSE) | `oauth_client_id`, `oauth_client_secret`, `oauth_issuer`, `oauth_scopes` |

Any credential field (and, for stdio, any environment variable) may be a `secret://` reference: it is resolved from the secrets store when the server connects, and conduit itself only ever holds references. A reference that cannot be resolved fails that server's connection, which is logged.

Example with API key authentication:

```yaml
mcp:
  servers:
    - name: secured-server
      transport: http
      url: https://api.example.com/mcp
      auth_type: api_key
      auth_token: secret://server_api_key
      auth_header_name: X-API-Key
```

### OAuth

An HTTP or SSE server can use OAuth (`auth_type: oauth`). Spark uses conduit's OAuth client, which discovers the authorisation server from the MCP server's protected resource metadata (RFC 9728) and the authorisation server's metadata (RFC 8414), checks that both name the expected resource and issuer, signs in with the authorisation code and PKCE (S256), and refreshes tokens with rotation.

| Field | Description |
|-------|-------------|
| Client ID (`oauth_client_id`) | The client the authorisation server issued. Leave it empty to register Spark dynamically (RFC 7591), if the authorisation server offers it. |
| Client Secret (`oauth_client_secret`) | Optional, for a confidential client. It is written to the secrets store, never shown again, and can be replaced or removed. |
| Issuer (`oauth_issuer`) | Pins the authorisation server: discovery that names another is refused. Required with a client secret, so the secret is only ever sent to the server that issued it. |
| Scopes (`oauth_scopes`) | Optional, space-separated on the form, a list in `config.yaml`. |

When you register a client with the authorisation server, give it Spark's callback address: `<Spark's address>/mcp/oauth/callback`, where Spark's address is `server.public_base_url` on a server, and the address your browser uses for Spark in personal mode (set a fixed `interface.port` so it does not change between starts).

**Signing in.** Save the server, then click **Sign in** beside it in the list. Spark opens the authorisation server in a new window; once you have signed in there, it returns to Spark's callback, which completes the sign-in and says how it ended. Reload the list to see the status: **Signed in**, **Needs sign-in**, or **Sign-in failed** with the reason. **Sign out** removes the tokens. Changing the server's URL, client ID or issuer, or removing the server, also removes them.

**Whose tokens.** By default (`sign_in_mode: shared`) there is one sign-in per server for the whole instance, made by whoever administers it. Every user the server is granted to uses its tools with those tokens, as with a configured bearer token. On a server, an OAuth server can instead have a sign-in for each person (`sign_in_mode: per_user`, see [A sign-in for each person](#a-sign-in-for-each-person-server-mode)).

**Where tokens live.** Tokens and a dynamic registration are kept only in the secrets store (the OS keychain in personal mode, the encrypted file or AWS Secrets Manager on a server), in entries of at most 1,000 characters. They are never in `config.yaml`, the instance settings, a log, a page or a user bundle. Signing out removes every entry of the server's tokens, and removing the server removes its registration as well. On a server with several replicas, a sign-in or sign-out reconnects the server on every replica. With the AWS Secrets Manager backend, a replica sees a token another replica has just refreshed only after konfig's cache time; until then a refresh it attempts may be refused, and the server then needs a new sign-in.

**Autonomous actions.** An action connects its servers for its run, from `config.yaml` in personal mode and from the instance settings on a server, with the same secrets store as the web interface, so an OAuth server an administrator has signed in to works for actions too, with the same tokens; an action never starts a sign-in. A server that is not signed in, or whose tokens cannot be refreshed, is left out of that run and logged with its name and the failure class (for example `sign_in_required` or `refresh`), and the action carries on with the others. The web process and `spark worker` may refresh the same tokens at the same moment. One of them then has its refresh refused: if the other has already stored the new tokens it uses them; if the other stores them while it is dropping the old ones, they are kept, and its next run uses them; otherwise the server needs a new sign-in, which its status shows. A reader always finds the old tokens, the new ones or none, never a mixture.

**The callback.** The authorisation server returns your browser to Spark from another site, so the browser sends no Spark session cookie (they are all `SameSite=Strict`). The callback is therefore reachable without a session, and is bound instead to the browser that started the sign-in by a short-lived cookie of its own (`SameSite=Lax`, HttpOnly), which names one waiting sign-in, expires after ten minutes and works once. conduit then checks the answer's `state`, issuer and address before it exchanges the code. A web server's access log may record the callback's address, including the authorisation code; the code is single use and worthless without the PKCE verifier, which never leaves Spark.

**A server Spark cannot sign in to.** conduit refuses a server that publishes no OAuth discovery metadata, names another resource or issuer, does not offer PKCE with S256, or names an endpoint that is not https. The status shows conduit's reason; Spark does not work around these checks.

Custom headers are sent to the MCP server's own address only, never to the authorisation server. An OAuth server needs **Verify SSL** on (plain http is accepted on this machine only), because the OAuth requests carry the code, the tokens and the client secret.

```yaml
mcp:
  servers:
    - name: docs
      transport: http
      url: https://docs.example.com/mcp
      auth_type: oauth
      oauth_client_id: spark
      oauth_client_secret: secret://mcp_server_docs_oauth_client_secret
      oauth_issuer: https://auth.example.com
      oauth_scopes: [tools:read]
```

### A sign-in for each person (server mode)

An OAuth server in the `mcp.servers` instance setting may set `sign_in_mode: per_user`. Each person the server is granted to then signs in as themselves, and their tool calls reach the server with their own tokens, so the server applies its own access rules to each person. `shared` is the default, and every existing server reads as `shared`. `per_user` is refused on a server that does not use OAuth, and in personal mode a server is always shared (there is one person).

```yaml
# The mcp.servers instance setting (shown for reference)
- name: docs
  transport: http
  url: https://docs.example.com/mcp
  auth_type: oauth
  oauth_issuer: https://auth.example.com
  sign_in_mode: per_user
  roles: [user]
```

**Signing in.** A person signs in from their own tools panel (see [Signing in to a server](#signing-in-to-a-server)). The administrator cannot sign in on everyone's behalf: the settings page offers no shared **Sign in** for a per-user server, and the route refuses one. Without a configured client ID, Spark registers itself once per server (RFC 7591) and every person's sign-in uses that one registration.

#### Choosing a sign-in mode (administrators)

On **Administration > Tools and MCP servers**, edit a server and choose **OAuth** as its authentication. **Sign-in mode** then offers:

- **Shared: an administrator signs in once for everyone.** One administrator signs in from the server list, and everyone granted the server uses that sign-in. The MCP server sees one account for every call. Use it for a server whose data is the same for everyone, or that has no accounts of its own.
- **Each user signs in as themselves.** Everyone granted the server signs in to it with their own account, from the Tools tab of a conversation. The MCP server sees each person's own account and applies its own access rules to them. Use it when people should see only what their own account allows.

The mode is shown only for OAuth, and only on a server (personal mode has one person). Switching a server back to shared removes everyone's own sign-ins, as does changing its address, client ID or issuer.

The server list shows each server's state in words (**Connected**, **Reconnecting**, **Failed** and so on; hover for the sentence, and a reconnecting or failed server says why under its name). A per-user server shows **Each user signs in** and how many people are signed in. **Show who** lists their names (never a token or an address), each with **Revoke**: after you confirm, that person's sign-in is removed (and revoked at the authorisation server, where it offers revocation) and they must sign in again to use the server's tools. Revoking one person never touches anyone else's sign-in.

#### Signing in to a server

Open a conversation, click the gear icon and go to the **Tools** tab. Each MCP server you are granted shows its state for you:

| Shown | Meaning |
|-------|---------|
| **Signed in** or **Connected** | your sign-in works; the server's tools act as you |
| **Not signed in** | you have not signed in to this server yet |
| **Sign-in expired** | the authorisation server no longer accepts your sign-in: sign in again |
| **Reconnecting** | the connection was lost and Spark is trying again |
| **Failed** | Spark could not connect for 30 minutes; it tries again at your next use |

A server where each person signs in has **Sign in** (or **Sign out** once you are signed in). **Sign in** opens a small window on the server's authorisation page; sign in there and the window says you are signed in as yourself, then closes itself after a moment and you are back in Spark (if it stays open, close it). The panel then shows your new state. If the sign-in did not succeed, the window says so and stays open so you can read why. If your browser blocks the window, the panel says so: allow pop-ups for this Spark site and choose **Sign in** again. Every server granted to you is listed with its state, whether or not it is connected just now. A per-user server's tools are listed even before you sign in (the list is read through someone's sign-in and shared, while each call still uses your own), so you can switch them on and off for the conversation as with any other server; they work once you have signed in. The **MCP servers to sign in to or waiting to connect** section only appears for a granted server the panel does not otherwise list. **Sign out** asks you to confirm, then removes your sign-in; the server's tools stop working for you until you sign in again. Nobody else's state is ever shown to you, and your sign-in is never used for anyone else.

If the assistant tries a tool of a server you are not signed in to, the conversation shows a card naming the server with a **Sign in** button. Once you have signed in from the card, it offers **Try again**, which asks the assistant to repeat the step now that you are signed in. If the sign-in does not complete (you closed the window, or the authorisation server refused), the card says so and offers **Sign in** again. When a shared server is reconnecting or has failed, the conversation says so in plain words under the tool call, so the assistant's reply is not the only explanation.

| Route | Who | What |
|-------|-----|------|
| `GET /mcp/servers` | a signed-in person | each server they are granted, with its sign-in mode and its state for them |
| `POST /mcp/servers/{name}/sign-in` | a signed-in person | starts their own sign-in: answers the authorisation address and sets a cookie of its own |
| `POST /mcp/servers/{name}/sign-out` | a signed-in person | removes their sign-in (and revokes it, where the authorisation server offers revocation) |
| `GET /settings/mcp/api/{name}/users` | an instance administrator | who is signed in: names, state and times, never a token |
| `POST /settings/mcp/api/{name}/users/{user}/revoke` | an instance administrator | removes one person's sign-in (and revokes it) |
| `POST /settings/mcp/api/token-key/rotate` | an instance administrator | seals every person's tokens under a new data key and retires the old ones |

A person's routes need a signed-in session: an API key is refused (403). A server the person is not granted answers 404, as one that does not exist.

**Where each person's tokens live.** In the database (`mcp_user_tokens`), one row per person and server, sealed with AES-256-GCM under a data key kept in the secrets store (`mcp_token_key_<id>`). Each seal binds the server, the person and the key, so a row copied to another person or server does not open (and is removed when found). A database backup therefore holds no usable token without the secrets store. Rows carry a version and a refresh lease, so the web replicas and `spark worker` refresh a person's tokens once between them, and a sign-out during a refresh is not undone.

**The callback on several replicas.** Replicas need no sticky sessions. A pending per-user sign-in is recorded in `mcp_sign_ins` (a digest of its cookie, the server, the person, the replica holding it, when it lapses: never a token, code or verifier). When the browser returns to another replica, that replica hands the callback to the one holding the sign-in over PostgreSQL `LISTEN`/`NOTIFY` (channel `spark_mcp_sign_in`), sealed for that one sign-in, and shows the outcome once the holding replica has completed it. A sign-in's callback stores tokens only for the person who started it, whoever's browser brings it back, and works once.

**When a sign-in is removed.** A person's sign-in is removed when they sign out, an administrator revokes it, they are no longer active in warden or no longer granted the server, or the server is removed, switched to a shared sign-in, or given another address, client ID or issuer. Grants and accounts are checked at each use and by an hourly sweep on every web replica. Where the authorisation server lists a `revocation_endpoint`, Spark also asks it to revoke the tokens (RFC 7009, best effort: a failure never keeps the tokens). Each removal is audited (`spark.mcp.oauth.user_revoked`, with the reason), as are signing in and out (`spark.mcp.oauth.user_signed_in`, `spark.mcp.oauth.user_signed_out`); no audit event carries token material.

**Connections.** A person's connection opens at their first use, closes after ten minutes unused, and a replica keeps at most 64 (the least recently used idle one is closed to make room; when every one is in use the call answers `busy`). A server's tool list is listed through the first person's connection on the replica and shared; what each person may do is still decided by the server with their own tokens.

**Actions.** An action connects a per-user server as its owner, with the owner's own sign-in, and never through anyone else's: when its owner is not signed in, the server is left out of that run and logged as `not connected for the action's owner (not_signed_in)`.

**A person who is not signed in.** A tool call by someone not signed in, or whose sign-in has expired, does not fail: the model is told plainly that the person needs to sign in to the server and not to retry or guess why, and the tool result carries `signInRequired` (`server`, `status`) for the page, which shows the sign-in card described in [Signing in to a server](#signing-in-to-a-server).

## Per-Conversation Control

Each conversation can enable or disable specific MCP servers and tools:

1. Open a conversation and click the gear icon
2. Go to the **Tools** tab
3. Toggle MCP servers or individual tools on/off

Each MCP server also shows its state for you and, on a server where each person signs in, **Sign in** or **Sign out** (see [Signing in to a server](#signing-in-to-a-server)).

Changes take effect immediately for subsequent messages. This is stored in the `conversation_mcp_servers` and `conversation_embedded_tools` database tables.

## Tool Discovery

When an MCP server connects, Spark:

1. Calls `list_tools()` on the server
2. Caches the tool definitions (name, description, input schema)
3. Merges them with built-in tools for the model

The tool cache is refreshed when:

- A server reconnects
- You click **Refresh tools** beside a server in the MCP server settings
- The cache is explicitly invalidated

### Refreshing one server's tools

When a server is upgraded its tools may change. **Refresh tools** (beside each enabled server in the MCP server settings) lists that server's tools again, reconnecting it first if it has dropped, and shows what changed by name: added, removed and changed (a different description or input schema). Only that server's entries are replaced; other servers are not listed or reconnected, and the model sees the new tools on its next turn with no restart. If the server fails or does not answer within five seconds, its old tools are kept and the error is shown.

Permissions already granted for a tool that has been removed are kept, since they are keyed by tool name and are harmless while no tool has that name. On a server, refreshing needs the same permission as editing MCP servers (`spark.settings.instance`) and is recorded in the audit trail as `spark.mcp.tools.refreshed`, with the server name and counts only. A refresh updates the process that handles it; Spark does not yet act on a server's `tools/list_changed` notification, because the MCP client library it uses does not deliver it.

## Tool Execution

When the AI calls an MCP tool:

1. Spark identifies which server owns the tool
2. Calls the tool on that server with the provided arguments
3. Extracts text content from the response
4. Returns the result to the AI
5. Records the transaction in the `mcp_transactions` table

MCP tool execution respects the server's configured timeout, which applies to connecting, listing and calling. A failed call is reported to the model as `MCP server '<name>' could not complete the call (<class>)`, with conduit's failure class (`timeout`, `closed`, `rejected` or `protocol`), never the server's own error text. A server that cannot be reached at start-up is logged by name while the others connect, and tried again in the background (see [Connection states and reconnection](#connection-states-and-reconnection)).

### Connection states and reconnection

Every connection, a shared server's or one person's, has a state, shown by `/settings/mcp/api/list` (shared servers) and `/mcp/servers` (each person's):

| State | Meaning |
|-------|---------|
| `connected` | open, or its session was lost and the next use re-opens it |
| `signed_in` | a per-user server the person has tokens for; it connects at their next use |
| `connecting` | the first connection is being made |
| `reconnecting` | lost, or did not open; tried again after a backoff of 2 seconds doubling to 5 minutes, with jitter |
| `failed` | not reconnected within 30 minutes; tried again at the next use or settings change |
| `not_signed_in` | no tokens (a person not signed in, or a shared OAuth server no administrator has signed in to) |
| `sign_in_expired` | the authorisation server refused the tokens: sign in again (never retried) |
| `busy` | the replica's limit of per-user connections is reached and all are in use |

The model is told the state instead of only "not connected", in plain words, and not to retry or guess why. A call to a shared server that is not connected (reconnecting or failed), or whose connection is lost with the call, does not fail: Spark notes the loss and starts reconnecting, and the tool result says so (`isError`, and `mcpStatus` with the server and its state, which the conversation shows as a status line). A call that fails on a connection that is still open is reported as a failed call. When a person's tokens are refused during a call and the authorisation server refuses to refresh them (conduit drops them, and the connection ends with the call), that first call already answers `sign_in_expired`: in the tool result's `signInRequired`, in the person's state at `/mcp/servers` and in the tools panel. A connection lost, restored or given up is audited (`spark.mcp.connection.lost`, `spark.mcp.connection.restored`, `spark.mcp.connection.failed`) with the server and, for a per-user connection, the person; never a token.

### After a server restarts

A streamable HTTP server that restarts or redeploys (or expires a session) no longer knows Spark's session and answers it with 404 Not Found. Spark then opens a new session for that server by itself, with the same settings, credentials and OAuth tokens, and no administrator needs to save the server's settings again. The same happens when a connection's transport has ended (an HTTP stream or a stdio process). Calls that find the old session dead at the same moment share one new session, and the Spark log records one WARNING naming the server (never arguments or results). Nothing new is audited.

A tool is never run twice. A listing is simply repeated on the new session. A tool call is repeated once only when the server cannot have run it: its own request was answered 404 for the old session, or refused before it was sent. If the server may have run it (an answer was lost, or a stream broke after the request went out), the call fails as before, with `closed` or `rejected`, and the next call uses the new session. If the new session cannot be opened (the server is still down), the call fails as before and the next listing or call tries again.

## Troubleshooting

### Server fails to connect

- **stdio:** Verify the command is installed and accessible (`which npx`, `which node`, etc.)
- **HTTP/SSE:** Verify the URL is reachable and the server is running. A server on another host needs `https`: plain `http` is accepted only on loopback
- **Test Connection** reports a failure class (timeout, closed, rejected, protocol), not the server's text: check the server's own log for the detail
- Check the Spark log files for detailed error messages
- A server that stopped answering after a restart is re-opened at the next call (see [After a server restarts](#after-a-server-restarts)); a WARNING naming the server marks each new session
- Ensure environment variables are correctly set (especially for secret:// URIs)

### Tools not appearing

- Verify the server is connected (green status indicator in Settings)
- Click **Refresh tools** beside the server to re-discover its tools
- Check that the server actually exposes tools via `list_tools()`

### SSL errors

- Set `ssl_verify: false` for servers with self-signed certificates
- Ensure the CA certificate is trusted by the system
