# Deploying a Spark Server

This guide takes a Spark server from nothing to a running, multi-user service:
PostgreSQL with pgvector, the web and worker roles in containers, konfig secrets,
a TLS reverse proxy, warden identity (users, roles, single sign-on and mail),
backups and upgrades, and moving people over from personal mode.

Server mode is new in 0.3.0. A personal installation (one user, SQLite, the OS
keychain) needs none of this: see [Getting Started](../getting-started.md).
To try a server on your own computer first, see [Docker Desktop](docker-desktop.md).

## The pages

| Page | Covers |
|---|---|
| [Compose deployment](compose.md) | The services, roles, volumes and replicas in `deploy/compose.yaml`, the env file, the migrate step, the files volume and pgvector |
| [Portainer](portainer.md) | The same server as a Portainer stack (`deploy/portainer/stack.yaml`): its variables, the web editor and Git deployments, a proxy container, the first administrator invited by `spark bootstrap`, backups and upgrades |
| [Docker Desktop](docker-desktop.md) | Trying server mode on your own computer (`deploy/docker-desktop/compose.yaml`), on `http://localhost` or with Caddy on `https://localhost:8443` |
| [Container hardening](container-hardening.md) | The read-only root, dropped capabilities, no new privileges, seccomp and tmpfs `/tmp` every Spark container runs with, its writable paths, how to check a container, and the ECS on Fargate equivalents |
| [Rendering charts and diagrams](rendering.md) | The headless Chromium in the image that draws charts and diagrams for documents, how it is confined (no network, its own user, limits), the sandbox in the container, and the browser personal mode needs |
| [Secrets](secrets.md) | konfig's encrypted store and `KONFIG_MASTER_KEY` off AWS, AWS Secrets Manager and its IAM policy on AWS, and how a saved secret reaches every replica |
| [Running on AWS](aws.md) | ECS on Fargate with RDS, EFS, Secrets Manager and Bedrock: task definitions, the settings document and bundle, TLS to RDS, `/health` and `/ready`, and each task role's policy |
| [Release images](release-images.md) | The vulnerability gate, the central repository push, cosign signing with the KMS key, and verifying an image with `scripts/verify-image.sh` before deploying it |
| [Reverse proxy and TLS](reverse-proxy.md) | `server.public_base_url`, what the Origin check and the sign-in cookies need from the proxy, with Caddy and nginx examples |
| [Identity](identity.md) | The first run (`spark bootstrap` and its settings), restoring an administrator (`spark identity create-admin`), roles, two-step verification, single sign-on through warden's settings, and identity mail (`mail.smtp`) |
| [Managed Bedrock plans](managed-plans.md) | For a provider hosting Spark for clients: the managed Bedrock connection and its plan, deployment-locked settings, the plan settings, the Amazon SES sending role, and what the AWS side must provide |
| [Database](database.md) | An external PostgreSQL, database roles, and the grants warden's audit purge needs on `warden.audit_events` |
| [Backups and upgrades](operations.md) | What to back up, restoring, upgrading with `spark migrate`, and rolling back |
| [Moving from personal mode](from-personal.md) | Exporting a personal user's bundle and importing it on the server as an administrator |

## What a server is made of

```
             users (browsers, API keys)
                       |
                 https://spark.example.com
                       |
           TLS reverse proxy (your own)
                       |
          web replicas: spark web (port 8000)
              |                     |
         PostgreSQL 16  <---  spark worker (one active, others standing by)
         with pgvector
              |
   spark-data volume (configuration, konfig secrets file)
   spark-files volume (users' file areas)
   spark-models volume (the embedding model)
```

- **One image, two roles** (`ghcr.io/cognisn/spark:<version>`): `spark web` serves
  the interface and may run as several replicas; `spark worker` runs scheduled
  actions, knowledge graph builds and warden's pruning, with one worker active at a
  time. `spark migrate` brings the database to the current schema, and `spark bootstrap`
  then runs the first-run steps once (the instance identity and the first administrator's
  invitation).
- **PostgreSQL** holds every user's data, the instance settings, warden's users,
  sessions and audit trail, and the vector indexes (pgvector 0.8 or later).
- **konfig** holds every secret (model connection credentials, warden's signing keys, the SMTP
  password): in its encrypted store keyed by `KONFIG_MASTER_KEY`, or in AWS Secrets
  Manager. The database holds no secret.
- **warden** (`cognisn-warden`, installed with Spark) provides sign-in, two-step
  verification, invitations, password resets, single sign-on, roles, API keys and
  the audit trail. It runs inside the web and worker processes; there is no separate
  identity service to deploy.

## Checklist

1. A host with Docker and Compose, a DNS name for the server (this guide uses
   `spark.example.com`) and a TLS certificate for it.
2. [Write the env file and start the stack](compose.md#first-start), or
   [deploy the Portainer stack](portainer.md#deploy-from-the-web-editor).
3. [Keep `KONFIG_MASTER_KEY` safe](secrets.md#the-master-key), or
   [use AWS Secrets Manager](secrets.md#on-aws-secrets-manager).
4. [Put the reverse proxy in front](reverse-proxy.md) and set
   `server.public_base_url` to its address.
5. The first run is `spark migrate` then `spark bootstrap`, which the stacks run for you
   with the [bootstrap settings](identity.md#bootstrap) from the env file: it invites the
   [first administrator](identity.md#the-first-administrator) by mail. Follow the
   invitation, sign in and set up two-step verification.
   (`spark identity create-admin` is only for
   [restoring an administrator](identity.md#restoring-an-administrator).)
6. [Add a model connection](../connections.md), choose its models and assign it to
   roles (and [meter it](../metering.md) if you want allowances); then, on
   **Administration > Mail**, [set up mail](identity.md#mail), and optionally
   [single sign-on](identity.md#single-sign-on).
7. Invite users and give them roles. (A provider hosting Spark for clients also follows
   [Managed Bedrock plans](managed-plans.md).)
8. [Schedule backups](operations.md#backups).

## What the server fetches for document previews

The `show_document` tool lets the assistant show a document beside a conversation
(see [Document Preview](../conversations.md#document-preview)). When it is given a
link, the **web** replica that runs the turn fetches the document itself, under these
rules, so outbound access from the web containers is needed only to your MCP servers:

- **Only the sender's MCP servers.** The link's host must be exactly the host of an
  MCP server the sender is connected to over HTTP (stdio servers have none), and that
  their roles grant (`spark.mcp.<server>`). Any other host is refused.
- **Scheme and port.** `https`, or the scheme the MCP server's own URL uses, on the
  server's port (or 443 for `https` to a server configured with `http`). Links with a
  user name or password are refused.
- **One lookup, pinned.** The host name is resolved once and the connection is made to
  that address, with the name kept for the `Host` header and the TLS certificate
  check. An MCP server configured with `ssl_verify: false` keeps that setting for its
  links.
- **Private addresses.** A private, loopback, link-local or other non-public address is
  accepted only when the MCP server's own host resolved to it when the server list was
  gathered, so an MCP server on your internal network works and a public one cannot
  hand out links to internal addresses.
- **No redirects to another host**, and at most three on the same host.
- **Size and time.** The document must be within the attachment limit
  (`files.max_upload_mb`) and arrive within 30 seconds; it is stored in the sender's
  file area under their quota (`files.quota_mb`).
- **Type.** The declared content type must match the document's first bytes; a
  compressed answer is refused.
- **No credentials.** The request carries only what the URL carries: no cookies,
  no `Authorization` header, and no proxy or netrc settings from the environment
  (`HTTPS_PROXY` is not used for these fetches).

Browsers never fetch the link: they get the stored copy from Spark at
`/preview/api/<conversation>/files/<file>`, which only members of the conversation can
read, and render it in a sandboxed frame (`/preview/frame`) whose Content Security
Policy allows Spark's own scripts and no network access. The renderers (PDF.js,
docx-preview with JSZip, SheetJS Community Edition, marked and DOMPurify) ship in the
image under `static/vendor`; no content delivery network is needed for them. Each
document opened or downloaded there is audited as `spark.file.downloaded`.

## Release images

Images are published to `ghcr.io/cognisn/spark` with the version only: release
candidates (`0.3.0rc1`, `0.3.0rc2`) and final releases (`0.3.0`). There is no
`latest` tag, so pin the version you deploy and change it deliberately when you
upgrade. The [container guide](../container.md) covers building the image yourself.

## How this guide was checked

The commands were run as written against Spark 0.3.0a18, on a Compose stack built
from this repository's `Dockerfile` with the `deploy/` files, under a different Compose
project name, on loopback ports, with `server.public_base_url` on a loopback https
address served by Caddy's internal certificate:

- first start, `ps`, the logs, the pgvector check (0.8.7), `identity create-admin`
  (twice; before bootstrap existed), standby workers, `run --rm migrate`;
- the replicas override with Caddy (port and site name changed to loopback) in front
  of two web replicas and two workers, a GET of the sign-in page through it, a
  password sign-in through to the second factor, and the Origin and Host refusals;
- every step of the restricted database roles with no `CREATE` on the database, the
  purger role and `worker.audit_purge_database_url`, and the privilege checks; the
  external database override with `docker compose config` only;
- placing a secret, restarting web and worker, and a refused wrong master key;
- the backup and restore commands, with the restricted grants surviving the restore;
- `spark export --output` in personal mode in the image.

Not run, each said so on its page: AWS (the [AWS guide](aws.md) is tested against stubs,
not an AWS account), a real
single sign-on provider, delivery to a real mail server, the administrator's bundle
import page (a browser step), the nginx example, an upgrade between two published
images (none is published yet), an external PostgreSQL, and an audit purge.

## Not covered

Kubernetes and other orchestrators: the image and roles work there too (one web
Deployment, one worker Deployment, a migration Job), but this guide describes
Compose only.
