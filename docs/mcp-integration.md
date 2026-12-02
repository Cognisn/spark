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
- **Grants by role.** Each server lists the roles it is granted to. A signed-in user holds the `spark.mcp.<server>` permission while one of their roles is listed, sees only those servers (tool panel, main menu, action tool lists) and the model is offered only their tools; calling any other server's tool is refused. A server granted to no role is offered to no one, administrators included. Requests made with an API key are granted no MCP server. An autonomous action is offered only the servers the user it runs as holds `spark.mcp.<server>` for (its owner when `spark worker` runs it, the signed-in user for **Run now**), read when the run starts.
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

**Whose tokens.** There is one sign-in per server for the whole instance, made by whoever administers it. Every user the server is granted to uses its tools with those tokens, as with a configured bearer token.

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

## Per-Conversation Control

Each conversation can enable or disable specific MCP servers and tools:

1. Open a conversation and click the gear icon
2. Go to the **Tools** tab
3. Toggle MCP servers or individual tools on/off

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

MCP tool execution respects the server's configured timeout, which applies to connecting, listing and calling. A failed call is reported to the model as `MCP server '<name>' could not complete the call (<class>)`, with conduit's failure class (`timeout`, `closed`, `rejected` or `protocol`), never the server's own error text. A server that cannot be reached at start-up is logged by name and left disconnected while the others connect; it is tried again when its settings change.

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
