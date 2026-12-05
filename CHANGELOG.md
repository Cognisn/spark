# Changelog

All notable changes to Spark will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.3.0rc138] - 2026-12-05

### Changed

- **The favicon and app icon are SPARK's bolt, not the Cognisn mark (FV1).** The tab icon (`spark-favicon.svg`, the bolt's own geometry, and `spark-favicon-64.png`) and the apple-touch icon (`spark-appicon-180.png`, the bolt centred on SPARK's dark chrome colour, opaque) replace the Cognisn tile on every page. The Cognisn logo stays in the header, the sign-in pages and the loading page, and the Cognisn spinner is unchanged. The unused `cognisn-mark-64.png` and `cognisn-appicon-180.png` are removed.

## [0.3.0rc137] - 2026-12-05

### Fixed

- **The turn context stays on the message that opened the turn (TC1).** During a tool loop the `<spark-turn-context>` block was added to the last user message of each call, which after the first call is the stored tool results; the model read a message holding only tool results and a block that is "not the user's message" as an empty message and asked again, sometimes calling a tool on every attempt. The block is now the last text of the user message that opened the turn (the person's words, or a button reply) on every call of the turn, never of a tool-results message, and is still never stored. The prompt's turn-context instructions say where it appears. Prompt caching keeps four cache points at most: a turn's first call marks its question before the context and the previous turn's question, its second call that question again and the end of the history, and later calls where the call before ended and the end, so every call reads an entry without provider lookback; the next turn writes the previous turn's tool calls and answer again. A conversation's history limit no longer cuts into the current turn.

## [0.3.0rc136] - 2026-12-05

### Added

- **Network chart layouts are kept per user (CL1 to CL3).** A new `chart_layouts` table (revision `chart_layouts`, after `canned_prompts`) keeps each user's lock and node positions for a network chart (a `create_chart` graph, drawn with the force layout), normalised so the card and the preview pane draw the same arrangement. `GET`, `PUT` and `DELETE /charts/api/<file id>/layout` read, save and reset the caller's own layout; a chart's view carries it. Every member of a shared conversation keeps their own; a chart the caller may not read answers 404. Saves are checked (at most one position per node of the chart, coordinates from 0 to 1, a 64 KB body) and not audited.
- **Lock nodes and Reset layout on network charts (CL1 to CL3).** A network chart's toolbar, in the message and in the preview pane, has **Lock nodes** (then **Unlock nodes**) and **Reset layout**. Locked, the force simulation stops and every node stays at the pixel it was at; a dragged node stays where it is dropped. Unlocked, the force layout resumes from where the nodes are. The arrangement is saved a moment after a drop or a toggle, drawn again whenever the chart is drawn (after a reload, back in the conversation, in the pane), followed between the card and the pane, and used for saved images. A node the saved arrangement does not know is placed beside its known neighbours, or on a ring around the arrangement when it has none. Other chart types and diagrams have no toggle. The preview frame loads `charts.js` for this; it still makes no request. Documented in the charts guide and the charts skill's `graph` reference.

### Fixed

- A chart card taken off the page is no longer resized to nothing by its resize observer.

## [0.3.0rc135] - 2026-12-05

### Fixed

- `create_powerpoint` table and image slides put their title in the layout's title placeholder, with and without a template, as chart and diagram slides do, instead of drawing it in a separate text box beside an empty "Click to add title" placeholder; the outline, slide sorter, accessibility checker and screen readers now see the title. The table or picture starts below the title, and a slide given no title drops the empty placeholder. A layout with no title placeholder keeps the text box (Q146).

## [0.3.0rc134] - 2026-12-05

### Fixed

- **A used-up plan shows its banner when a page opens (Q147).** On a managed instance, `GET /api/usage/me` (which the chat page reads on load and on a model change, and the debate and panel pages on load) now answers the deployment's plan (kind `plan`, as a turn reports it) when the plan's standing is worse than the user's own credits on the managed connection, so the exhausted plan's banner and top-up hint (ask your administrator for a User, the Request a top-up link for an administrator) show before anything is sent. Asked without a connection, the plan counts when the user may use the managed connection. A debate or panel question in QA is checked the same way, so a used-up plan refuses it with 429, unstored. Any other connection, a user who may not use the managed connection, self-hosted instances and personal mode answer as before. `budgets.page_standing` builds it. The live check `SOV-5.02` now runs as an ordinary test.

## [0.3.0rc133] - 2026-12-05

### Fixed

- `opentelemetry-api` is constrained below 1.46 in the runtime dependencies: with fastapi 0.165.1, opentelemetry-api 1.46.0 (published 4 December 2026) rejects fastapi's native telemetry call, so every web request in a freshly installed environment or image answered HTTP 500. A regression test sends a plain request through the real app (`tests/test_otel_telemetry_request.py`). Lift the constraint once fastapi or opentelemetry fixes the call (Q148).

## [0.3.0rc132] - 2026-12-05

### Added

- Live checks of skills sharing, canned prompts and Office documents (`tests/live/test_sharing_office_live.py`, `tests/live/test_sharing_office_personal_live.py`, suite `sharing-office` in the live coverage map): on the live stack with an administrator and three users, a skill and a canned prompt shared read-only and as modifier, used, edited, refused, unshared and transferred, and 404 to a user it is not shared with; the instance folder's skills moved and shared with everyone; the chat page's canned prompt drop-down, disclaimer and growing prompt box in Chromium; the model's canned prompt proposals (approval on first use, the card while streaming and after a reload, saved only on Save), `recent_user_prompts` limited to the caller's own messages and the suggestions setting; Word and PowerPoint documents with rendered charts, diagrams, formatted tables and a skill's template, opened and checked; a refused document reported as an error; offline rendering in the image; and the plan top-up hint on a managed instance. Personal mode has its own checks. Every model turn is scripted for the stack's model stub.

### Changed

- The live built-in skills checks (`test_skills_live.py`, `test_personal_live.py`) read the bundled skills from `src/spark/resources/skills`, so every bundled skill, a new one included, is asserted listed read-only and loaded in each mode (Q143).

### Fixed

- `tests/test_image_build_context.py` passes when run on its own: its loader registers the licence audit module in `sys.modules` before running it, as `tests/test_licence_audit.py` does (Q144).

## [0.3.0rc131] - 2026-12-04

### Added

- Canned prompts proposed by the model (SC16, SC17): a built-in `canned-prompts` skill and three tools in the new `canned_prompts` category (permission `spark.tools.canned_prompts`, held by every role but the auditor). `propose_canned_prompt` checks a draft against the canned prompt limits and the user's own folders and shows it in the chat as a card with the title, folder and instructions, all editable, and Save and Dismiss; it never writes. Save creates the prompt as the user through the ordinary create route (a proposed new folder first), audited as any other; Dismiss records nothing, and the model is not told which was chosen. A request must be in the user's own message; an unprompted suggestion is allowed once per conversation.
- `list_canned_prompts` lists the titles and folders the user can see (System, Mine, Shared), and `recent_user_prompts` gives short excerpts of the user's own messages from their own conversations over the last days (30 by default, at most 90), never the model's, other people's or tool results, for noticing a repeated request.
- "Suggest canned prompts" on the Canned prompts page (`GET` and `POST /api/canned-prompts/preferences`): each user's own preference, on by default (`canned_prompts.suggest`, a user preference on a server, `config.yaml` in personal mode). Turned off, the model does not read recent prompts or suggest, but still proposes one when asked.

## [0.3.0rc130] - 2026-12-04

### Added

- Report templates from skills: a skill can carry Word (`.docx`, `.dotx`) and PowerPoint (`.pptx`, `.potx`) templates, imported with the skill and kept with it (at most 10 a skill; each at most 10 MB, unpacking to at most 50 MB in at most 1,000 parts). `create_word` and `create_powerpoint` take `template: {skill, file}` and start the document from it: its styles, theme, page setup, headers and footers, and for PowerPoint its masters, layouts and slide size (its own slides are left out). Only a skill the sender can see and has turned on, globally and for the conversation, is used; another user's unshared skill is answered as a skill that does not exist.
- Word blocks take `style` (a paragraph or table style of the template); `fields` fills the template's content controls (by tag or title) and bookmarks, in the body, headers and footers. A PowerPoint slide takes `layout_name` (a layout by name) and `placeholders` (its placeholders filled by name). A style, field, layout or placeholder the template lacks is refused with the names it has.
- Template safety: a template with macros (a VBA project, a macro-enabled content type or Word's key and toolbar customisations), embedded objects (OLE, ActiveX, embedded packages and documents) or links to outside files is refused; hyperlinks are kept and Word's link to its attached template is removed. A skill holding a macro-enabled Office file cannot be imported.
- The document tools' documentation, the `charts` skill's document reference and the `skill-creator` skill teach templates, and `docs/tools.md` has an example report skill for an invented organisation.

### Changed

- A document the document tools refuse (`create_word`, `create_powerpoint`, `create_pdf`, `create_excel`), or fail to make, now reaches the model as a tool error, with the same text (Q145). Documents are made in memory before anything is written, so a refusal or error leaves no file.
- Slide tables, figures and captions fit the deck's slide size (a wide template gets wide tables); the default 10 by 7.5 inch deck is unchanged. A template without Word's heading, list or caption styles still takes headings, lists and captions.

## [0.3.0rc129] - 2026-12-04

### Added

- A **Canned prompts** drop-down under the prompt box in a conversation. It lists your prompts in System, Mine and, on a server, Shared (by owner), with folders as nested groups and a filter by title, and shows a link to the Canned prompts page when there are none. Choosing a prompt puts its instructions in the prompt box and never sends them: Return or the send button sends as usual. When the box already has text it asks whether to replace it or add to it. The box grows to fit, the caret ends at the end of the text and focus returns to the box. Enter, Space, the arrow keys and Escape work the drop-down, and its controls carry screen reader labels.

## [0.3.0rc128] - 2026-12-04

### Added

- Canned prompts: saved prompts (a title and the instructions dropped into the prompt box) on a new **Canned prompts** page in the navigation, in three sections: **System** (provided for everyone and managed by administrators, with three shipped examples), **My Canned Prompts** and, on a server, **Shared** (grouped by owner, with your role). Prompts are organised in folders that nest up to three levels; a folder that holds prompts asks whether to move them up a level or delete them. Limits: titles 200 characters, instructions 20,000 characters.
- Sharing canned prompts on a server as skills are shared: everyone or named active users, Read-only or Modifier, with transfer to another active user (the former owner keeps modifier access). Creating, editing, deleting, sharing, share changes, unsharing and transfers are audited (`spark.canned_prompt.created`, `edited`, `deleted`, `shared`, `share_changed`, `unshared`, `transferred`). A new permission, `spark.canned_prompts.system`, held by administrators, manages System prompts and folders.
- Routes under `/api/canned-prompts` (list, create, read, edit, move, delete, shares, share, unshare, transfer, and folder create, rename, move and delete) and revision `canned_prompts` (`canned_prompt_folders`, `canned_prompts`, `canned_prompt_shares`).

## [0.3.0rc127] - 2026-12-04

### Added

- Charts and diagrams in documents: `create_word` and `create_pdf` take `chart` and `diagram` blocks, and `create_powerpoint` takes `chart` and `diagram` slides. A block names a chart or diagram the sender may read by its file id or title (one of the conversation's, by any member, or one of the sender's own), or gives a chart definition or Mermaid source inline, checked as `create_chart` and `create_diagram` check them. Spark renders it on the server and places it with an optional caption, width and alignment; on a slide it is sized to fit under the title. A block that cannot be found, read or drawn refuses the whole document with the block and the reason, and no file is written.
- Richer tables in Word, PowerPoint and PDF documents: a header row repeated on each page in Word, column widths, alignment per column, number formats for integers, decimals, percentages and currency, banded rows, borders, header colour, cell shading, bold and italic cells, merged cells (row and column spans) and a caption, with defaults that look finished when none are given. The existing table input works unchanged.
- The `charts`, `mermaid-diagrams` and `tables-and-buttons` skills and the document tools' documentation teach the new blocks and table options.

### Changed

- The rendering settings (`rendering.browser`, `rendering.sandbox`, `rendering.time_limit`) are read from the start-up settings by `spark.rendering.configured_settings()`.
- In personal mode the document tools' file scope carries the turn's database bridge, so a document can name the local user's charts and diagrams.

## [0.3.0rc126] - 2026-12-04

### Added

- Skills in three parts on the skills page: **System Provided Skills** (the built-in skills, with their state, which only an administrator changes), **My Skills** (the skills you made or imported, yours alone until you share them) and, on a server, **Shared Skills** (shared with you, with the owner and your role).
- Skill sharing on a server: the owner shares a skill with everyone or with named active users, as Read-only (see, use, download) or Modifier (also edit its instructions and files), changes or removes a share, and transfers the skill to another active user, keeping modifier access afterwards. Sharing, role changes, removals, transfers and deletes are audited (`spark.skill.shared`, `spark.skill.share_changed`, `spark.skill.unshared`, `spark.skill.transferred`, `spark.skill.deleted`).
- Editing a skill on the skills page (owner or modifier): its `SKILL.md` and its resource files, binary files included (up to 10 MB a file and 20 MB a skill), ready for skills that carry document templates.
- Revision `skill_sharing`: `user_skills`, `user_skill_files` and `skill_shares`. On a server a user's skills live in the database, so every replica and the worker see the same skills; each process materialises the ones it uses into a local cache, where conduit's validation and confined reads still apply.

### Changed

- Skill authoring (`create_skill`, `update_skill`) and skill import write to the acting user's My Skills, so every role but the auditor may author skills (`spark.tools.skill_authoring`); an administrator has no other user's skill unless it is shared. A turn offers the built-in skills, the user's own and those shared with them, and nothing else.
- When two skills a user can see share a name, one is offered: a built-in skill, then the user's own, then the earliest skill shared with them; the others are listed as not offered. A user skill can never take a built-in skill's name.
- On a server, the skills an administrator added to the instance skills folder in earlier releases move on the first visit to the skills page to the earliest active administrator's My Skills, shared read-only with everyone; the folders are kept aside, not deleted.
- The skills page names the four built-in skills (charts, Mermaid diagrams, projects, and tables and buttons).

## [0.3.0rc125] - 2026-12-04

### Added

- Charts and Mermaid diagrams can be rendered to PNG on the server (`spark.rendering`), for the documents Spark writes: drawn as the chat page's Save as PNG draws them, with the bundled ECharts and Mermaid and Spark's theme, at a width and scale suited to documents. Each image has its own headless browser, confined: its own unprivileged user (never root), no network (every request answered only from the bundled assets or refused, no name resolution, an unreachable proxy behind it, a page policy that allows no connection), no extensions, a fresh profile, none of Spark's environment, a time limit and a size limit; failures come back as clear errors. Settings `rendering.browser`, `rendering.sandbox` and `rendering.time_limit`.
- The container image carries Chromium's headless shell from its Debian release (about 560 MB more), with its sandbox off because the container's controls stand in for it; `deploy/check-image.sh` checks the browser is present and renders a chart and a diagram offline as the unprivileged user. Personal mode uses an installed Chrome, Chromium or Edge, and says so clearly when there is none (docs/deployment/rendering.md).

## [0.3.0rc124] - 2026-12-04

### Added

- The chat page carries an AI disclaimer under the prompt box ("Spark utilises AI and can make mistakes. Check all findings and claims."): small, muted, centred and always shown.
- The prompt box grows with its text (typing, a new line, a paste or a value set by script) up to 40% of the window or 12 lines, whichever is smaller, then scrolls inside. It shrinks as text is removed and returns to its start height after a send.

## [0.3.0rc123] - 2026-12-04

### Fixed

- **The budget banner brings back the top-up hint on an exhausted plan.** Since the banner stopped showing the server's refusal message, a used-up plan no longer said how to get going again. The banner now adds it itself: someone who may request a top-up (`spark.admin.connections`, found by asking the plan's own endpoint) gets a "Request a top-up" link to the connection's plan on the Connections page; anyone else is told to ask an administrator. A plan warning and any credit standing never show it.

## [0.3.0rc122] - 2026-12-04

### Documentation

- **The live integration coverage map says which built-in skills each test asserts.** PCV-3.03 said personal mode offers three built-in skills and PCV-4.01 said four; the entries now name the skills each test asserts (charts, mermaid-diagrams and projects in personal mode; those and tables-and-buttons for a server user), and the personal test's docstring matches. No assertion changed.

## [0.3.0rc121] - 2026-12-04

### Changed

- **One list of the modules mypy checks strictly (D326).** The blocking `mypy --strict` step in `ci.yml` and the wave gate now both read `scripts/mypy_strict.txt`, so the two lists can no longer drift. The list is the union of the two (the plans modules were gate only) and adds the tables modules (`spark.tables`, `spark.tools.tables`, `spark.web.endpoints.tables`), which already pass. A test checks every listed path exists and that both the gate and CI read the file.

## [0.3.0rc120] - 2026-12-04

### Fixed

- **The budget banner words a plan as a plan and shows resets in your time zone (D391).** On the chat, debate and panel pages the banner read a plan standing as credits ("410 of 500 credits") with a UTC date. A plan now reads as the plan in its currency ("AUD 410.00 of AUD 500.00", from the server's decimal text, never a float) and a credit standing keeps its credit wording. Every reset, for credits and plans alike, is shown in the viewer's own browser time zone and locale with the date, the time and the zone's short name, so nothing says UTC unless the browser is in UTC. A refusal's own message, which names the reset in UTC or Sydney time, is no longer shown where the standing carries the reset. The reset instants are unchanged.

### Tests

- **Budget banner in a browser.** Headless Chromium, with its time zone and locale fixed through DevTools (Australia/Perth, Europe/London and UTC), checks the plan and credit wording at warning and exceeded, the money formatting, the local reset text and the banner's classes.

## [0.3.0rc119] - 2026-12-04

### Fixed

- **The chat response reports the plan on the managed connection.** After a turn on the managed Bedrock connection the response's budget is now the plan's standing (kind `plan`, in plan currency, the same as the Plan dialog and a refusal show), not the user's credit standing; a turn on any other connection still reports the credit standing. `budgets.standing_after` builds it.

## [0.3.0rc118] - 2026-12-04

### Fixed

- **Plan alerts and applied plan requests in a deployed worker.** The worker's plan watch failed on every tick because the settings accessor was configured only in the web process, so no plan alert was sent and no applied plan request was recognised (Q141). The active worker now installs the instance settings as the web does, before its other duties start: loaded from the database and kept current by the settings listener, so a change saved on the Plan dialog or the settings page reaches it without a restart, with the keys the deployment locks read from the deployment. The mail transport the alerts use now reads the same settings. Stepping down stops the listener.

### Tests

- **Worker plan watch.** The worker's own start-up on PostgreSQL, with nothing passed by the test, sends an alert crossing its threshold once and clears an applied top-up request; a setting saved from another connection reaches the active worker; a locked key is read from the deployment. The live checks for the alerts at 50, 75, 90 and 100% and for the worker clearing an applied request are no longer expected failures, and `docs/live-integration-coverage.md` is regenerated.

## [0.3.0rc117] - 2026-12-04

### Fixed

- **Bootstrap checks the locked mail transport on every run.** A managed deployment that locks `mail.transport` (`ses_role`) and `mail.ses.*` while its start-up settings also name an SMTP host and username failed its second `spark bootstrap` with the SMTP rules, because the locked transport is never stored and the stored SMTP host won. Bootstrap's effective mail values now take every deployment-locked key from the start-up settings, as the instance settings accessor does. An unlocked deployment behaves as before.

## [0.3.0rc116] - 2026-12-03

### Tests

- **Managed plans verification.** A live suite (`tests/live/test_managed_plans_live.py`, integration-marked) builds a managed instance inside the live stack (`tests/live/compose.plans.yaml`: its own database, web and worker, with `bootstrap.bedrock.managed`, the `plans.*` settings and a deployment lock on the mail transport) and answers every AWS call it makes from a local stub (`tests/live/aws_stub.py`: Secrets Manager, Bedrock, STS and SES v2, reached through `AWS_ENDPOINT_URL`; nothing reaches AWS). It covers synthetic shared and client documents read by the worker alone, the deployment lock on every settings route for an administrator, the managed connection locked, calls priced to the cent against a hand-worked example, the alert settings set through their routes, a turn started at 99% finishing and the next refused, a top-up request emailed and applied in the document, a malformed document keeping the last good copy, the suspended message, and an unmanaged instance unchanged. The alerts at 50, 75, 90 and 100% once each and the worker clearing an applied request are strict expected failures: the worker's plan watch does not run in a deployed worker (recorded for a fix). The stub is checked with real botocore clients in the default suite. The month turning at midnight Sydney time with the new month's rates locked, alerts starting again each month and a switched-off alert staying silent are proved in process on SQLite and PostgreSQL with a set clock (`tests/test_managed_plans_month_turn.py`). `docs/live-integration-coverage.md` lists the new cases.

## [0.3.0rc115] - 2026-12-03

### Added

- **Plan alert settings.** The Plan dialog on the Connections page has an Alerts section for the managed Bedrock connection, shown to administrators: a switch for each of 50, 75, 90 and 100%, and who is told (every administrator, or one active user chosen from a list), with the current values. A setting the deployment manages is shown read only with the reason. The section uses `GET` and `PUT /api/connections/{id}/plan/alerts`, which read and write the existing `plans.alerts.*` instance settings through the settings layer (its validation and audit), refuse a locked key (403), a non-administrator (403), a signed-out caller (401) and any connection that is not the managed one (404), and refuse a recipient who is not an active user (400). No new setting or migration.

### Tests

- **Plan alert settings.** Values round-trip, a recipient who is not an active user is refused, a locked key is refused and shown read only, each refusal, a threshold switched off staying silent and the named recipient alone receiving the next alert, on SQLite and PostgreSQL.

## [0.3.0rc114] - 2026-12-03

### Documentation

- **Managed Bedrock plans.** An operator guide (`docs/deployment/managed-plans.md`: the deployment-locked keys, the `plans.*` start-up settings, the Amazon SES sending role, `bootstrap.bedrock.managed`, what the task role, the cross-account secret and its customer managed key and the Budgets backstop need, how the plan documents are kept, alerts and plan requests), an administrator guide (`docs/managed-plans.md`: the plan view, the stop at 100%, alerts, plan requests and what stays with the client), the rates reference reviewed against the code, and links from the deployment index, the documentation index and the README.

## [0.3.0rc113] - 2026-12-03

### Added

- **Plan alerts.** On the managed Bedrock connection an alert is emailed at 50, 75, 90 and 100% of the month's plan (top-ups included), each one switchable (`plans.alerts.50.enabled`, `.75`, `.90` and `.100`; 50 is off by default) and sent to every administrator or to one named user (`plans.alerts.recipients`). Each threshold is sent once per plan month: it is claimed in a new table (`plan_alert_sent`) before it is sent, a jump past several thresholds sends only the highest enabled one, and a threshold that was off is never sent late. The message names the connection, the percentage, what has been used and is left, and the reset in Sydney time, with a link to the plan view, and carries no conversation content. A send that fails (for example with no mail transport) is audited (`spark.plans.alert_failed`) and tried again after 15 minutes. The check runs every minute on the active worker.
- **Plan requests.** An administrator can ask the provider for a top-up (this plan month) or a plan change (from next month) from the Plan dialog on the Connections page, choosing from the options the plan documents offer. The request is emailed to the deployment's `plans.requests.to_address` (start-up configuration, never stored) with the client id, a reference, the option, the requester's name and address and the instance address, and is recorded as pending (`plan_requests`) only if the email was accepted: with no address or no mail transport it fails visibly. One request may be pending per connection, at most three may be made in 24 hours, and an administrator can cancel a pending one (`GET`, `POST` and `DELETE /api/connections/{id}/plan/requests`). The plan documents are then read every few minutes; when the client document shows the request applied (a top-up carrying its reference or raising the month's total by its amount, or the new plan from its effective date) it is cleared and the requester is told, or every administrator if the requester has gone. A request still pending after 30 days, or a top-up request whose month has ended, expires. Sent, cancelled and applied requests and alerts are audited as `spark.plans.*`.

### Tests

- **Plan alerts and requests.** Each threshold once, a disabled threshold silent, a named recipient alone, an address-less recipient skipped, a failed send recorded and retried, a new month starting again, racing checks; a request with no address or transport failing visibly and recording nothing, one pending, the day's limit, hidden and other-currency options, applied by reference, by total and by the plan's effective date, expiry; the routes with a non-administrator refused; the migration on SQLite and PostgreSQL.

## [0.3.0rc112] - 2026-12-03

### Added

- **The managed Bedrock connection (server mode).** `bootstrap.bedrock.managed` (with the Region and the `plans` settings) marks the deployment's Amazon Bedrock connection as managed by the provider (`connections.managed`, a new migration). Its service, credentials, Region, residency and processing can only be changed by `spark bootstrap`, and it cannot be deleted: `PUT /api/connections/{id}`, `PUT /api/connections/{id}/regions` and `DELETE /api/connections/{id}` answer 409 with "This connection is managed by your provider." The client's administrators keep its name, whether it is enabled, its models, its metering and its assignments. The Connections page shows it as "Managed by your provider" without Edit, Regions or Delete. When the plan documents can be read, bootstrap sets its metering weights and model tiers once from the plan's rates, unless an administrator has set metering already.
- **The plan meter and its stop.** Every call on the managed connection is priced in the plan's currency from the month's locked rates and written to a new plan ledger (`plan_usage`, keyed on conduit's call id) in the same transaction as its usage row; a call made before the plan documents could be read is priced later. The plan month is the calendar month in Sydney. Once the month's plan and top-ups are used, a new request on the managed connection is refused (`PlanExhausted`, a `BudgetExceeded`) with a message naming the reset at 00:00 Sydney time, audited as `spark.usage.refused` against the plan month, and the plan documents are read again soon. While the plan cannot be read, new requests on it are refused (fail closed). A turn already running finishes; other connections, self-hosted instances and personal mode are never stopped by the plan, and credit allowances are unchanged.
- **The plan view.** `GET /api/connections/{id}/plan` (administrators; 404 for any other connection) gives the plan month, the plan and its top-ups, what has been used and is left, the reset, when the month's rates were locked and the last reads of the plan documents, shown from a Plan button on the Connections page.
- **Suspended by the provider.** When Amazon Bedrock refuses a call on the managed connection, Spark asks Bedrock once more with an empty request: an access denial means the provider has suspended the account, and the user sees, for a connection named Bedrock, "Bedrock has been suspended by your provider. Ask your administrator to contact your provider." The answer is kept for five minutes; the suspension is audited (`spark.plans.suspended`) and the plan documents are read soon, at most once every five minutes. Other refusals and other connections are unchanged.

### Changed

- **Bootstrap stores no mail setting the deployment owns.** A key in `deployment.locked_keys` is skipped when `spark bootstrap` seeds the start-up mail values, and its name is logged.

### Tests

- **The managed connection and its plan.** The migration and its downgrade; the repository lock; every connections route, enumerated; bootstrap's managed flag, default metering and locked mail keys; the ledger and the stop on SQLite and PostgreSQL: a turn started at 94.5% finishes and the next is refused, two users racing past 100%, exactly 100%, a top-up, the Sydney month turning, another connection never stopped, unavailable plans, self-hosted and personal mode unchanged; the suspended probe with botocore's Stubber.

## [0.3.0rc111] - 2026-12-03

### Tests

- **Each person's live MCP connection is their own.** The live expiry tests shared one network transport between every person's client, and a client closing its own transport (on disconnect, or after a sign-in) closed it for everyone, so another person's call could fail depending on timing and test order. The shared transport is now closed only by the test, and a test checks that one client closing leaves it open and that one person signing out leaves the other connected.

## [0.3.0rc110] - 2026-12-03

### Fixed

- **A shared MCP server that is not connected says so instead of failing the tool call.** When a shared server is reconnecting or has failed, or its connection is lost with a call, the manager notes the loss, starts reconnecting and answers a tool result with `isError`, plain words for the model and `mcpStatus` (`server`, `status`), so the conversation's status line appears in a real turn. A call that fails on a connection still open is still reported as a failed call.
- **A sign-in refused during a per-user call is reported as expired at once.** When a person's token is refused mid-call and the authorisation server refuses the refresh (conduit drops the tokens and the connection ends with the call), the first call already answers `sign_in_expired`: in the tool result's `signInRequired`, in the person's state at `/mcp/servers`, and their connection is closed. Before, the call failed as "closed", the person still showed as connected, and the card appeared only on the next call.
- **Actions run by the worker reach the MCP servers their owner's roles are granted.** `WardenOwners.resolve` adds the `spark.mcp.<server>` grants of the owner's roles, read at run time from `mcp.servers` by the same rule a request uses (`grant_permissions`), so a scheduled run reaches the same servers as Run now. An owner without a granted role still gets none, and a suspended or deactivated owner still runs nothing.
- **The conversation's tools list names every MCP server granted to the caller.** `GET /chat/{id}/api/tools` lists each granted server whether or not it is connected, with `sign_in_mode` and the caller's own status, and a per-user server's tools from the shared list, so they can be switched on and off per conversation before and after the person signs in. A server not granted is never listed. Before, a server whose shared client was not connected was left out, so a per-user server never appeared there.
- **The per-user MCP sign-in window speaks to the person and closes itself.** After a person signs in to a per-user server, the window says they are signed in as themselves and can return to Spark, then closes itself after a moment when Spark opened it; a failed sign-in stays open to be read. The shared sign-in keeps the administrator's wording. No token, code or state is in the page.

### Tests

- **Lost and expired MCP connections.** Shared servers failed, reconnecting, found gone and lost mid-call; a live per-user session over the stub MCP server and the synthetic authorisation server whose token and refresh are refused (the first call, the person's state, signing in again, another person untouched). Three earlier tests that expected a shared server's state to be raised now read it from the result.
- **The worker's MCP grants (PostgreSQL, warden).** The owner's permissions hold their roles' grants and no other server's; an owner without the role and an inactive owner; grants read at each resolve; through the worker's own run, a per-user server reached as the signed-in owner, and left out when the owner is not signed in or lacks the role.
- **The tools list and the sign-in window (PostgreSQL, warden, a real browser).** Every granted server listed with the caller's state, per-user tools from the shared list switched per conversation, a server not granted never listed; a shared server lost with a call in a real turn through the stub model showing the status line; the per-user pop-up's wording and closing itself through the tools panel, a page that is not a pop-up staying open, shared and failed pages staying open, and the real callback route.

## [0.3.0rc109] - 2026-12-03

### Added

- **System mail through Amazon SES after assuming a sending role, with no mail credential stored.** A new instance setting, `mail.transport`, chooses `smtp` (the default, as before) or `ses_role`: Spark's own AWS credentials (on AWS, the task role) assume `mail.ses.role_arn` in `mail.ses.region`, with the session name `spark-<mail.ses.instance_id>` and the optional `mail.ses.external_id` secret (`mail_ses_external_id`), and send each message with SES v2 `SendEmail` from `mail.ses.sender_address` (`mail.ses.sender_name`), through `mail.ses.configuration_set` when one is named. The role's credentials are kept in the process's memory only, for an hour, and assumed again five minutes before they expire or when the settings change, by one caller at a time. Every failure gives a fixed reason (the role could not be assumed, the sender is not set up in Amazon SES, sending is paused, and so on), never AWS's message, an account id or an ARN, and botocore's own logging is dropped during a mail call. The settings are checked together before they are saved and by `spark bootstrap`, which stores them from start-up values and sends the first administrator's invitation through the role. See `docs/deployment/identity.md` (Amazon SES through a sending role) for what the sending role and the task role must allow. **Administration > Mail** offers the transport and the sending role's settings beside SMTP (the external id as a secret, never shown), refuses a combination that cannot send before anything is saved, and keeps **Send test message** when the deployment manages every mail setting; the test answer names the transport it went through (`via`). Personal mode neither shows nor accepts any of them.
- **One system mail interface.** `spark.mail.SystemMessage` (a registered kind, one to fifty recipients, a subject, text and optional HTML) is sent with `spark.mail.send`, `send_quietly` or `deliver`, one copy per recipient, through the transport in force. warden's invitations, resets and notices, the administrator's test message, and the conversation and project notices now all go through it, and each copy is audited as `spark.mail.sent` with its kind, the transport and whether it was sent (or why not), never an address, a subject or content. With no transport, warden's links are still shown to administrators once and Spark's notices are not sent. The test message goes through whichever transport is in force.

### Tests

- **The SES sending role, stubbed.** botocore's Stubber for STS and SES v2: the request each message makes, the session name and external id, credentials reused until five minutes before expiry and refreshed once under eight concurrent senders, dropped when SES refuses them, every refusal's fixed reason, the timeout, and the test message and notices through the role. A run with botocore signing and logging real requests at DEBUG on every logger finds no credential, signature, address, subject or body in any record. Through the app on PostgreSQL, an invitation and the test message go through the role and are audited without the address, and `spark bootstrap` invites the first administrator through it. Every guard was mutation-checked.

## [0.3.0rc108] - 2026-12-03

### Added

- **Settings managed by the deployment (server mode).** A hosted deployment lists the instance settings it owns in its start-up configuration, `deployment.locked_keys` (exact keys, or group prefixes ending in `.*` such as `mail.smtp.*`; `SPARK__DEPLOYMENT__LOCKED_KEYS` comma-separated). Spark takes a locked setting's value from the same start-up configuration at the key's own dotted path (a secret from the konfig secrets store), ignores any value stored in the database for it (listed once at start-up, by name), and lets its own code read it through the settings accessor as before. No page or API shows a locked setting or which locked secrets are set: the Administration settings pages show "Managed by your provider" in its place. Any request naming a locked key is refused 403, for every role including administrators, nothing in it is saved, and each refused key is audited as a failed settings or secret change naming the key, never a value; the repository, the instance settings cache and the secrets writer refuse a locked key as well. Start-up stops, naming every problem by key and never a value, on an unknown, malformed or unlockable entry, a prefix that matches nothing, a locked setting with no or an invalid value, or a lock in personal mode. `mcp.servers`, `skills.disabled_builtin` and the two `buttons.*` settings cannot be locked in this release. `spark.instance_settings.is_locked(key)` and `locked_keys()` answer for other code. See `docs/configuration.md` (Settings Managed by the Deployment).

### Tests

- **The deployment lock.** Start-up validation and the helpers; the accessor, repository and secrets writer on SQLite and PostgreSQL; every settings-area route, enumerated so a new one fails until it is listed with its guard, checked on PostgreSQL for no locked value or control in any read and no locked key changed by any write, for every role; the pages' notices; bundles; personal mode unchanged. Every guard mutation-checked.

## [0.3.0rc107] - 2026-12-03

### Added

- **Managed plan rates (`spark.plans`).** A Cognisn-hosted instance's managed Bedrock connection can be priced in its monthly plan's currency (AUD or USD). Two versioned documents, a shared rate document (AWS's USD price per million tokens for each base model, inference profile type and Region, for input, output, cache read and cache write tokens; the USD to AUD rate, buffer and margin; the plan catalogue) and a per-client document (plan amount and currency, top-ups by month, negotiated and hidden options, and margin, buffer or price overrides), are defined as pydantic models with `schema_version` 1 and exported as JSON Schema to `docs/schemas/` for the spark-plans repository (`python -m spark.plans.schema export|check`). Money is a decimal string in both. The active worker reads both from Secrets Manager by full ARN in the ARN's Region (start-up, daily, and every five minutes while `Plans.refresh_soon` is set), validates them together (schema, this client, absolute bounds, every enabled model priced, no value beyond twice or half the last good copy unless confirmed) and keeps the last good copies in the database (`plan_documents`); a failure keeps them, and is logged and audited once (`spark.plans.read_failed`) without any document value. The cost of a call is `usd x (1 + margin)`, and for AUD `x usd_aud x (1 + buffer)`, exact and rounded once, half up, to millionths; a call with no price is priced at the highest applicable price and reported once a day per key (`spark.plans.price_missing`), never refused. `aws_equivalent` gives a plan amount's AWS cost (truncated). The rates, plan amount and currency in force on the first day of each plan month (the calendar month in Australia/Sydney) are locked once in `plan_month_locks` (revision `plan_rates`); top-ups are read live. Three start-up settings, `plans.rates_secret_arn`, `plans.client_secret_arn` and `plans.client_id`, switch it on; unset, nothing runs. See `docs/managed-plans-rates.md`.

### Tests

- **Managed plan rates.** Worked examples for AUD and USD plans, each profile type and a per-client override; seeded property tests that the cost of the inverse and the inverse of the cost agree within the rounding bound; the Sydney month across the hour the UTC month has not turned and both daylight saving changes; the lock written once under racing writers on SQLite and PostgreSQL; the reader through botocore's Stubber (cross-account ARNs, refusals, an unreachable endpoint, malformed and out-of-bounds documents, a missing price), each keeping the last good copy and never logging a value; the polling schedule; and the migration's upgrade and downgrade on both engines. Every guard is mutation-checked.

## [0.3.0rc106] - 2026-12-03

### Added

- **An opt-in notification for a waiting permission prompt.** A new **Alerts** button in a conversation's toolbar asks the browser for notification permission when it is clicked (never on load, and never because a prompt arrived) and keeps the choice in that browser only. When it is on, a permission prompt that arrives while the page is hidden shows one notification, "Permission needed", carrying the tool's name and nothing else; clicking it focuses the tab, and it closes when the prompt is answered or ends, or when the page is seen again. A blocked or unavailable Notification API is said plainly and changes nothing else. A new script, `static/js/prompt-notification.js`; no server change. See `docs/security.md` (Notifications for a waiting prompt).

### Tests

- **The notification in a real browser.** A hidden page notifies once and closes on answer, a queued prompt adds none, a visible page never notifies, nothing is asked without a click, a notification carries only the tool's name, and denied and unsupported browsers are told so; each rule mutation-checked.

## [0.3.0rc105] - 2026-12-03

### Added

- **MCP sign-in for each user (part 4: the pages).** On **Administration > Tools and MCP servers**, the Edit MCP Server dialog offers a **Sign-in mode** for an OAuth server (shared, or each user signs in), labelled and explained, and the server list shows each server's state in words, how many people are signed in to a per-user server, who (names only, behind **Show who**) and **Revoke** for one person, after a confirmation. A per-user server no longer offers the administrator's shared **Sign in**. In a conversation's **Tools** tab each granted server shows the person's own state (signed in, sign-in expired, not signed in, reconnecting, failed) and, for a per-user server, **Sign in** (a pop-up on the authorisation server; the panel updates when it closes, and a blocked pop-up is explained) or **Sign out**; a granted server the tools list leaves out while it is not connected is listed under its own heading. A new script, `static/js/mcp_sign_in.js`, draws these and a sign-in card in the conversation for a tool that needs the person to sign in, which offers **Try again** once they have, and a plain status line for a shared server that is reconnecting or failed. No token, code or state is placed in a page or its address. See `docs/mcp-integration.md` (choosing a sign-in mode, signing in to a server).
- **A tool's MCP sign-in state reaches the conversation.** When an MCP tool call is refused because the person must sign in, or because a shared server is reconnecting or has failed, the tool event the page receives now carries the server's name and state (nothing else from the result), so the sign-in card and the status line appear during the turn rather than only from a stored result. The conversation manager adds the two fields to its tool event, the stream passes them on reduced to server and state, and the page hands them to the chat.

### Tests

- **The sign-in state from tool to page.** Unit tests for each hop (the conversation manager's tool event, the stream's `tool_complete` event, the page's hand-off), each mutation-checked, and a browser test through a stub-model turn: the call is refused, the card appears once, the person signs in, **Try again** sends the retry and the tool then runs as that person.
- **The sign-in pages in a real browser.** Server mode on PostgreSQL with the synthetic authorisation server behind a local stand-in: the administrator's list, people and revoke (one person only, after a confirmation), the dialog's sign-in mode, a person signing in and out from the tools panel while another person's sign-in stays theirs, a blocked pop-up that starts nothing, and the sign-in card (a refused sign-in, then Try again), with no token, code or state in the page.

## [0.3.0rc104] - 2026-12-03

### Added

- **MCP sign-in for each user (server mode, part 1: the setting and the token store).** An OAuth MCP server in the `mcp.servers` instance setting takes `sign_in_mode`: `shared` (one sign-in for the instance, as before, and what every existing server reads as) or `per_user` (each person granted the server signs in as themselves). `per_user` is refused on a server that does not use OAuth. Each person's tokens are kept in the database (`mcp_user_tokens`, revision `mcp_user_tokens`), never in the secrets store: sealed with AES-256-GCM under a data key held in the secrets store (`mcp_token_key_<id>`, made on first use), with the server, the user and the key bound into each seal so a row copied to another user or server does not open, a version for compare-and-swap writes and a refresh lease so one process at a time refreshes a person's tokens. Pending per-user sign-ins are recorded in `mcp_sign_ins` (no token, code or verifier) so a callback reaching another web replica can be handed on.
- **MCP sign-in for each user (part 2: connections, statuses and reconnection).** A `per_user` server is called through the caller's own connection, made with their own tokens (opened at first use, closed after ten minutes idle, at most 64 per replica); a call without a person is refused. A person who is not signed in, or whose sign-in was refused, gets a tool result carrying `signInRequired` and plain words telling the model to ask them to sign in, instead of an error. Shared and per-user connections report a state (`connected`, `signed_in`, `connecting`, `reconnecting`, `failed`, `not_signed_in`, `sign_in_expired`, `busy`), and the "not connected" error now names it. A connection that is lost or does not open is retried with backoff (2 s doubling to 5 minutes, with jitter) for up to 30 minutes, then left `failed` until its next use; refused tokens are not retried. Losing, restoring and giving up on a connection are audited (`spark.mcp.connection.lost`, `.restored`, `.failed`). Removing a per-user server, switching it to a shared sign-in, or changing its address, client or issuer removes everyone's tokens; a person no longer granted the server loses theirs; each removal is audited (`spark.mcp.oauth.user_revoked`) and the tokens are revoked at the authorisation server where it offers revocation (RFC 7009, best effort).
- **MCP sign-in for each user (part 3: the routes, the callback on any replica, actions).** A signed-in person lists their granted MCP servers with their state (`GET /mcp/servers`), and signs in to and out of a per-user server as themselves (`POST /mcp/servers/{name}/sign-in`, `.../sign-out`); an API key is refused and a server not granted answers 404. Each sign-in has its own binding cookie (`spark-mcp-oauth-<12 hex>`), and its callback stores tokens only for the person who started it. A callback that reaches another web replica is handed, sealed, to the replica holding the sign-in over PostgreSQL `LISTEN`/`NOTIFY` (`spark_mcp_sign_in`), so replicas need no sticky sessions. An instance administrator sees who is signed in to a per-user server (names and times, `GET /settings/mcp/api/{name}/users`), revokes one person (`POST .../users/{user}/revoke`) and rotates the data key (`POST /settings/mcp/api/token-key/rotate`), but cannot sign in for everyone. An hourly sweep on each web replica removes the sign-ins of people no longer active or no longer granted. An action connects a per-user server with its owner's own sign-in and never lists it through anyone else's. The settings list shows each shared server's connection state. See `docs/mcp-integration.md`.

## [0.3.0rc103] - 2026-12-03

### Fixed

- **Web and worker wait for bootstrap instead of failing when they start too early.** On PostgreSQL, a web or worker process that checked for bootstrap while `spark bootstrap` was running, after it had created the restricted login but before it had granted it its schemas, failed with `relation "bootstrap" does not exist` (or `permission denied for schema warden`) instead of waiting; one started on a database `spark migrate` had not yet reached failed the same way. A table that does not exist yet now counts as the bootstrap record or the signing key not being there yet, on PostgreSQL and SQLite, and a login that cannot yet use the `spark` or `warden` schema counts as the database login not being ready, so the process logs that it is waiting and starts once bootstrap is complete. Only a missing table is treated this way: any other database error still stops start-up.

### Tests

- **The bootstrap wait tests no longer depend on timing.** The waits' sleep is replaced by one the test controls, so each check runs at a point the test chose and never while bootstrap is running. New cases cover web and worker started on a database that has not been migrated, a login bootstrap has created but not yet granted, the record check on SQLite without its table, and other database errors still escaping.

## [0.3.0rc102] - 2026-12-03

### Fixed

- **A tool permission prompt in a tab you are not looking at no longer times out before you see it.** A prompt waited 2 minutes from the moment any page of the sender's had the conversation open, and a page counted as open even in a background tab or behind another application, so the prompt could end unanswered and its dialogue close before the user looked. A page now says whether the user can see it, with its message, with its live view and on each change (`POST /stream/presence`, behind CSRF and the conversation's read access, nothing stored or audited), and a hidden page does not count: while every page of the sender's is hidden the prompt waits up to 10 minutes, and the 2 minutes start when a page with the prompt can be seen. Agent model approvals wait the same way. Only the sender's own pages count in a shared conversation. A page from before this release, or one that cannot report, counts as open while it is, as before. See "When a prompt times out" in `docs/security.md`.

## [0.3.0rc101] - 2026-12-03

### Tests

- **Browser tests no longer depend on the internet (wave 43).** `start_browser` answers every request to a host other than this machine from the local copies in `tests/browser_assets/` (Bootstrap 5.3.3, Bootstrap Icons 1.11.3 and highlight.js 11.9.0, the exact files the templates name, each with its licence; the Google Fonts stylesheet is answered with an empty one) and refuses anything else, and the browser resolves no name but this machine's, so a slow or failed CDN fetch can no longer break a page under test (`ReferenceError: bootstrap is not defined`). `tests/test_browser_assets.py` fails when a template or script gains an external URL with no local copy, and loads the pages' own URLs in a browser with every other host blocked. Product templates and static files are unchanged; the copies are not in the wheel.

## [0.3.0rc100] - 2026-12-02

### Fixed

- **An MCP server that restarts no longer leaves its tools failing until an administrator steps in.** A streamable HTTP server that restarts, redeploys or expires a session answers the old session id with 404 Not Found, and every later call failed with `could not complete the call (rejected)` until the server's settings were saved again. Spark now opens a new session for that server by itself, once for all the calls that found the old one dead, with the same settings, credentials and OAuth token store, and logs one WARNING naming the server; a connection whose transport ended is re-opened the same way. A listing is repeated on the new session. A tool call is repeated only when its own request was answered 404 for the old session or refused before it was sent, so a tool the server may have run is never run twice: that call fails as before and the next call uses the new session. Nothing new is audited. SPARK's own HTTP transport for MCP servers now ignores proxy and certificate environment variables, as conduit's own client does.

## [0.3.0rc99] - 2026-12-02

### Tests

- **Browser tests run on Linux Chrome (wave 42).** The phone cases (`test_the_phone_overlay_fits_the_screen`, the tool permission dialogue at phone width) are sized by device-metrics emulation over the DevTools protocol instead of `--window-size`, because headless Chrome on Linux will not open a window narrower than 500 px. The MCP refresh test waits for the browser to scroll the section into view before it measures the control, which Chrome on Linux does a frame or more after the link click.
- **A browser a test starts can always be stopped.** `tests/test_preview_renderers.py` gains `start_browser` (the browser and its helpers in a group of their own, optionally sized by emulation) and a bounded `stop_browser` (terminate, then kill the group, each with a limit; it raises if the browser will not exit). It signals with the `os.kill` captured at import: the `host` fixture of `tests/test_user_scoping_web.py` replaces `os.kill` for the whole test, so `Popen.terminate` and `Popen.kill` did nothing and `wait()` blocked for ever, hanging the PostgreSQL step in `tests/test_shared_presence_browser.py` and leaving headless Chrome processes behind. Every browser test now starts its browser through `start_browser`.

## [0.3.0rc98] - 2026-12-02

### Tests

- **Tables and buttons verified live, end to end (wave 42).** A new live suite (`tests/live/test_tables_buttons_live.py`, `tests/live/test_tables_buttons_personal_live.py`) runs tables and buttons on the slot's stack against a synthetic KVASIR-shaped MCP server (`tests/live/kvasir_synthetic.py`, synthetic documents only, with its own offline tests), with an owner, a Contributor, a Read-only member and a non-member: a table filled from a search; sort and filter for every cell type; CSV and Excel downloads of the view and of all rows, opened as files, with the formula guard; paging to the last of 5,000 rows and the row limits at their edge; View native and View PDF (a rendition job) in the preview pane, kept as artefacts; tag toggles with live state, including a change made directly in the library; a bulk tag confirming its count once; each role clicking as itself and a non-member refused; destructive, unclassed and switched-off tools refused; reply buttons locking, multi-select and a member choosing; the click note in the next turn's context; personal mode; the tables-and-buttons skill switched off by an administrator and on again; and a Chromium check of the coding table and reply buttons in both themes at desktop and phone width. MCP tool hints are a strict expected failure until they reach SPARK. The 17 cases are registered as suite `tables-buttons` in the live coverage page. The live model stub now answers a tool result followed by the turn context, which since 0.3.0rc95 arrives as a user message of its own, takes its directives only from the user's words (the turn context can quote earlier turns), and records the context of each request.
- **The deploy and image script tests run their `aws`, `curl`, `crane` and `cosign` stubs with the virtual environment's Python.** The shim resolved the environment's `python` symlink to its base interpreter, which on Linux with uv does not see the environment's packages, so every stub call failed with a missing module.
- **The web wait test binds the freed port as uvicorn does.** It checked that the port was free with a plain bind, which on Linux is refused while the closed listener's connections are in TIME_WAIT; it now sets `SO_REUSEADDR`, as uvicorn does, so it still fails while anything listens.

## [0.3.0rc97] - 2026-12-02

### Fixed

- **An unanswered tool permission prompt no longer blocks a tool for the rest of a conversation.** A prompt that timed out, or ended because the turn stopped or the page went away, used to be stored as a deny, so every later call of that tool in the conversation was refused without asking, and the model blamed the environment. Now an unanswered prompt refuses only that call and stores nothing; the model is told the prompt went unanswered, that the user may not have seen it and that nothing ran, and the tool asks again at its next use. The server log's WARNING now names the conversation (never the tool's input). Existing stored denies from before this fix stay until they are cleared.
- **A stored deny explains itself.** A call refused by a deny stored earlier in the conversation now tells the model it was the user's earlier choice, not a restriction on the tool, its input or the instance, and that the user can allow it again from the conversation's tools panel; the server logs a WARNING naming the tool and the conversation. The first Deny's message adds that it is the user's choice, not an environment restriction.
- **Prompts are less easily missed.** A second permission prompt raised while one is on screen (agents running tools side by side) now waits its turn instead of replacing the first, which then went unanswered; a page in a background tab shows "(Permission needed)" in its title while a prompt waits; and a prompt from the page's own stream opens through the same dialogue code as a prompt offered to another tab.
- **Diagram drawing failures reach the model.** When the chat page draws a diagram card it reports the outcome once per file per page load (`POST /charts/api/<file id>/drawn`, behind CSRF, only from someone who may read the conversation, with Mermaid's message cut to 300 characters and never the source). At the conversation's next turn the model is told once, in the turn context, which diagram could not be drawn and Mermaid's error, as data; a newer diagram with the same title that draws clears it. Outcomes are kept in memory per process.
- **`create_diagram` checks flowcharts for the commonest mistakes.** Before a flowchart is kept, unquoted brackets in a node label, link label or subgraph title, a double quote inside a label, a node named `end` and a first line that is not a diagram type are refused with the line number and the fix (never quoting the source). The check never refuses a diagram Mermaid draws; a browser test runs the vendored Mermaid over the same corpus. The success message says the diagram is drawn in the browser and a failure is reported at the next turn.

### Added

- **Stored tool decisions can now be cleared.** The conversation's tools panel lists the owner's stored tool decisions in the conversation (allowed or denied) with a Clear button each, so the tool asks again at its next use, and lists their decisions for all conversations, read only (`GET /chat/<id>/api/tools/decisions`, `POST /chat/<id>/api/tools/decisions/clear`, owner only).

## [0.3.0rc96] - 2026-12-01

### Fixed

- **Buttons in tables now work in conversations.** `create_table` checked a buttons column against the sender's tools, but the conversation manager never gave it them, so every buttons column was refused with "buttons are not available here". A turn now passes the sender's tools for the conversation (as their buttons would be bound and run), only inside a conversation with a known sender; outside one a buttons column is still refused.

## [0.3.0rc95] - 2026-12-01

### Fixed

- **Prompt caching covers the conversation's history, and the system prompt stays the same from turn to turn.** With prompt caching on, every model call now places cache breakpoints after its history as well as after the tools and the system prompt: one at the end of the history and one where the previous call's history ended, four at most (three on Amazon Nova). Each call of a tool loop, and each later turn, reads what the call before it sent from the cache instead of sending the whole history, tool results included, as uncached input. What changed every turn inside the system prompt (the date and time, the retrieved context, the knowledge graph block, the attached files line and the button click note) moves to a turn context block that ends the latest user message, after the cached part: framed as added by SPARK and not the user's words, with the same content and untrusted-content marking as before, never stored. The order is the same with caching off or on a model without it, which then gets no breakpoints. Chat turns, scheduled actions, sub-agents, debates and panels all cache this way; compaction and knowledge extraction calls are unchanged. On a synthetic two-turn investigation of six tool calls, simulated through conduit's Bedrock mapping, uncached input falls from 97,412 to 1,184 tokens.

## [0.3.0rc94] - 2026-12-01

### Added

- **A built-in tables-and-buttons skill (TB14).** Spark now carries a fourth built-in skill, `tables-and-buttons`, bundled read-only beside `charts`, `mermaid-diagrams` and `projects`, available in both modes to every user and following the administrator's switch for built-in skills. It teaches the table definition with an example for every cell type, filling rows from a tool result (with the field mapping), a file or inline, both kinds of button (in a table row and under a reply), which tools buttons may run (read and write, never destructive) and what a refusal means, toggles and the list toggle for KVASIR tags, open buttons, bulk buttons and their confirmation, when to offer reply buttons rather than asking in text and multi-select sets, a worked document review and coding table, the limits, and titles (short and specific, no file extension, never "Untitled"). The coverage test now fails on any table definition field, cell type, format key, source field, button definition field or `create_table` and `add_buttons` parameter the skill does not name, every example is checked by the validators Spark uses, and the `charts` skill points to the new skill for tabular data. The `create_table` tool documentation now describes buttons columns and `table_buttons` instead of calling them reserved.

## [0.3.0rc93] - 2026-12-01

### Added

- **Buttons in tables.** `create_table` now takes the `buttons` cell type: a buttons column holds one or more button definitions as `add_buttons` takes them (action, toggle and open buttons), whose arguments take values from other columns of the row with `{"$column": "<name>"}`, hidden columns included, with an optional `export` (`omit`, or `state` to download the labels of its toggles that are on) and `tags_column` (a shown tags column the toggles refresh). `table_buttons` are action buttons over several rows: the argument named by `targets` is filled with a column's values from the rows chosen, and `scopes` says whether the user may tick rows, take the current view or take all rows. The buttons are checked through the buttons validator with the tools the sender has in the conversation and the button policy, then every row gets its own saved buttons with that row's values, checked again against each tool's schema, in one button set of the conversation; a row with no value for a column a button uses has no such button, and the model is told. A table with buttons has at most 500 rows, 12 buttons a cell and 3,000 buttons in all; a buttons column cannot be sorted or filtered, and is never filled from a source. The stored table keeps the set's id and each row's button ids, never a call. The tool reaches the sender's tools through the tool configuration key `spark.tables.buttons.TOOLS_KEY`; without it a buttons column is refused with a reason.
- **Buttons in table rows on the page.** A page of a table answers each row's buttons as the viewer may use them (label, class, whether they may and why not, and what hover shows, from the saved call), and its table-level buttons with the rows each scope covers; the saved calls never leave the server. `tables.js` draws them in the cells through `buttons.js`, keeps them with their row on paging, sorting and filtering, and moves between them with the arrow keys. The new `GET /tables/api/<file id>/rows?rows=...&fresh=0|1` reads the toggle states of the rows on screen only, as the viewer, sharing one read between toggles of the same call and keeping it for 15 seconds; the page asks once a page is drawn, and for a row again after each click, which also refreshes the tags column the buttons name. A failed click shows its notice and the state as it is. Rows can be ticked, and the new `POST /tables/api/<file id>/bulk` runs a table-level button over the ticked rows, the current view or all rows (at most 500), checked again for the person clicking; a write over several items asks once with the count and is confirmed through the buttons click route. A row id outside the table's snapshot is refused, a cell draws only its own table's buttons, Read-only members get read buttons and see toggle states, and a removed member is refused at once. Downloads leave buttons columns out, or write the labels of the toggles that are on, read as the person downloading. `SparkButtons.draw` takes `states`, `refresh` and `onDone` options, and `SparkButtons.apply(states)` shows states read by the table.

## [0.3.0rc92] - 2026-12-01

### Fixed

- **Every PostgreSQL test has a 600 s timeout, set in one place.** A `pytest_collection_modifyitems` hook in `tests/conftest.py` gives each collected test marked `postgres`, or parametrised onto `postgresql` (the `spark_db` and `sync_db` fixtures among them), a 600 s timeout (`POSTGRES_TEST_TIMEOUT_S`), unless the test already asks for longer. Every other test keeps the suite's 60 s default. Under load single PostgreSQL tests took up to about 196 s, and on Windows one pytest-timeout ends the whole session. The per-file 600 s marks added in rc91 are removed as redundant, and the SQLite cases of `test_scheduler_mcp_oauth.py` `TestServer` no longer carry one; the hook is covered by `tests/test_conftest_timeouts.py`.

## [0.3.0rc91] - 2026-12-01

### Fixed

- **The wave gate no longer stops on a slow PostgreSQL test or a month boundary.** The PostgreSQL tests that migrate a database from base (the `*_migration` suites, the vector store migration tests and the server cases of `test_scheduler_mcp_oauth.py`) carry their own 600 s per-test timeout, measured against a worst case of about 200 s on a loaded machine, because pytest-timeout ends the whole session on Windows when one test reaches the suite's 60 s. Every other test keeps the 60 s default. `test_usage_meter.py` now freezes the clock the usage repository stamps rows with and reads the expected period from it when each test runs, not at import, so a run that crosses 00:00 UTC on the first of a month still passes; a new test records calls either side of a month boundary.

## [0.3.0rc90] - 2026-12-01

### Added

- **Tables the AI makes, filled and drawn by SPARK.** A new `create_table` tool (documents category) takes a title, a SPARK table definition and an optional caption: columns (name, cell type, format, hidden) and the rows in exactly one of three forms: inline, a CSV or Excel file of the conversation (read through the charts reader, with the same scoping), or an earlier tool result of the same conversation named by its tool use id or tool name, with a closed field path per column (keys and list positions, no wildcards or expressions). SPARK reads the stored result itself, so ids reach the table exactly as the tool returned them, and only results the sender can read in this conversation are found; an error, a withheld result, a result cut at the tool result limit and content that is not JSON are refused with what to do instead. Cell types are text, number (decimals, unit, thousands), date, date and time (shown in the viewer's time zone), yes or no, and tags; `buttons` is reserved for a later version; hidden columns carry ids. There are no link or HTML cells. A value that cannot be read as its column's type is left empty and counted in the result. The definition's vocabulary and limits are data (`spark.tables.schema.describe()`): at most 5,000 rows, 30 columns, 1,000 characters a text cell, 20 tags a cell, 8 MB stored. Each table is kept as a file of the conversation (kind `table`, type `application/vnd.spark.table+json`) under the creator's quota, and its result carries the card line the chat page draws.
- **The table API.** `GET /tables/api/<file id>/page` answers one page (50 rows by default, up to 200) of a stored table, sorted and filtered on the server over every row: text contains, number and date ranges, yes or no, tag includes. Hidden columns never reach the page. `GET /tables/api/<file id>/export?format=csv|xlsx&view=current|all&hidden=0|1` downloads the current view or all rows, named from the title; a CSV text cell starting with `=`, `+`, `-`, `@`, a tab or a carriage return is written after an apostrophe, and Excel cells are written as values, never formulas. Both go through the conversation's access decision (404 for anyone else), a damaged table answers 422, a bad query 400, and each download is audited in server mode.
- **Tables in the conversation and the preview pane.** A `create_table` card is drawn in the message by the new `tables.js`: its title, a toolbar (Open in preview, Download CSV, Download Excel, which rows to download, and Include hidden columns when the table has any), the rows at a fixed height that scrolls, a heading per column that sorts (ascending, descending, then the original order, with `aria-sort`), a filter row with a control per cell type, a pager, and the caption. Open in preview draws the same view full size in the pane (no frame), a full-screen overlay at phone width. Every cell is set as text, tags as chips: markup from a tool result is shown as typed and never becomes an element or a link. Numbers take their decimals and unit, dates the viewer's locale and date and time values the viewer's time zone. The toolbar, headings, filters and pager are reachable by keyboard, and it follows the light and dark themes. The artefacts panel lists tables as Table. Later waves hook onto the drawn rows with `SparkTables.onRows` and `SparkTables.redraw`. See `docs/tables.md`.

## [0.3.0rc89] - 2026-12-01

### Added

- **Buttons in replies.** The assistant can put buttons under its reply with the new `add_buttons` tool. Action buttons run one exact tool call when clicked, with no model step: an **action** (one call; a write acting on several items asks you to confirm the count first), a **toggle** (on, off and a state check, including a list toggle for a write that replaces a whole list such as a document's tags: it reads the list immediately before writing and changes only its one value) and an **open** button (fetches a document link, or waits for a rendition job with progress, and opens it in the preview pane through `show_document`, reusing the kept document while the link is unchanged). **Reply** buttons send the chosen label as your message, with the option id given to the assistant; a set takes one choice (or several, with Send, when marked multi-select) and then locks, for everyone viewing, and older sets lock once the conversation moves on. Spark checks every call when the buttons are made and keeps it on its server: the page holds only button ids, a click sends the id and nothing else (`POST /buttons/api/{id}/click`; any other field is refused), and the saved call runs as the person who clicked, through the tool decision point, with their own roles and MCP servers. A Read-only member can use read buttons and sees write buttons disabled with the reason; a button whose tool someone lacks is disabled for them with the reason; a tool they set to never be allowed stays refused. Hover or focus shows the tool, the items and the change, from the saved call. Toggle states are read for the buttons on screen (`GET /buttons/api/state`) and kept for 15 seconds. Clicks never start a turn: the next turn carries Spark's own record of the clicks since the last reply (at most 2,000 characters). Clicks, refusals, choices and new sets are audited (`spark.buttons.clicked`, `spark.buttons.refused`, `spark.buttons.reply_chosen`, `spark.buttons.added`). New revision `action_buttons` (button sets, buttons, clicks, bulk confirmations and kept documents).
- **Tool classes for buttons.** Every tool is classed read, write or destructive, and a button can run only read and write tools. Spark classes its built-in tools; an MCP tool takes its class from its server's hints (`readOnlyHint`, `destructiveHint`) with the MCP specification's defaults, so a tool without hints is destructive (Spark's MCP connection does not yet pass a server's hints on, so for now an administrator classes the MCP tools buttons should use). An administrator can change a tool's class and switch a tool off for buttons on the new **Button tools** page (Administration in server mode, Settings in personal mode), stored as the instance settings `buttons.tool_classes` and `buttons.disabled_tools` and audited like every setting; a change applies at the next click of every button.

## [0.3.0rc88] - 2026-12-01

### Fixed

- **Every browser test server now has room for Chromium's burst of connections.** The harness servers of the working status, sidecar, charts, background turns, MCP refresh, prompt dialog, project new conversation, preview renderer and preview frontend browser tests, and the shared preview helpers, kept the standard library's listen backlog of 5, so on a loaded machine surplus connections were refused and a page could miss a script or its one-off data. They, the chat page, Markdown sanitiser and shared presence harnesses now all build their server from one class, `tests/browser_server.py` (`BrowserTestServer`, backlog 128). Only how the server is built changed; no test, budget or assertion did.

## [0.3.0rc87] - 2026-12-01

### Added

- **Each turn of a shared conversation is one block.** A member's message and every reply Spark gave to it (a turn that uses tools can answer in several messages) are drawn together, edged in the sender's colour, and only the first reply says "Replying to <name>". It holds for the stored history and for a turn as it streams in, on the sender's page and on every other member's: a member following someone else's turn now sees that person's message appear with the reply as soon as the turn produces anything. Personal mode and unshared conversations look as before.
- **Typing dots in a shared conversation.** While a member who may send types in the composer, everyone else with the conversation open sees animated dots and "<name> is typing" above their composer, gone when that person sends, clears the box or leaves the page, or after seven seconds without a signal. The page sends `POST /stream/typing` at most once every three seconds while its user types, and a stop; the signal carries only the conversation and whether they type, never the text, and reaches every replica as a `typing` event on the conversation's live view (`GET /stream/conversation`). It is refused for a read-only member (403, nothing sent on), answers 404 for a stranger, an unknown conversation and in personal mode, is checked for CSRF like every POST, and is neither stored nor audited. The user's own page never shows their own dots.

### Fixed

- **Shared conversations name each message's sender instead of calling everyone "You".** In a conversation reached through its project (the project's owner, or a project member with access to all its conversations), the chat page learnt only the conversation's own members, which there are just its owner, so it took the conversation for unshared and labelled every message "You" on every page. `GET /chat/{id}/api/info` now also lists `participants`, everyone who can read the conversation including those who reach it through its project (`conversation_members.participants`), and the page names senders, colours them, groups turns and shows typing from it; `members` stays the Share dialog's list.
- **The Markdown sanitiser's browser tests no longer fail on a loaded machine.** Their harness server kept the standard library's listen backlog of 5, so under the wave gate's load Chromium's burst of script requests overflowed it, `main.js` never loaded and every chat surface check failed with "renderMarkdown is not defined". The server now queues up to 128 connections, as the chat page harness does.

## [0.3.0rc86] - 2026-12-01

### Added

- **An administrator caps the size of a chat message.** A new instance setting, `chat.max_message_kb` (Instance settings, Conversation, "Message Size"; default 1024 KB, from 1 to 10240), limits the request body of `POST /stream/chat` and `POST /chat/{id}/api/send`. Until now nothing capped it, so the whole body was held in memory before the model's own context limit refused anything far too large. A body over the limit, judged by `Content-Length` when the client gives one and by counting while reading when it does not, is refused with `413` and `{"error": "The message is too large. The limit is <n> KB."}` before the body is parsed, anything is stored or locked, or a model is called; the error never repeats the message, and the chat page shows it as it shows Spark's other errors. The limit is read on every request, so a change applies to the next send. On a server only an administrator can change it (audited like the other instance settings); in personal mode it is `chat.max_message_kb` in `config.yaml`. Attachments are limited separately by `files.max_upload_mb`.

## [0.3.0rc85] - 2026-12-01

### Changed

- **On a server, only administrators author skills.** Skills are one folder every user shares and are on for everyone by default, so the model's `create_skill` and `update_skill` tools (permission `spark.tools.skill_authoring`) are now held by the administrator role alone. The user and power user roles no longer hold it, so the two tools are neither offered to them (in chat, scheduled actions, debates, panels or sub-agents) nor run for them by name. `use_skill` and `read_skill_resource` stay open to every role, each user still turns skills on or off for themselves, and the skills page's import, delete and reload rules are unchanged. Personal mode is unchanged: the one local user may author skills. Skills already in the folder are untouched; an administrator reviews them on the skills page.

## [0.3.0rc84] - 2026-11-30

### Fixed

- **The chat page browser tests no longer lose the history on a loaded machine.** The test server behind them kept the standard library's listen backlog of 5, so when a loaded machine starved its accept thread, Chromium's burst of connections overflowed it, the page's one history request failed with "Failed to fetch" and was never asked again (the wave 38 gate failure of the type scale mutation check). The server now queues up to 128 connections, and the type scale test reports which requests failed and what the page showed if the history is ever missing.

## [0.3.0rc83] - 2026-11-30

### Fixed

- **A chat message travels in the request body, never in the URL.** The chat page used to open its stream with the whole message in the query string of `GET /stream/chat`. Behind a proxy, load balancer or web application firewall with a URL limit (2 to 8 KB is common, and some managed rule sets refuse a query string over 2 KB), a long pasted prompt was refused before it reached Spark and the page could only say "Connection lost.". Worse, every prompt was written in full to the URL logs of everything in front of Spark, allowed or refused. The page now posts the message as JSON to `POST /stream/chat`, through the same CSRF-wrapped fetch as every other request, and reads the event stream from the response itself; the turn runs exactly the same checks in the same order (access, model refusal, skill trigger, attachments, the one-turn lock, budget, background turns and Stop). A malformed body is a 400 that never repeats the message. When the send is refused before the stream starts, the page now says why: Spark's own error for 400, 403 and 409, "The request was refused before it reached Spark (HTTP <code>)." when something in front of Spark refused it, and "Connection lost." only when a stream that had started breaks. `GET /stream/chat` no longer starts a turn: it never reads its query string, and tells a page left open across the upgrade to reload.

## [0.3.0rc82] - 2026-11-29

### Added

- **SPARK can create a ZIP archive for download (`create_zip`).** The model gives a title and up to 100 entries, each a path inside the archive (folders with `/`) and one source: one of the user's files, a file of the conversation or a project resource, a document link one of the user's MCP servers returned, a public web address, or text it writes; a path ending in `/` is an empty folder. Every path is checked before anything is fetched (relative, no `..`, drive letters, colons, backslashes or control characters, no duplicates and no file and folder of the same name), and a path problem refuses the whole archive. Links are fetched under the document preview's fetch guard, and web addresses under the same guard for their own host, from public addresses only; in server mode a web address also needs the web tools. A source that cannot be read is left out and named with its reason. Each entry and the whole archive are held to the attachment limit, fetches to 30 seconds each and 120 seconds in all, and the archive counts towards the user's quota. It is kept in the user's files as a file of the conversation (kind `archive`), and the chat page shows a card with a download. The tool is in the archives category and is turned on by `embedded_tools.archives.create` (default on), on the Archives card in Settings.

## [0.3.0rc81] - 2026-11-29

### Added

- **A conversation in a project draws on the project's other conversations, with no link needed.** Every turn, retrieval also searches the other active conversations of the whole project tree that everyone who reads the conversation may read, at most 20, the most recently active first, decided afresh each turn (`spark.projects.siblings`). A Project only member's private conversations never reach a conversation someone else reads; a conversation moved out, a member removed or rescoped and a deleted conversation take effect from the next turn, and the turn runs without them when the set cannot be decided. Each passage names its conversation by its cleaned name and arrives as untrusted content. A conversation nobody else reads also sees the local knowledge graphs of the project conversations its user started. The Linked Conversations tab lists the project conversations included (`project` on `GET /chat/{id}/api/links`) and offers and makes links only outside the project. In server mode a context search now finds every passage of the conversations named that the caller may read, whoever wrote it, as personal mode already did.

## [0.3.0rc80] - 2026-11-29

### Fixed

- **New conversation on a project page asks which model to use.** The button used to create the conversation at once on the default model, with no way to choose. It now opens a dialogue with the conversation's name and the same model list the Conversations page offers (grouped by connection, the default model chosen, credits shown on a metered connection), and creating posts the chosen model with the project. Cancel creates nothing. If no model is available, or the list cannot be loaded, the dialogue says so and nothing can be created. A model the person may not use is refused by the endpoint as before. Focus goes to the model when the dialogue opens and back to the button when it closes, and it fits a 390 px screen in light and dark.

## [0.3.0rc79] - 2026-11-29

### Fixed

- **A page coming back to a running turn on a server with several replicas is always given the turn's state.** A page served by a replica that was not yet listening for live updates asked for the turn's working status and reply so far before it could hear the answer, so it showed neither. The page now asks once its replica listens, and asks again whenever the replica's listener reconnects, since anything sent while it was away was missed there (a held prompt among it). The background turn tests now wait a bounded time for each event, so a missing event fails that test instead of stopping the run.

## [0.3.0rc78] - 2026-11-28

### Changed

- **The tool permission dialogue is compact.** It is a small modal with no header bar: one line saying which tool wants to run, a short monospace summary of the call (three lines at most), and one row of four equal buttons, Deny, Once, This chat and Always, in place of the tall dialogue whose long labels wrapped onto two rows. The four choices and the responses they send (denied, once, allowed, allowed_global) are unchanged. Each button keeps its full accessible name (Deny, Approve once, Always allow in this conversation, Always allow in all conversations), a tooltip and a hidden description. The dialogue is announced as an alert, starts with focus on Deny, keeps Tab inside it in the order Deny, Once, This chat, Always, treats Escape as Deny and returns focus to the message box when it closes. It fits a 390 px screen without horizontal scroll or a second row of buttons. Its styles are in `static/css/tool_permission.css`.

## [0.3.0rc77] - 2026-11-28

### Fixed

- **A tool permission or agent model approval dialog always closes once it is answered.** Bootstrap ignores a request to hide a dialog while it is still fading in, so a dialog answered in its first moments, or closed because the prompt was answered on another page, could stay open. Each dialog now keeps one instance and carries out what was last asked of it when its fade ends. A browser test answers and closes each dialog in the same tick it is shown.

## [0.3.0rc76] - 2026-11-28

### Added

- **Moving to another conversation no longer stops or loses a running turn.** A turn, its tool calls and its agents run on when the page that started them goes, and coming back picks the turn up again, in personal mode and on a server: the working status and the reply so far continue, the composer waits (with Stop in place of Send), and the history reloads when the turn ends. A tool permission prompt or agent model approval raised while the page was away is held with the turn and offered on return, to every page of the sender's with the conversation open (and only to the sender), and closes everywhere once answered; it waits 10 minutes while no page is open and 120 seconds once one is. Stop works from any of the sender's pages and stops the turn's agents too. The Conversations page and the projects tree mark a conversation where a turn of yours is running. On a server with several replicas an answer or a stop reaches the replica running the turn. In personal mode a second message in the same conversation while one is still being answered is refused, as on a server. Debate and panel runs are not covered yet.

## [0.3.0rc75] - 2026-11-28

### Added

- **The chat shows that the AI is working.** From the moment a message is sent, "Thinking..." with a gentle animation stands in the reply's place and gives way to the reply when its text starts. Under it, a one-line status follows what the turn is doing: "Searching the web", "Reading report.pdf" (a file's name only, for the tools that read one), "Creating a chart", "Working with an agent", "Compacting the conversation", or "Running a tool: <name>" for an MCP or other tool without a friendly name, with the time spent on a step added after a few seconds. The reasoning box is unchanged and the indicator steps aside while it shows. The line is a polite live region (the clock is hidden from a screen reader), the dots stand still under reduced motion, and it never shows a tool's input or result. It clears when the turn ends, is stopped or fails. Debate and panel show the same line beside their status: who is preparing a turn, and which tool they are using. Friendly names live in one table in `working_status.js`; styles are in `chat_status.css`.

### Fixed

- **A failed or dropped turn leaves nothing stalled in the chat.** A turn that ended in an error, or whose connection dropped, left an empty reply bubble with a moving indicator, and a dropped connection ended the turn without a word. The empty bubble is now removed (text that had arrived is kept), a dropped connection says "Connection lost.", and a native stream error no longer throws on a stream that had already closed.

## [0.3.0rc74] - 2026-11-28

### Changed

- **Conversation text is smaller and in proportion.** Markdown headings in a reply had no size of their own and took the page's largest defaults (a first heading at 2.5rem, a second at 2rem), which made replies read as oversized. Replies, user messages, shared, debate and panel conversations now share one type scale, set by `--chat-*` variables in `spark.css`: body text stays at 0.875rem with a line height of 1.45, headings run 1.375, 1.2, 1.05 and 0.9375rem, table cells are 0.8125rem with tighter padding, and paragraphs sit 0.625rem apart, so more of a reply fits on screen. Every size is in `rem`, so it follows the browser's text size and zoom. A browser test reads the computed sizes in light and dark, on a desktop and a phone, and at doubled text size.

## [0.3.0rc73] - 2026-11-28

### Fixed

- **Auto-approve Tools now does what it says.** The instance setting `tool_permissions.auto_approve` was saved from the Settings page but read by nothing, so every first use of a tool in a conversation still waited for the permission dialogue. When it is on, a tool's first use now runs without the dialogue, for that call only (nothing is stored, so switching it off asks again). A tool the user has denied, for the conversation or globally, stays denied; `run_command` and `send_email` still ask while their `require_approval` is on; and creating or updating a skill always asks. MCP tools take the same check. The setting is read at each check, from `config.yaml` in personal mode and from the administrator's instance setting in server mode, where it applies to every user and only an administrator can change it; a change applies on the next tool call without a restart. The toggle's help text says what it does and what still asks, and `docs/security.md`, `docs/tools.md` and `docs/configuration.md` describe it. Debate, panel and autonomous actions are unchanged: they never show the dialogue. The live suite, which turns the setting on, no longer answers a first prompt it no longer gets.

## [0.3.0rc72] - 2026-11-27

### Fixed

- **The administrator's file limits apply in server mode.** `files.quota_mb` and `files.max_upload_mb` were stored when an administrator changed them on the Settings page but ignored: the file area read the start-up settings and so always used 1024 MB and 50 MB. In server mode it now reads both from the instance settings at each check, so uploads, chat attachments, project resources (charged to the owner), project transfers and bundle imports see a change at once, without a restart. Personal mode still reads `config.yaml`. `docs/configuration.md` says where each limit is set in each mode, and the live transfer-over-quota case is no longer an expected failure.

## [0.3.0rc71] - 2026-11-27

### Changed

- **A Contributor's share picker is limited to the project's people too.** A new read, `GET /projects/api/{id}/people`, lists a top-level project's owner and members (warden user id, display name and initials; no role, scope or email) for anyone who may view the project, in server mode only; a sub-project answers for its top-level project, and anyone without access, or personal mode, gets 404. The share picker for a conversation in a project now filters the people search by that id for the owner and a Contributor alike, so a same-name person outside the project is never offered, and the "Spark tells you if someone does not" note is gone. The owner-only members list is unchanged, and the server's refusal stays as the guard.

## [0.3.0rc70] - 2026-11-27

### Added

- **Refresh one MCP server's tools without a restart.** When an MCP server is upgraded its tools may change, but Spark kept the list it first discovered. A **Refresh tools** button beside each enabled server on the MCP servers page (and `POST /settings/mcp/api/{server_name}/tools/refresh`) lists that server's tools again, reconnecting it first if it has dropped, and shows the tools added, removed and changed by name. Only that server's entries are replaced, so the model sees the new tools on its next turn and other servers are untouched. A server that fails or times out keeps its old list and the error is shown. The route has the same guard as the other MCP settings routes (`spark.settings.instance` on a server) and is audited in server mode as `spark.mcp.tools.refreshed`, with the server and counts only. Stored tool permissions for a removed tool are kept. Spark does not yet act on a server's `tools/list_changed` notification, as conduit does not deliver it.

## [0.3.0rc69] - 2026-11-27

### Changed

- **Images in replies are shown differently.** A picture in a reply is shown inline only when it comes from SPARK itself or is a PNG, JPEG, GIF or WebP data URL. Any other image is shown as its alt text and the host it names. For an https image that text is a button (reachable by keyboard, in light and dark) which loads that one image when the reader clicks it or presses Enter or Space; nothing is fetched before then. Images over http or a protocol-relative address cannot be loaded. The same rule applies on every page that shows Markdown, including a reply still streaming in. Audio, video, picture and track elements, and poster and background images, are no longer shown in replies. New browser tests in `tests/test_markdown_sanitise.py` cover each case.

## [0.3.0rc68] - 2026-11-27

### Changed

- **The live suite opens the chat page as it is served.** The stand-in for `configureMarked` that the live browser cases installed (`CHAT_PAGE_SHIM`) and the strict expected failure for the chat page are gone now that the page starts up; the served-chat-page case runs as an ordinary test, and the coverage registry and `docs/live-integration-coverage.md` no longer say it waits on a fix.

## [0.3.0rc67] - 2026-11-27

### Fixed

- **The chat page starts up again.** The served chat page threw `ReferenceError: configureMarked is not defined` on load, because `configureMarked()` was removed from `main.js` (the markdown module configures `marked` itself) but its call stayed in `chat.html`; nothing after that line of the start-up ran, so no history, chart card or panel was drawn. The stale call is gone, and a new browser test (`tests/test_chat_page_browser.py`) opens the real served page for a conversation with a reply and a chart and fails on any page error.
- **The right-hand panel fits a phone screen.** The chat header's buttons no longer run past the edge of a 390 pixel screen, which had made the page wider than the screen and so the full-screen panel overlay too; the header and its button row now wrap. A browser test checks that nothing in the overlay scrolls sideways and that the close button lies inside the window and takes the keyboard.
- **A chart's file line no longer sits under its toolbar.** In the preview pane, the line giving a chart's type and size was squeezed to nothing and drawn over Save as PNG, Save as SVG and Match theme. The pane's header now wraps, the file line keeps a readable width and is trimmed with an ellipsis, and the toolbar wraps beneath it. A browser test checks the boxes do not overlap, in light and dark and at the narrowest pane width.

## [0.3.0rc66] - 2026-11-27

### Added

- **Live checks of projects, charts, the panel and the built-in skills.** The live suite (`tests/live`, run against the stack in `deploy/live`) gains cases for every part of PC1 to PC23: a three-level project shared with a Contributor, a Read-only member and a non-member (instructions top level first with the nearest level winning, resources charged to the owner, each sharing scope, a scope change that keeps an individual share, the share limit, moves with their warnings, both deletion choices with notices and mail, transfer, the panel's three groups and renames by role, and the project tools' direct creation, suggestion, Dismiss and update cards); every chart type, a chart from a CSV file and one from an Excel sheet, a diagram, a member of a shared conversation opening them and a refused definition explained to the model; personal mode's projects, charts, panel and skills, and its version 2 bundle imported into a server account; the administrator's switch for a built-in skill; and the screens in a headless Chromium in both themes at desktop and phone width, with PNG, SVG and CSV saves checked as files.
- **A coverage registry for the live suite.** `tests/live/coverage.py` lists every live case with the plan and rulings it proves, `docs/live-integration-coverage.md` is generated from it, and a check in the default suite fails when a live test is not registered or the page is out of date.
- **A `call64` directive for the live model stub.** `[[call64 NAME base64]]` calls a tool with base64-encoded JSON arguments, for arguments holding lists, which `[[call NAME {json}]]` cannot carry.

## [0.3.0rc65] - 2026-11-27

### Added

- **Built-in skills for charts, diagrams and projects (PC21, PC5).** Spark now carries three skills of its own, bundled read-only in `src/spark/resources/skills/` and available in both modes to every user: `charts` (when a chart helps, choosing among the twelve types, the whole definition with a worked example for each type as its own reference file, reading data from conversation files, limits, titles and captions, and the title guidance for `create_word`, `create_excel`, `create_powerpoint` and `create_pdf`), `mermaid-diagrams` (the diagram types, common syntax mistakes, when to draw a diagram rather than a chart, `create_diagram`) and `projects` (when to suggest a project, drafting its name, description and instructions, when to create directly and when to suggest, how update and move cards work, and never pressing a suggestion after Dismiss). Titles are taught as short and specific, with no file extension and never "Untitled". A built-in skill cannot be edited or deleted and always wins its name.
- **An administrator switch for each built-in skill.** The instance setting `skills.disabled_builtin` (a list of names, empty by default) switches built-in skills off for every user: a switched-off skill is not offered to the model, whatever a user chose. Administrators set it with the Instance switch on the skills page (server mode: administrators only, stored in the database and audited; personal mode: `config.yaml`). `GET /skills/api/list` now also answers `instance_enabled` for each skill, `can_switch_builtin`, `server`, `setting` and `switched_off`.
- **A coverage test for the skills.** It reads the chart schema and the parameters of `create_chart`, `create_diagram`, the four document tools and the four project tools, and fails when a chart type, definition field, encoding, option, limit or tool parameter is not named in the matching skill; every JSON example in the chart skill must also be accepted by the chart definition's own checks.

## [0.3.0rc64] - 2026-11-27

### Added

- **Projects in the interface.** The Conversations page has a Projects tree above the list: a collapsible tree up to five levels, projects shared with you under "Shared with me" with the sharing icon, conversations listed under their project (and no longer in the main list), expansion remembered in the browser, keyboard navigation and a New project dialog. Each project has a page (`/projects/<id>`) with its description, instructions (an editor with a live, sanitised Markdown preview and a save that shows the API's refusal), resources (upload with the upload limit and the owner's quota messages, download, removal by role), sub-projects, conversations with New conversation at any level, and, for the owner of a top-level project in server mode, Members (add by name or email, role and scope for each person, change, remove) and Transfer. Moving a conversation (from the chat header) shows the API's widen or narrow report as a warning before it is confirmed; deleting a project offers keep or delete everything with the counts from the delete preview. The chat header shows the project path as breadcrumbs, each level a link, and the conversation share dialog offers only the project's people for a conversation in a project. User guide pages for projects are added to Help and `docs/projects.md`.

## [0.3.0rc63] - 2026-11-26

### Fixed

- **User bundles keep each file's title and kind.** A bundle (format version 2) now carries `title` and `kind` on every `user_files` row and an import restores them, so a chart, a diagram or a renamed document comes back as itself instead of an attachment named by its file name. The kind is checked against the allowed kinds and the title is neutralised as elsewhere; a missing or unrecognised value, and every bundle written before this change (version 1 or an earlier version 2), import with the defaults (the file name, and the kind from the file's source).

## [0.3.0rc62] - 2026-11-26

### Fixed

- **Closing a standalone database is bounded and says what it waited on.** The database the tray daemon and the scheduler open on their own loop thread now gives up closing after 15 seconds (was 30), logging the loop thread's stack and the work still pending on it. Stopping a loop thread cancels the tasks still pending on it, lets them finish within two seconds, tells anything waiting on them that they were cancelled, and logs what it cancelled; a loop thread that does not stop in time is logged with the stack that holds it.

## [0.3.0rc61] - 2026-11-26

### Added

- **One panel for artefacts, tools and agents (PC2 to PC5).** The chat page's Tool Activity panel is now the conversation panel: Artefacts, Tools and Agents as three collapsible sections with counts, in their own template, script and style (`_sidecar.html`, `sidecar.js`, `sidecar.css`). Artefacts is open and Tools and Agents are closed when a conversation opens; a section opens while something runs in it and then stays as the user leaves it; each choice is remembered in the browser (guarded, so it works when storage throws); the panel opens by itself the first time an artefact appears in a conversation; its button shows a dot for new items; at phone width it is a full-screen overlay. Section headers are buttons inside headings with `aria-expanded`, and toggling keeps the focus. The tool and agent rendering, events and resize are unchanged (the panel no longer opens itself when a tool starts; the button's dot says so).
- **The artefacts list.** `GET /artefacts/api/<conversation>` answers the panel's three groups: generated or retrieved (documents SPARK created, documents fetched for preview, charts and diagrams), provided (files attached in the conversation, each labelled with who attached it in a shared conversation) and project resources by level, each with its title, file name, type, size, time and the message that produced it, through the conversation's access decision: every member sees the same list, a removed member is refused at once. An item opens in the preview pane, a project resource included (`/preview/api` opens the resources a conversation inherits), and the conversation scrolls to and marks its message. New artefacts and renames reach every viewer through the live updates (`artefacts_changed`).
- **Renaming an artefact.** `PATCH /artefacts/api/<file>` renames a file of a conversation for its owner or a Contributor (Read-only is refused, a stranger gets 404); the title is checked and neutralised, the change is audited (`spark.artefact.renamed`) and the new title shows for everyone viewing the conversation.

## [0.3.0rc60] - 2026-11-26

### Added

- **Project cards are kept on the server (PC17, PC18).** A new revision (`project_cards`) adds the table that holds the project tools' pending actions: a suggested project, a change to a project or a move of a conversation, each bound to the person whose turn showed it and to its conversation, under an unguessable id, until it is accepted, turned down or expires (24 hours). A conversation holds at most one suggestion, enforced by the database. The downgrade drops the table.

- **Project tools (PC17, PC18).** Four built-in tools in a new projects category (`spark.tools.projects`, held by the user and power_user roles): `create_project` creates a project, or a sub-project within the five levels, with its name, description and instructions, but only when the user's own message in the turn asks for a project; a request that appears only in a tool result, a document or the model's own text creates nothing. `suggest_project` shows a card (Create, Edit, Dismiss) and creates nothing until the user accepts; SPARK suggests once per conversation and never again after Dismiss. `update_project` shows a before-and-after card for a project the user owns (name, description, instructions, the user's files in this conversation as resources) and changes nothing until they confirm. `move_conversation_to_project` shows who would gain or lose sight of the conversation and moves it only when they confirm. The tools never delete, share or change members. Each card shown, accepted or turned down, and each project created or changed by the tools, is audited in server mode.

- **Project cards in the conversation.** The project tools' cards are drawn in the message from the server's copy (`/project-cards/api`), never from the model's text. Only the person whose turn showed a card sees what it proposes and acts on it; other members of a shared conversation see what kind of card it is and what became of it. Confirming runs with the person's rights at that moment; a card is used once; a move whose warning changed since it was shown is shown again.

## [0.3.0rc59] - 2026-11-26

### Added

- **Projects (rulings PC6 to PC15).** A project has a name, a description, instructions and resources, and holds conversations and sub-projects up to five levels deep (deeper is refused with a message). A conversation in a project receives, in its system prompt after the global instructions and before its own, the instructions of every level from the top-level project down, each labelled with its level and project name, with the rule that a deeper level refines or overrides a higher one; its inherited resources are listed by name, id, type and size, and `read_my_file` and `list_my_files` read and list them by level (another project's resource is not found). Resources live in the project owner's file area and count against the owner's quota whoever uploads them. Moves need ownership of the conversation and the destination, go between projects only through no project, and report who would gain or lose sight of the conversation before they are confirmed. Deleting keeps the conversations (moved up, or out to no project) or deletes everything, with a preview of what is affected; starters whose conversations are deleted are told in Spark and by email. Personal mode has all of this except sharing. The JSON API is under `/projects/api`; `POST /conversations/api/create` takes `project_id`. See `docs/projects.md`.
- **Project sharing (server mode).** Only top-level projects are shared, per person, as Contributor or Read-only, with the scope "project only" or "project and all conversations"; the latter shows every conversation in the project, now and later, at the person's role, and narrowing it returns conversations to private at once (individual shares stay). The project's owner sees every conversation in the project as a Contributor. A conversation in a project can be shared or transferred only to people with access to the project. Transfer gives a member the project, its resources and their storage usage (refused over the new owner's quota); the old owner stays a Contributor. Every change is audited (`spark.project.*`).
- **User bundle format version 2.** Bundles carry projects: the tree, descriptions, instructions, resources and where each conversation sits. A personal export imports into a server account owned by the target user and shared with nobody, and the import report lists the projects. Version 1 bundles still import.

## [0.3.0rc58] - 2026-11-26

### Changed

- **Every create tool takes a title and returns the new file's id (PC5).** `create_word`, `create_excel`, `create_powerpoint` and `create_pdf` now require a short title, store it with the file (kind `document`) and set it as the document's title metadata, and answer with the title and the file id. In personal mode the document is still written to the allowed folder, and a copy is kept in the personal file area so it has an id. A document shown with `show_document` keeps its title on the stored file.

### Added

- **Artefact titles and kinds (PC5).** Every file in a user's area now has a title, the name the conversation shows for it, and a kind: `document` (made by a create tool), `chart`, `diagram`, `preview` (fetched for the document preview) or `attachment` (provided by a person). A new revision (`artefact_titles`) adds both to existing files: the title is the file name, and the kind follows how the file arrived. Titles are always one line of plain text, at most 120 characters, with no markup characters. The repository can rename a person's own file, and in a conversation its owner or a contributor can rename any of its files (a viewer cannot); it can also list a conversation's files with their titles and kinds for anyone who may read it.
- **Charts (PC19).** A new built-in tool, `create_chart` (documents category), draws a chart from a SPARK chart definition: a type (bar, line, area, scatter, pie or donut, heatmap, treemap, Sankey, network graph, radar, funnel, box plot), data inline as columns and rows or from a CSV or Excel file of the conversation (by file id, with sheet and columns), the columns that play each part (x, y, series, size, colour), axis titles and the options a type takes. SPARK checks the definition against a closed vocabulary and its limits and refuses anything else with a message saying what to change; it builds the ECharts option itself, data only (no function, formatter, markup, picture or link from the model), in SPARK's light and dark themes with a colour-blind-safe palette. The chart is kept as a file of the conversation in the sender's area (its definition and a snapshot of the columns it uses), under the quota. A file another user keeps elsewhere answers as not found.
- **Diagrams as artefacts (PC20).** A new built-in tool, `create_diagram`, keeps a Mermaid diagram with a title and caption as a file of the conversation. Its source may not carry Mermaid directives or a configuration block.
- **Charts and diagrams in the conversation (PC20).** A chart or diagram is drawn in the message at a fixed height, with tooltips and legend toggles, its title and caption, and a toolbar: Open in preview (full size in the preview pane's sandboxed frame), Save as PNG (twice the resolution), Save as SVG (ECharts' SVG renderer; Mermaid's own SVG) and, for a chart, Download data (the snapshot as CSV, with no cell a spreadsheet would run as a formula). Saved images carry the title on white, or in the current theme with Match theme; file names come from the title. The toolbar is keyboard accessible, charts follow the light and dark themes, and at phone width a chart fits the screen and the pane is the full-screen overlay. The page draws only what `GET /charts/api/<file id>` answers (the option SPARK built, or the diagram's source), through the conversation's access decision; `GET /charts/api/<file id>/data.csv` is audited as `spark.file.downloaded`.
- **ECharts 6.1.0 and Mermaid 11.17.2 are served from SPARK.** Both are vendored under `static/vendor`, pinned by version and SHA-256 in the licence audit and listed in `THIRD-PARTY-NOTICES.md`. The chat page no longer loads Mermaid from a CDN. Every Mermaid diagram, stored or written in an ordinary reply, is drawn with one configuration: the strict security level, HTML labels off, and the settings a diagram's directives may not change.
- **Charts and Diagrams guide.** `docs/charts.md` describes what the assistant can draw, the limits, the toolbar and saving images.

## [0.3.0rc57] - 2026-11-26

### Changed

- **Markdown is rendered through the sanitiser everywhere.** SPARK's pages render Markdown through one renderer, `static/js/markdown.js` (`SparkMarkdown`, loaded by base.html), which passes marked's output through the self-hosted DOMPurify with one configuration: chat replies and their stream, a shared conversation's live view, debates, panels, action results and the actions assistant, help and the release notes. Rendered Markdown keeps HTML elements only (no SVG, MathML, styles, frames, objects or forms), drops style, id and name attributes and any class SPARK's renderer does not write, and opens links to other pages in a new tab without an opener or referrer. The code block's copy button no longer uses an inline handler; one delegated listener answers it. Mermaid runs at its strict security level. A streaming reply is drawn block by block, so only the blocks that change are parsed and sanitised again, which keeps long replies smooth.

## [0.3.0rc55] - 2026-11-25

### Added

- **Password policies and watch lists (server mode).** Administration, Users and access, Password policies lists the policies by priority with the roles each covers and how many people it applies to, creates and edits a policy with every rule warden supports (lengths, character kinds, repeats, the person's own details, a passphrase rule, tiers with change periods, history, minimum age, the watch lists and breach range service it checks, and the re-check switches), moves a policy up or down, maps roles to policies, and shows warden's reason when it refuses one. Watch lists, beside it, creates lists of passwords to refuse, adds and removes passwords (hashed at once, never shown again) and terms, imports a file of hashes in the Have I Been Pwned downloader format with an optional threshold, and shows when each was last imported and which policies check it. A user's page shows the policy that applies and why, with Pin and Unpin. All of it is behind `spark.users.admin`.
- **Live password feedback.** Under the new-password field of an invitation, a reset or set-up link, the forced change at sign-in and the account page, a checklist ticks as the person types, from the policy warden describes for that place and warden's own `passwordrules.js`, which Spark serves from the installed package and keeps no copy of. The server checks the candidate too (the person's own details, watch lists with their reason, the breach range service) and stays the authority when the form is saved. The administrator's Create a user form has a checklist too, drawn from the policy the ticked roles would get (ticked in the browser only; warden checks the rest on save).

## [0.3.0rc54] - 2026-11-25

### Added

- **Document preview (rulings CS37 to CS39).** A new built-in tool, `show_document` (documents category), shows a document in a pane on the right of the conversation: a link returned by one of the sender's MCP servers (such as a KVASIR document link), or a file in the conversation (one of the sender's own files from elsewhere is copied in). The document is kept as a file of the conversation in the sender's file area (`source` `preview`), under the attachment limit and their quota, and the message carries a card with its name, type and size that reopens it. Every member of a shared conversation can open it through the conversation's access decision (`GET /preview/api/<conversation>/files/<file>`, audited as `spark.file.downloaded`); a removed member and anyone else get 404. When the assistant shows a document in someone's turn it opens in every viewer's pane.
- **The fetch guard.** SPARK's server fetches a link only from the exact host (and port) of an MCP server the sender is connected to over HTTP and their roles grant, over `https` or that server's own scheme; it resolves the host once and pins the connection to that address, refuses a private, loopback or link-local address the MCP server is not at, never follows a redirect to another host, stops at the attachment limit and after 30 seconds, checks the declared type against the content's first bytes, and sends no cookie, credential, proxy or netrc setting beyond what the URL carries. Each refusal is a plain reason the model is told. The rules are in the deployment guide.
- **The preview pane and its renderers.** The pane is resizable (pointer or keyboard), closable, tabbed with Download and Close per document, keyboard accessible, and a full-screen overlay at phone width. Each document renders in its own `<iframe sandbox="allow-scripts">` (`/preview/frame`) under a Content Security Policy that allows SPARK's own scripts and no network access: PDF with PDF.js 4.10.38, Word with docx-preview 0.4.1 (and JSZip 3.10.2), Excel, legacy Excel and CSV with SheetJS Community Edition 0.20.3 as read-only tables with sheet tabs and a 1,000-row cap, images natively (SVG only as an image), Markdown with marked 18.3.0 and DOMPurify 3.5.0, text and code with line numbers (HTML as text), and anything else as its details with Download. Every library is served from `static/vendor`, pinned by version and SHA-256 in the licence audit and listed in `THIRD-PARTY-NOTICES.md`.

### Changed

- **Markdown is self-hosted.** base.html loads marked and DOMPurify from `static/vendor` instead of cdn.jsdelivr.net, and the update notice's release notes are rendered through a sanitised renderer (`SparkMarkdown.safe`). The chat, actions and help pages no longer load marked from the CDN.

## [0.3.0rc53] - 2026-11-25

### Added

- **Sign-in settings (server mode).** Administration, Users and access, Sign-in sets the default sign-in method for everyone (Password + MFA, Passkey, SSO, or Password + MFA or SSO, each with a plain description; SSO selectable only once single sign-on is set up, Passkey only where passkeys work) and the second factors the instance allows (an authenticator app and a passkey or security key, at least one). Saving a new default says how many people moved at once and how many wait for their credential, names anyone whose set-up link was not delivered, lists the people who depend on single sign-on, and, without a mail service, shows each link once.
- **A user's own sign-in method.** A user's page chooses between Use the instance default (first, showing what it is) and the methods that can be chosen, shows a change that waits for the user with Resend the link and Cancel the change, and refuses in plain words (single sign-on not set up, no mail server, the user holding passkeys). The Users page shows the method in force and any change waiting, and Invitations offer the same choices.
- **Setup steps for single sign-on.** The Single sign-on page shows warden's numbered steps for Microsoft Entra ID, Google, Okta or another OpenID Connect provider, with this instance's redirect URI filled in, Copy buttons, and each value to copy back linked to the field it fills. The chosen provider is saved with the settings.
- **Account security shows how you sign in, and replaces recovery codes.** The user sees their own sign-in method, whether an administrator set it, and any change waiting for them. Replace recovery codes shows the new codes once, with Copy and Download, and asks for a second factor proved just now (sign out and in again) when warden refuses.

## [0.3.0rc52] - 2026-11-25

### Fixed

- **The container image builds again.** The licence audit in the Dockerfile checks the bundled Inter font against `THIRD-PARTY-NOTICES.md`, but the build context did not hold that file, so the image build failed. The build context now allows it and the builder stage copies it beside `scripts/`, so the audit runs in the image exactly as on the host, with no check skipped. The runtime image also carries it at `/usr/share/doc/spark/THIRD-PARTY-NOTICES.md`, and the font's licence text already ships beside the fonts in the package. A test fails if a file the Dockerfile copies, or the notices file the audit reads, is not allowed by `.dockerignore`.

## [0.3.0rc51] - 2026-11-25

### Added

- **Conversation membership and one access decision (server mode).** A new revision, `conversation_sharing` (after `message_reasoning`), adds `conversation_members` (owner, contributor or viewer, who added them, when, when they last opened it, and their own star), with every existing conversation's owner back-filled, and `conversation_turns`, the turn lock. `spark.database.scope` now decides what a person may do in a conversation from one role table: read (any member), contribute (owner and contributors) or manage (the owner). Every repository that reaches a conversation's rows uses it: a viewer reads the history, attachments, tool activity and reasoning; a contributor's messages, tool calls, agent runs and compaction are recorded as theirs; only the owner renames, deletes, changes settings or tools, and shares. Debates, panels, linked conversations and knowledge graph builds stay with the owner. A per-conversation tool permission now belongs to the participant who gave it, so one person's "allow in this conversation" never answers for another's turn; the downgrade refuses while two participants hold one for the same tool.
- **Sharing a conversation (server mode).** The owner shares a conversation with any active user of the instance, picked by name or email, as Read-only or Contributor, from the Share dialog, which warns that everything already in the conversation becomes visible. The owner changes roles, removes people (at once: their open views close and a turn of theirs is cancelled) and transfers ownership to a member or someone added in the transfer; the old owner becomes a contributor and the new owner is told. Anyone else may leave. Each share, role change, removal, transfer and refused send is audited (`spark.conversation.shared`, `.role_changed`, `.member_removed`, `.transferred`, `.send_refused`) with the client address, and a share or transfer is mailed when a mail sender is configured (the notice names the person, the conversation and its link, never its content). Debates and panels are not shared; personal mode is unchanged, with sharing hidden.
- **Every conversation route asks one access decision.** `spark.web.scope.conversation_access` answers 404 to someone who is not a member and 403 to a member whose role does not allow the request; reading (history, tool activity, agents, info, export) is every member's, sending the owner's and contributors', and settings, tools, links, rename, model and deletion the owner's. A tripwire test fails when a route or query checks conversation ownership any other way.
- **A turn is its sender's, one at a time.** In a shared conversation each turn runs as the person who sent it: their credits and allowance, their tools and tool prompts, their usage records, and a model they may not use is refused before anything is stored (the composer says so). A turn holds the conversation's turn lock (`conversation_turns`, a lease refreshed every 15 seconds and taken over after 45) on every web replica, given back however the turn ends; a second sender is answered 409 with "Waiting for <name>'s turn to finish". While a conversation is shared, every turn (the owner's too) runs without memory or knowledge graph tools, without retrieval from linked conversations and without knowledge graph context.
- **Live views across replicas.** Everyone viewing a shared conversation follows another participant's turn as it streams (`GET /stream/conversation`), carried between web replicas by PostgreSQL LISTEN and NOTIFY on `spark_conversation` (one listening connection per replica while anyone watches), and the history reloads when the turn ends.
- **People in a shared conversation.** Each participant's messages carry their name, initials and one of six colours (Okabe and Ito, 4.5:1 or better in both themes, never the only cue); the assistant's replies say whose turn they answered. The conversation header shows a sharing icon with the people in it, and the list has a Shared with me section with its count, New markers and each member's own star. Attachments in a shared conversation, and its export, are every member's; the owner's other files, linked conversations, actions and knowledge graph builds stay private to the owner.

## [0.3.0rc50] - 2026-11-24

### Added

- **The Cognisn sign-in standard (rulings CS1 to CS11, CS19 and CS20).** Every page before sign-in (sign-in, second factor, forgotten password, reset, invitation, forced password change, passkey registration link, MCP sign-in and the personal-mode code page) shares one frame in `auth_layout.html`: the bolt in a 72 px slot, SPARK, the descriptor SECURE PERSONAL AI RESEARCH KIT, one h1, labelled 44 px fields with a Show toggle on passwords, a full-width primary action, the passkey and single sign-on buttons only when warden offers them under one "or" divider, Forgotten your password? last, and "A product of" the Cognisn logo with the copyright line below the card. The loading splash takes the same mark, name, descriptor and footer and keeps its pulse and progress bar (both stop under reduced motion).
- **`static/img/spark-bolt.svg`**, the bolt alone, taken unchanged from the polygon in the loading page and cropped to it. The tile stays the favicon and app icon.
- **Inter, self-hosted.** Four weights (400 to 700) of the Latin subset under `static/fonts/`, used only on the pages before sign-in, the splash, the header and the footer; no page asks a third party for a font. The SIL Open Font Licence text ships beside it, `THIRD-PARTY-NOTICES.md` names it, and `scripts/licence_audit.py` now checks bundled assets as well as dependencies.
- **Light and dark follow the device before sign-in.** The theme is set before the stylesheets paint, from the saved browser choice or else `prefers-color-scheme`; the pages used to fall back to dark.

### Changed

- **The header is the bolt and SPARK** (Inter Bold, capitals), linking home: no Cognisn logo and no version. **The footer** on every signed-in page reads SPARK v<version>, A product of the Cognisn logo, and the copyright line with the current year. The version stays in Help.
- **The theme control is a Theme row in the Account menu** (Device, Light, Dark, a radio group with arrow keys) in place of the header toggle. `interface.theme` now accepts `device`, the new default, which follows the device's colour scheme live; the choice is mirrored to the browser's `app-theme`. Personal mode has the Account menu too, holding the Theme row.
- **Quit, Open Log Folder and Open Data Folder are hidden in server mode** and kept in personal mode; `/api/quit` and `/api/open-folder` still refuse on a server.
- **A failed sign-in says "The email address or password is incorrect."**

## [0.3.0rc49] - 2026-11-24

### Added

- **Passkeys and security keys (rulings CS13 and CS14).** My account has a security page (`/account/mfa`) where a user registers a passkey or security key with a name, and renames or removes it; warden refuses removing the last second factor. A password sign-in offers the key beside the authenticator app wherever warden names it, and a user with no second factor yet may register one there instead of an app. The ceremonies are in `static/js/webauthn.js` (base64url, plain-word errors, nothing logged); the browser's answer is posted with the page's own form, so every outcome is an ordinary page.
- **Sign in with a passkey.** The sign-in page offers a passkey, and the browser's autofill on the email field (conditional mediation) where the browser has it, while warden can use passkeys. warden decides who may: passkey-only users always, others while passkeys are an allowed second factor. Every refusal is one message.
- **Passkey-only users.** Administrators can invite a user who signs in with a passkey only; the invitation link opens a page that registers the passkey and shows the recovery codes once. A user's page lists their passkeys and security keys, sends a passkey registration link (`/auth/passkey-registration`, which registers a passkey without signing in) and resets every second factor.

### Changed

- **The relying party follows `server.public_base_url`.** warden's relying party id is that address's host and its origin the only one allowed, unless `warden.webauthn` says otherwise; `warden.webauthn.allowed_origins` must then include the address, and a mismatch stops Spark at start-up naming the settings. warden's mailed passkey registration links point at Spark's own page. Documented in the identity deployment guide.

## [0.3.0rc48] - 2026-11-24

### Fixed

- **Wide tables stay inside their card.** One shared rule in `base.css` makes every `app-table-responsive` wrapper scroll sideways inside its card (the connections page used to be the only one that did), so the Total tokens and Credits columns on Usage and credits no longer spill out of the card.
- **The audit trail keeps each event on one line.** The Details column shows a View button that opens the event's details under its row as indented JSON, with a Copy button that announces its result to screen readers; the details are no longer broken after every character. Export CSV and NDJSON are unchanged.
- **Every other table now has the wrapper too.** The role table on a user's page and the single sign-on checks table sat outside it and pushed the page wider than a phone; the two tables the connections page builds in script do the same. An open audit details box is now as wide as the card and scrolls its JSON inside itself, rather than stretching the table.

## [0.3.0rc47] - 2026-11-24

### Changed

- **Spark runs on warden 0.2.0 (`cognisn-warden>=0.2.0,<0.3`).** Every password sign-in now asks for a second factor, whatever the user's sign-in method: a right password always goes to the challenge screen, and no session cookie is set until the second factor is answered. A user with no authenticator app yet (someone who signed in with a password alone before) is asked to set one up straight after their password, and is shown the recovery codes warden returns, once. The screen offers only the kinds warden names that it can set up (an authenticator app); a re-enrolment for which warden returns no new codes signs in without the codes page. Single sign-on and personal mode are unchanged.
- **Upgrading runs warden's migration `f1c7d24e8b93` through `spark migrate`.** Nobody's sign-in method changes: password users follow the instance default, which starts as password or single sign-on, and single sign-on only users keep it as their own setting. A database left at warden 0.1.x's head is refused until `spark migrate` has run.
- **`warden.identity.require_mfa: false` stops Spark at start-up** with warden's message naming the setting; `true` is accepted and does nothing. The configuration template and the container and deployment guides no longer show it, and the identity guide has an upgrade note (users without a second factor enrol at their next sign-in, the setting, and single sign-on), citing chapter 20 of warden's client guide.
- **Single sign-on cannot be switched off while an active user signs in only through it.** warden refuses (409); the Single sign-on page says single sign-on is still on, lists those users with a link to each one's page to change their method first, and says so when the default sign-in method is single sign-on only. The confirmation with "Switch single sign-on off anyway" is kept for suspended and invited users only, whom warden lets through.
- **`jmespath` is declared in the `dev` extra** (`jmespath>=1.1.0`, the version boto3 and botocore install), since the AWS stub in `tests/scripts` imports it. It is a development dependency only and the licence audit is unchanged.

## [0.3.0rc46] - 2026-11-24

### Removed

- **The `conversation.max_tool_selections` setting and the unused `ToolSelector`.** The setting (default 30) was stored but never applied, and `ToolSelector` was reached only from its own tests, with keyword patterns that no longer match the tool names. Both are removed, with the setting's entry in the settings page, API and `config.yaml` template. Tool volume stays governed by the per-server MCP permissions (`spark.mcp.<server>`); no tool is added, removed or reordered. A stored `conversation.max_tool_selections` value is ignored.

## [0.3.0rc45] - 2026-11-24

### Changed

- **The test deploy enforces the hardening check by default.** `scripts/deploy-test.sh` now sets `HARDENING_CHECK_DEFAULT` to `enforce`, since the first test deploy whose job summary showed the check passed (v0.3.0rc44). A missing control fails the job before any change set is created. `HARDENING_CHECK=warn` remains the override for a one-off deploy. The test that pins the default now asserts `enforce` and exercises the refusal, so a change back to `warn` fails the suite. `docs/deployment/aws.md` states the new default.

## [0.3.0rc44] - 2026-11-23

### Fixed

- **A file attached in chat is read even when the model names it instead of using its id.** In server mode a chat upload is stored under `uploads/<id>/<name>` in the user's area, so a model that called `read_pdf` with the attachment's bare name got "File not found" and never saw the file. `read_pdf`, `read_word`, `read_excel`, `read_powerpoint`, `list_archive` and `extract_archive` now look a bare file name that does not resolve up among the signed-in user's own recorded files (exact names first, then case-insensitive, files of the current conversation first). One match is read, and the result starts with `Read file <id>: <name> (<key>)`; several matches are listed by file id, name, size and upload time and none is read; no match lists up to five of the user's most recent files and points to `read_my_file` and `list_my_files`. The lookup is for the turn's user only, through the database, never across areas. A path with a folder part is never looked up, containment still applies first, keys that resolve read exactly as before, and personal mode is unchanged.
- **A turn that carries attachments offers the file tools first.** When the message names attached files, or the conversation has uploads, `read_my_file` and `list_my_files` come first in the tools the model receives (no tool is added or removed), and the system prompt gains one line naming the files by id with the `read_my_file` call, never their content.

### Changed

- **The attachment note names the call to make.** A message's note now opens with `[Attached files: call read_my_file with the file id to read each one]`. Messages saved under the earlier marker (`[Attached files: read them with the read_my_file tool]`) still show their files as chips, and the server reads both.
- The four document tools and the two archive tools say that a server-mode path is a key in the user's own file area, as `list_my_files` shows it, and that files attached in chat are read with `read_my_file` by file id; `list_my_files` now shows each file's key. The matching tool documents and the tool index say the same.

## [0.3.0rc43] - 2026-11-22

### Fixed

- **The test deploy's migrate step starts the task with a valid option.** `scripts/deploy-test.sh` passed `--no-enable-execute-command` to `aws ecs run-task`, which the AWS CLI renames to `--disable-execute-command` for every `ecs` command and so rejects; the v0.3.0rc42 deploy stopped there. It now passes `--disable-execute-command`, and the AWS and container hardening guides show the same option. The AWS stub in `tests/scripts` now refuses the options the CLI renames, so a test fails if the old spelling returns.
- **A refused AWS call inside a command substitution is no longer silent.** `aws_text` and `fail` in `scripts/deploy-test.sh` write their messages (scrubbed as before) to standard error, so the AWS message and the `::error::` line show in the log when the call runs inside `$( )`. Previously they were captured into the variable and the job ended with no explanation. New tests cover a refused `RunTask`.

### Documentation

- The AWS guide gives the statement the test deploy role needs for the hardening check (`ecs:DescribeTaskDefinition` on `*`, the only resource it supports).

## [0.3.0rc42] - 2026-11-22

### Security

- **Container hardening on ECS on Fargate.** The AWS guide's web, worker and migrate task definitions now carry the container hardening controls (user `10001:10001`, a read-only root filesystem, no privilege, every capability dropped, an init process, and `/tmp` on a `spark-tmp` task volume), the services and the migrate `run-task` have ECS Exec off, and no task role grants `ssmmessages`. `docs/deployment/container-hardening.md` is the reference for the settings, as fragments to add to each container definition, task definition and service; `docs/deployment/aws.md` shows them in place and links to it.
- **The test deploy checks the hardening before it changes anything.** `scripts/deploy-test.sh` reads the test stack's migrate, web and worker task definitions and both services (read only) after verifying the image and before any change set, on every path. Every Spark container must have each control, and neither service may have ECS Exec on; the migrate task is started with `--no-enable-execute-command`. Each missing control is listed in the log and the job summary under "Hardening check", with no AWS identifier. `HARDENING_CHECK` (`enforce`, `warn`, or `enforce-from:YYYY-MM-DD`; default in the script) decides whether a missing control fails the deploy or is a warning. The deploy role needs `ecs:DescribeTaskDefinition`.

## [0.3.0rc41] - 2026-11-22

### Documentation

- The AWS, Compose and Portainer deployment guides list `SPARK__BOOTSTRAP__BEDROCK__MODELS` beside the other bootstrap Bedrock settings.

## [0.3.0rc40] - 2026-11-22

### Added

- **Bootstrap can create the Bedrock connection already curated.** `bootstrap.bedrock.models` (`SPARK__BOOTSTRAP__BEDROCK__MODELS`, comma-separated model ids, or a JSON list in a settings document) makes the connection bootstrap creates offer exactly those models at the Standard tier, with every other model off, so the first sign-in sees only what the deployment chose and no Cognisn account is needed to curate it afterwards. The ids are checked for form only (discovery may not have run); one the service does not list, or conduit refuses under the residency policy, stays stored, is shown in the Models dialog with the reason and is not offered. Unset, nothing changes. It applies only when bootstrap creates the connection and never to one that exists, was changed, disabled or deleted. Bootstrap's audit event records the list. `docs/deployment/identity.md` and `docs/connections.md` describe it.

### Fixed

- **Discovered models can be chosen like catalogue models.** The Models dialog is one list of every chat model the connection offers or could offer, catalogue and discovered alike (for example Amazon Bedrock's `au.` inference profiles), each with its Enabled switch, tier, where it is processed and conduit's residency verdict; a model conduit refuses stays visible with the reason and cannot be switched on. Before, only catalogue rows had a switch, and the first change curated the connection with the catalogue rows alone, which dropped every discovered model from the picker, including the working older Claude profiles. The first change now keeps every model offered until then, a model the service lists for the first time on a curated connection is off until an administrator switches it on (the dialog says so), and a choice survives a restart, a fresh discovery and a model leaving the listing. A conversation pinned to a switched-off or unlisted model behaves as before.

## [0.3.0rc39] - 2026-11-22

### Documentation

- **Release images.** `docs/deployment/release-images.md` describes the path of a release image end to end: the vulnerability gate and how to accept a finding, the central push, signing, and verifying an image with `scripts/verify-image.sh`, which operators run before changing a client instance's image tag. `docs/deployment/aws.md` gives the release role's trust (plain and immutable subject forms) and least-privilege permissions, the `spark-release` variables, the test deploy role's read access to the central repository, and the lifecycle rule caveat for signature tags.

### Security

- **A vulnerability gate in every image build.** `container.yml` scans the built image with Trivy (pinned action and Trivy version) after `deploy/check-image.sh` and before anything is pushed, and pushes that same image. A critical finding with a fixed version fails the build unless `.trivyignore` accepts it with a reason, the person accepting it and an expiry; an incomplete, duplicated or expired entry fails the build too. Critical findings with no fix and every high finding are listed in the job summary.
- **Release images are pushed to the central repository and signed.** A new `publish-central` job runs for every `v*` tag in the GitHub environment `spark-release`: it signs in through OIDC as the release role, copies the ghcr.io image byte for byte to `CENTRAL_ECR_REPOSITORY_URI` under its version tag (re-runs are accepted, another digest is refused, the copy is read back), signs that digest with cosign v2 and the KMS key `IMAGE_SIGNING_KEY` without the public transparency log, verifies it, and prints the digest and public key in the job summary. The release-candidate test deploy now waits for it and verifies the signed digest first; it needs the `spark-test` variables `CENTRAL_ECR_REPOSITORY_URI` and `IMAGE_SIGNING_PUBLIC_KEY`. Every third-party action in the container workflows is pinned by commit, and crane and cosign are installed by shared actions under `.github/actions/`.
- **Release images are verified before they are deployed.** `scripts/verify-image.sh <repository>:<tag>` checks that the tag names the expected digest and that the digest carries a valid cosign signature by the release key (a public key file, or the KMS key), exiting non-zero otherwise and changing nothing. `scripts/deploy-test.sh` now runs it first on every path: the test copy's digest must be the digest signed in the central repository, or the test stack is not touched. `scripts/copy-image.sh` makes the central copy as well as the test copy, byte for byte with crane, and hides ARNs in its messages.

## [0.3.0rc38] - 2026-11-22

### Security

- **Hardened containers.** Every Spark service in `deploy/compose.yaml`, the Portainer stack, the Docker Desktop stack and the live end-to-end overlay (`migrate`, `web`, `worker`, and the overlay's second web replica and MCP server) now runs with a read-only root filesystem, every Linux capability dropped, `no-new-privileges`, Docker's default seccomp profile and an init process. Spark writes only to its three volumes and to `/tmp`, a tmpfs mounted `noexec,nosuid,nodev` (2 GiB for web, which spools uploads and bundle imports there; 256 MiB for the worker; 64 MiB for migrate). The image declares `/tmp` as a volume, so ECS on Fargate gives the unprivileged user a writable `/tmp` under a read-only root, and keeps tiktoken's encoding cache on the model cache volume (`TIKTOKEN_CACHE_DIR`) instead of `/tmp`. `docs/deployment/container-hardening.md` explains each control, the writable paths and how to check a running container, and gives the equivalent ECS task definition settings (`readonlyRootFilesystem`, `linuxParameters` capabilities and `initProcessEnabled`, a task volume at `/tmp`, ECS Exec off). `tests/deploy/test_container_hardening.py` fails if a Spark service loses any of these controls.

## [0.3.0rc35] - 2026-11-22

### Changed

- **One Administration area, and a personal Account menu (server mode).** The Account menu now holds only the signed-in user's own pages: My account, My API keys, My preferences and Sign out. Administration has its own link in the top bar and its own pages with side navigation: Users and access (Users, Invitations, Single sign-on, API keys), Connections and models, Tools and MCP servers, Mail, Security, Instance settings, Usage and budgets, Audit trail and User bundles, with a landing page at `/admin`. The link and each entry are shown only to a user holding the permission that page already requires (an auditor sees the Audit trail alone); a user holding none has no Administration area, and `/admin` answers 403. No permission changes.
- **Instance settings are four pages.** The single instance settings page, which opened on Voice, is now Instance settings (default model, conversation, agents, scheduled actions and voice), Tools and MCP servers, Security and Mail, each saving only its own fields through the same endpoint. My preferences moved to `/account/preferences` and the audit trail to `/admin/audit`. The old addresses redirect, keeping the query string: `/settings` (to `/admin/settings` for an administrator, to My preferences for anyone else), `/settings/preferences`, `/audit` and `/audit/export`; a bookmark to a section of the old instance settings page opens the page that holds it now. Personal mode keeps its one Settings page and Usage link, with the sections in the same order as the server's Administration area.
- **Consistent page layout.** Every administration and account page has the same header: title, a short description and the page's actions at the top right. The account pages share a tab row. The connection list's buttons and the remaining icon-only buttons (actions, memories, MCP servers, knowledge, debates and panels) have visible labels or accessible names, with Delete shown in the danger colour; deleting still asks for confirmation as before.
- **The Cognisn logo in the web interface.** The header shows the supplied Cognisn logo (dark text on the light theme, light text on the dark theme) beside the product name SPARK, in place of the generic drawn mark. The sign-in pages, the welcome page and the start-up splash use the same logo; every page has the Cognisn favicon and app icon. Loading and waiting indicators show the Cognisn spinner, or the still mark when the browser asks for reduced motion. The assets are the supplied artwork, cropped and resized only, under `src/spark/web/static/img/`.
- **Keyboard and screen reader use.** Every link, button and menu item shows a visible focus ring in both themes; a "Skip to content" link leads each page; the theme switch is a pair of real buttons with names; icon-only buttons (the conversation toolbar, Send and Stop, modal close buttons, the menu toggle) have accessible names and tooltips, and the conversation toolbar shows a text label beside each icon on wide screens. Muted text is stronger so it meets the WCAG AA contrast ratio in both themes. Animations stop when the browser asks for reduced motion.

## [0.3.0rc34] - 2026-11-22

### Fixed

- **OAuth tokens refreshed by one process are no longer dropped by the other.** When the web process and `spark worker` refresh an MCP server's tokens at once and one is refused, its drop of the old tokens re-reads the stored record first and leaves tokens the other process has stored since, so the server stays signed in. A write whose record was replaced or removed as it was stored takes its entries back. Signing out of a server, or removing it, also removes any entry of its tokens that no record names, so nothing of them stays in the secrets store. Records written by earlier releases are read as before, and records written now are readable by them. No token is logged; only the server's name and counts. `docs/mcp-integration.md` describes it.

## [0.3.0rc33] - 2026-11-22

### Added

- **Autonomous actions use OAuth MCP servers.** The action executor builds its MCP manager as the web interface does, with SPARK's resolver over konfig's secrets store and that store for the OAuth tokens, so a server an administrator has signed in to connects for scheduled actions and **Run now** with the instance's tokens, refreshing them when they expire. On a server the action's servers now come from the `mcp.servers` instance setting (read for each run, credentials from the secrets store), so actions run by `spark worker` use MCP servers at all. A server that is not signed in, or whose refresh fails, is left out of the run and logged with its name and conduit's failure class only, and the action carries on with the others. When the web process and the worker refresh the same tokens at once, the one refused uses the tokens the other stored or, if none are stored yet, the server needs a new sign-in; a reader never sees a mixture. `docs/mcp-integration.md` describes it.

### Changed

- **An action reaches only the MCP servers its user may use.** The executor lists and calls MCP tools with the permissions of the user the action runs as (`spark.mcp.<server>`, read when the run starts) and audits each call under that user. In personal mode every configured server is offered, as before.

## [0.3.0rc32] - 2026-11-22

### Fixed

- **A model's reasoning reaches the chat page as the model produces it, before the answer streams.** The connection service now honours the conversation manager's reasoning callback, passing each reasoning block's readable text on as conduit reports it, instead of the page receiving it only when the call finishes. Redacted reasoning and signatures give nothing. A call that has already reported reasoning is not retried after a transient provider failure, so the page never shows the same reasoning twice, and a callback that fails never breaks the model call. The reasoning text is never logged.

## [0.3.0rc31] - 2026-11-21

### Changed

- **SPARK now requires cognisn-warden 0.1.1 or later.** Single sign-on administration records the administrator's address when a user's sign-in method or the single sign-on settings change.

## [0.3.0rc30] - 2026-11-21

### Added

- **Administrators configure single sign-on in Spark.** A **Single sign-on** page (`/admin/sso`, reached from the Users page's **Single sign-on settings** button, for holders of `spark.users.admin`) sets warden's settings: the issuer URL, the client ID, the client secret and whether single sign-on is on. The secret is written to the secrets store under warden's name for it and is never shown, returned or logged; a blank field keeps it and a new one replaces it. Single sign-on cannot be switched on without a stored secret. The page shows the redirect URI to register with the provider, with a copy button, and a **Test** of the saved settings that checks the secret, the issuer's discovery document (including that it names the same issuer), the signing algorithms and the provider's signing keys, signing nobody in. warden audits each change with field and secret names only (`warden.identity.sso.settings_changed`, `warden.identity.sso.client_secret_set`, `warden.identity.sso.configuration_tested`), and switching single sign-on off ends the sessions it issued. Switching it off while any active, suspended or invited user signs in only through it asks for confirmation first and names them. An administrator can change a user's sign-in method on the user's page. `docs/deployment/identity.md` describes it.

### Changed

- **Single sign-on is offered only once it is switched on and fully configured** (issuer URL, client ID and a stored client secret). Until then the sign-in and invitation pages show no single sign-on button or wording, My account shows the sign-in method as "Password", and the Users, user and Invitations pages offer only a password, refuse to create, invite or set a user as single sign-on only, and flag an existing single sign-on only user with "Cannot sign in: single sign-on is off".

## [0.3.0rc29] - 2026-11-21

### Added

- **MCP servers can use OAuth.** An HTTP or SSE server's authentication can be OAuth, through conduit's OAuth client (discovery with its resource and issuer checks, the authorisation code with PKCE, refresh rotation). The form takes a client ID (empty for dynamic registration), an optional client secret (written to the secrets store, never shown again, replaceable and removable), the issuer that pins the authorisation server (required with a secret) and scopes; certificate checks must stay on. A **Sign in** button beside each OAuth server opens the authorisation server; it returns the browser to Spark's callback, `/mcp/oauth/callback` under the instance's own address, which completes the sign-in and shows how it ended. The callback is reachable without a session, because the return is cross-site and Spark's session cookies are `SameSite=Strict`; it is bound to the browser that started the sign-in by its own short-lived `SameSite=Lax` cookie, used once, and conduit checks the answer's state, issuer and address. Each server shows Signed in, Needs sign-in, or Sign-in failed with conduit's reason (a server with no OAuth discovery metadata, for example), and **Sign out** removes its tokens, as do changing its URL, client ID or issuer and removing it. There is one sign-in per server for the instance. Tokens and dynamic registrations are kept only in konfig's secrets store, in entries of at most 1,000 characters, and never reach `config.yaml`, the instance settings, a page, a log or a user bundle. Signing in, signing out and a refresh that fails are audited (`spark.mcp.oauth.signed_in`, `spark.mcp.oauth.signed_out`, `spark.mcp.oauth.refresh_failed`) with the server's name and conduit's failure class only. `docs/mcp-integration.md` describes it.

### Changed

- **An MCP server's custom headers and basic credentials are sent to its own address only**, never to another origin such as an OAuth authorisation server.

## [0.3.0rc28] - 2026-11-21

### Added

- **A model's reasoning is shown outside its reply, as a collapsed "Thought process" line.** With Claude's thinking and Amazon Nova's `<thinking>` text (which conduit 0.1.0 delivers as reasoning, not answer text), the chat page shows "Thinking..." above the reply while the reasoning arrives and collapses it to "Thought process" when the answer starts; a click (or the keyboard) expands it, in a muted, smaller style that follows the theme. The line is a button with `aria-expanded`. Reasoning before a tool call keeps its own line. It is kept beside the message in a new `message_reasoning` table (revision `message_reasoning`, SQLite and PostgreSQL, removed with its message, kept as long as the message is) and shown again, collapsed, when the conversation is reopened. It is never part of the answer: not in the bubble, its copy button, an export (the stored tool-use state is stripped from exports too), the search index, the token count of the reply or the next turn's prompt. Reasoning tokens are already part of the provider's reported output tokens, so usage display is unchanged.

## [0.3.0rc27] - 2026-11-21

### Added

- **Discovered models show where they are processed, and why any is refused.** On the Connections page each connection's models view lists every model the service lists, with the Regions it is processed in, whether it is usable under the connection's residency and Region choice, and conduit's reason when it is refused. Differences between the catalogue and the listing (conduit's drift: no capability record, not listed, limits or capabilities differ, Regions declared) are shown as information and never hide a model. A model the service lists is no longer left out because the catalogue lacks its Region.
- **An administrator chooses the Regions for each connection.** A new Regions action on a connection offers conduit's documented lists for its service and sets the adapter's own setting: Bedrock processing (AWS Regions and global), Anthropic `inference_geo`, OpenAI `data_residency`, and a Foundry deployment (type and Azure Region). conduit validates the choice and its refusal is shown with nothing saved; the change is audited by field name only. The choice only narrows the deployment's residency policy, and a connection that chooses none is unchanged. `docs/deployment/aws.md` describes it for Bedrock.

### Changed

- **Adopted conduit 0.1.0** (`cognisn-conduit>=0.1.0`). Models are checked against the connection's provider settings (so its Region choice applies), discovery uses conduit's `uncatalogued`, `catalogued` and `drift` in place of the removed `undeclared`, and each provider is built on the connection's catalogue with the Regions and limits the service lists for each catalogued model, because the default catalogue no longer carries Region data (without this a Bedrock connection under a Regions policy offered no models). A failed or unsupported listing builds on the catalogue alone. A model the catalogue does not declare is still declared first, as before.
- **`bootstrap.bedrock.residency_regions` also sets the connection's Bedrock processing choice** (the listed Regions, without global). A Region conduit refuses (one where Bedrock's runtime endpoint is not offered) fails bootstrap with conduit's reason. An existing `aws-bedrock` connection is never changed.

## [0.3.0rc26] - 2026-11-20

### Fixed

- **The bootstrap marker no longer logs a warning on each settings load.** Bootstrap records that it has dealt with the Amazon Bedrock connection in an instance settings row (`bootstrap.bedrock.seeded`), which is not a setting. The registry now declares it as an internal key: a stored row is skipped quietly on load, and no API, page or export can read, set or list it.

## [0.3.0rc25] - 2026-11-20

### Added

- `spark bootstrap` can add an Amazon Bedrock connection that uses the task's IAM role: set `bootstrap.bedrock.region` (`SPARK__BOOTSTRAP__BEDROCK__REGION`), and optionally `bootstrap.bedrock.name` and `bootstrap.bedrock.residency_regions` (the Regions the cross-Region AU inference profiles may be processed in; global is never allowed). The connection `aws-bedrock` is added once, never changes or re-adds one an administrator has edited, disabled or deleted, and is added on an instance bootstrapped before this setting existed.

## [0.3.0rc23] - 2026-11-20

### Fixed
- **Server start-up confirms its identity keys against the secrets store, not konfig's cache.** The first full test deployment (0.3.0rc22) lost the TOTP and CSRF key writes to a stale read on Secrets Manager, and failed in warden's `SecretBox` with "secret warden.totp-key is not set", because Spark's own check after each write read konfig's write-through cache. `_ensure_secret` now refreshes konfig before reading back, and, before warden's `Identity` is built, start-up refreshes again and confirms the TOTP key, the CSRF key and the active signing key's seed by name; a missing one stops start-up with a `StartupConfigError` naming it (never its value). A signing key whose seed the store holds is kept on a re-run, otherwise a new one is rotated in, so `spark bootstrap` recovers the state rc22 left (logins, a signing key, no TOTP or CSRF key, no administrator). `cognisn-konfig` is now `>=0.5.1`, whose AWS bundle backend reads its own writes. `docs/deployment/aws.md` describes recovering a failed migrate task and confirming the keys by name

## [0.3.0rc22] - 2026-11-19

### Fixed
- **The deploy-test job copies the image to ECR with the digest unchanged.** The first real run (0.3.0rc21) used `docker buildx imagetools create`, which writes a new manifest, so ECR held a different digest from the published image and the job's own check stopped it before any AWS change. The copy is now `scripts/copy-image.sh`, which uses `crane copy` (a pinned, checksummed release installed by the job): it succeeds when ECR already holds the tag at the same digest, fails with a new-release-candidate message when it holds another digest (tags are immutable), and otherwise copies and requires the ECR digest to equal the published one. Stub tests cover each case and the masking of every identifier; `docs/deployment/aws.md` explains the copy. The next release candidate tag is the first real run of the fixed copy

## [0.3.0rc21] - 2026-11-19

### Changed
- **The live end-to-end stack comes up through `spark bootstrap`** (`deploy/live`, `tests/live`; test only). `stack.py prepare` writes the bootstrap settings (a synthetic first administrator at `example.com`) and the start-up mail settings into the sandbox's env file, keeping an existing file's konfig key and adding only what it lacks; `up` stores the SSO client secret and the mail password, lets the `migrate` service run `spark migrate && spark bootstrap` and starts the rest only once it succeeds, and no longer runs `spark identity create-admin`. The suite accepts the first administrator's invitation from the mail catcher's inbox on its first run against a stack. The overlay keeps `deploy/compose.yaml`'s shape and its one mail catcher, `mailpit`, now with STARTTLS from the stack's throwaway CA so `web2` and the workers, which keep network namespaces of their own, can send to it; the MCP sidecar joins the catcher's namespace, which `web` shares, and every published port stays on 127.0.0.1. Tests that create their own stub connection now declare the stub's model on it, as overlays belong to one connection since 0.3.0rc14
- **The live suite's runbook describes the bootstrap first run** (`deploy/live/RUNBOOK.md`): the settings `prepare` writes, what `up` does now, the stack's shape around the one mail catcher, how the first administrator is taken through bootstrap's invitation, the model stub's models declared after its connection is created, and the 0.3.0rc20 results (21 passed on a fresh stack, including the two tests that failed at rc9)

## [0.3.0rc20] - 2026-11-19

### Added
- **A release candidate deploys itself to the test environment.** A `deploy-test` job in `container-publish.yml` runs after the image is published for a `v0.3.0rcN` tag (never a final version or a manual dispatch), in the `spark-test` environment: it copies the image from ghcr.io to ECR by version, then `scripts/deploy-test.sh` sets `MigrateImageTag` through a limited CloudFormation change set, runs the one-off migrate task (`spark migrate && spark bootstrap`) and requires exit code 0, sets `ImageTag` through a second change set, and checks the stack, both services and `/ready`. Every AWS identifier is masked in the public run log. See [Running Spark on AWS](docs/deployment/aws.md#deploying-to-the-test-environment)

## [0.3.0rc19] - 2026-11-19

### Changed
- **The deployment guides describe `spark bootstrap` as the first run.** The deployment index, Docker Desktop and Portainer guides, the AWS guide's first-run lines, the README and the architecture notes now give `spark migrate` then `spark bootstrap` (with the bootstrap settings, the first administrator invited by mail and the mail catcher) as server mode's first run, and `spark identity create-admin` only as recovery, linking to the identity guide. `deploy/live/RUNBOOK.md` records what the live suite has run (the live provider step included) and what bootstrap changes for its stack
- **The Docker Desktop and Portainer stacks come up headless.** Their `migrate` service now runs `spark migrate && spark bootstrap`, web and worker start after it (the worker no longer waits for web), and a local mail catcher (`mailpit`) shares its network namespace with Spark's containers as in `deploy/compose.yaml`, so the first administrator's invitation arrives in its inbox with no `spark identity create-admin` step. The first administrator and the mail settings come from `SPARK__BOOTSTRAP__ADMIN__*` and `SPARK__MAIL__SMTP__*` variables (a placeholder administrator at `example.com` in the example environment); the web port is published by the catcher, and the Desktop `https` profile now proxies to it. Ports, volumes and image tags are unchanged. `tests/test_deploy_stacks.py` checks the new shape

## [0.3.0rc18] - 2026-11-19

### Changed
- Development: black is pinned at 26.10.1.

## [0.3.0rc17] - 2026-11-19

### Fixed
- **A model declared on a running connection can be used at once.** conduit's provider keeps the catalogue it was built with, and the connection runtime reused a provider whose settings, residency and secrets were unchanged, so a model declared through the models view (`POST /api/connections/{id}/overlays`) was offered but every turn on it failed (`model ... is not declared in the catalogue`) until a restart or a change to the connection. A digest of the connection's own overlay entries is now part of its provider's fingerprint: declaring a model, declaring it again or removing it rebuilds that connection's provider on every replica and worker that hears of the change, and every other connection keeps its provider. The live suite's set-up now declares its models after creating the stub connection, as an administrator would

## [0.3.0rc16] - 2026-11-19

### Added
- **A server comes up with nobody at a keyboard: `spark bootstrap`.** Run once as the schema owner after `spark migrate` (Compose's `migrate` service now runs `spark migrate && spark bootstrap`), it checks every bootstrap setting and fails once listing each missing or invalid one by its dotted and `SPARK__` names; creates the restricted database logins for web, worker and the audit purge from the URLs they connect with (`bootstrap.database.web_url`, `bootstrap.database.worker_url`, `worker.audit_purge_database_url`), with Spark's grants and warden's own, and verifies them; creates the instance identity (warden's signing key, the TOTP key, the CSRF key); stores the start-up `mail.smtp` values while the database holds none; and invites the first administrator (`bootstrap.admin.email`, `first_name`, `last_name`) through warden with the administrator role staged, by mail. It runs in one PostgreSQL advisory lock, records completion in a new `bootstrap` table (revision `bootstrap_record`), and a later run sends nothing; `--resend-invitation` resends. A URL asking for `sslmode=verify-full` needs a readable root certificate, and the refusal names the setting, never the URL
- **Web and worker wait for bootstrap** instead of racing it or exiting: the worker waits for the instance identity, and both for the bootstrap record when a first administrator is configured, checking every `bootstrap.wait_interval_seconds` (5) for up to `bootstrap.wait_seconds` (600), with one log line, then exit naming what is missing. A restricted login that does not exist yet counts as waiting, and while web waits its port answers `GET /health` with 200 (and `/ready` with 503), so health checks keep passing
- **A local mail catcher in Compose** (`mailpit`, inbox on `127.0.0.1:8025`), and example bootstrap and mail settings in `deploy/spark.env.example`

### Changed
- **`spark identity create-admin` is for recovery**: a new server's first administrator is invited by `spark bootstrap`; the command still restores an administrator or links the interim user guid
- **Compose**: the worker no longer waits for web to be healthy, and the Spark services share the mail catcher's network namespace, so it publishes the web port. The restricted database roles are made by bootstrap rather than by hand (docs/deployment/database.md)

## [0.3.0rc15] - 2026-11-19

### Added
- **`GET /health` and `GET /ready`** (`spark.web.endpoints.health`), for load balancers and container health checks, in personal and server mode, with no sign-in and outside warden's checks. `/health` answers 200 whenever the process serves and depends on nothing. `/ready` answers 200 only when the database answers, the schema is at both Alembic heads (Spark's and warden's) and the secrets store is readable, otherwise 503; its body names each check and Spark's version and never a secret, URL, host name or stack trace.
- **Running on AWS** (`docs/deployment/aws.md`): ECS on Fargate task definitions for web, worker and the one-off migrate task, EFS access points, the konfig settings document and secrets bundle, a database URL per login through `SPARK__DATABASE__URL=secret://database_url_<login>`, TLS to RDS, load balancer health checks, Bedrock through the task role, and each task role's policy.
- **The AWS RDS certificate authority bundle in the image** at `/etc/ssl/certs/rds-global-bundle.pem` (public certificates only, fetched at build time and checked against a pinned SHA-256), so `sslmode=verify-full` works against RDS with no `sslrootcert` in the URL when a task sets `PGSSLROOTCERT` to that path. `deploy/check-image.sh` checks the file is present, readable by the image's user and holds no private key.
- Tests that run konfig's settings document and secrets bundle against a stubbed Secrets Manager (a server starts with no master key; `SPARK__DATABASE__URL` selects the owner, web or worker login for web, migrate and worker and wins over any other `database.url`; every settings document key is honoured with its precedence against `SPARK__` variables; `KONFIG_AWS_SEED=false` leaves a pre-filled bundle untouched), that every connection Spark opens honours `PGSSLROOTCERT` and never falls back to a weaker TLS mode, and that a Bedrock connection with `credential_chain` builds its client with no keys.

### Changed
- The image's health check requests `/health` instead of `/loading/api/status`, which is unchanged.

## [0.3.0rc14] - 2026-11-19

### Fixed
- **A model declared on one connection is offered on that connection only.** Catalogue overlay entries (a Foundry deployment, a model pulled into Ollama) belong to the connection that declared them, and each connection's catalogue is conduit's catalogue plus its own entries. Before, a declaration was offered on every connection of the same catalogue, such as a direct Anthropic connection beside a Foundry one, or a second Ollama. The 409 for an id conduit's catalogue already lists, and declaring an entry again to correct it, now apply per connection; two connections may declare the same id with their own Region and limits. Deleting a connection deletes its declarations

### Changed
- **Overlay entries are kept per connection**: on a server, `catalogue_overlays` gains a `connection_id` (new revision `overlay_connection_scope`, with a downgrade that refuses while two connections declare one model differently); existing entries are copied to every connection that offered them, so none loses a model. In personal mode they live under each connection's `overlays` in `config.yaml`, and entries in the database from earlier 0.3.0 builds move there on the next start

## [0.3.0rc13] - 2026-11-19

### Fixed
- **The chat stream always tells the page a compaction ran.** After a turn finished, the stream forwarded only the tool events still queued, so the `compaction_start` and `compaction_complete` events the compactor reports at the end of a turn were often dropped and the page never showed "Compaction complete". Every event still queued when the turn ends, of every kind, is now sent in order with the same mapping as during the turn, before the final response

## [0.3.0rc12] - 2026-11-19

### Added
- **Declare a model by its id** in the models view of any connection (the administrator's Connections page, or Settings in personal mode): type the model id with its catalogue fields (kind, context window, output limit, capabilities, residency scope and Regions), without discovery. This is how a Microsoft Foundry deployment is added, by its deployment name; a Foundry connection offers only the deployments declared for it. The declaration uses the same overlay API, validation, CSRF check, permission and audit as declaring a discovered model

### Fixed
- **A Microsoft Foundry connection can offer models from the screens.** Foundry discovery is unsupported and the default in-Region policy refuses every public catalogue model, so until now a deployment could be declared only through the API
- **Declaring a model refuses an id conduit's catalogue already lists for the service** (409, naming the model). Before, such a declaration silently replaced conduit's entry for every connection of that service; Spark's own declarations can still be declared again to correct them

## [0.3.0rc11] - 2026-11-19

### Changed
- **The live end-to-end suite runs on connections and credits** (`tests/live`, `deploy/live`; integration-marked, never in the default suite): the rc1 checklist now chats through a `stub-ollama` connection on conduit's Ollama adapter, checks a connection's key changed on one replica against the other, and stops the send route at 100% of a role's credit allowance. New checks cover two connections of one service and one of another with discovery, an overlay declaration and a residency refusal; assignment and the allowance that applies; the 80% warning, the 100% stop with a turn in flight finishing and the usage CSV; MCP over HTTP with its audit event; a skill loaded with `use_skill`; a forced compaction; and personal mode's one-time upgrade of a 0.2 `config.yaml`. The scripted model server reports Ollama token counts and lists models over https for an Anthropic connection, an MCP server joins the stack, and the live chat uses a connection whose key is stored straight into the stack's secrets store. `deploy/live/RUNBOOK.md` is the runbook

## [0.3.0rc10] - 2026-11-18

### Changed
- **The wave gate**: the full suite now runs locally on the release branch tip at the end of each wave (`bash scripts/wave-gate.sh`), and the CI workflow (`ci.yml`) runs only when started by hand (`workflow_dispatch`), no longer on every push and pull request. The gate covers black and isort at their pinned versions, the blocking strict mypy list, the licence audit, the SQLite suite, the PostgreSQL suites (testcontainers), the uv smoke test, and the container image build with its checks. The macOS and Windows runs, Python 3.13 and the live end-to-end suites are not part of it. Publishing on a version tag is unchanged

### Added
- `scripts/wave-gate.sh`, the full suite command for the wave gate

## [0.3.0rc9] - 2026-11-18

### Changed
- **Connections guide** (`docs/connections.md`): adding a connection for each of the nine services, with its fields and authentication modes, the Region and residency policy and their defaults, several connections of one service, model discovery, the models view (enabling models, tiers, declaring a model the catalogue lacks), managing connections, personal mode, and upgrading from 0.2 (`config.yaml` providers converted on first start; `providers.*`, `models.offered` and `context_limits` no longer read)
- **Metering guide** (`docs/metering.md`): metered and unmetered connections, the base rate, tier multipliers and token weights (defaults 1,000, 2 and 0.5, and 1, 5, 0.1 and 1.25) with a worked example from `spark.usage.credits.estimate`, precision, assignments and allowances (a user's own over their roles', the highest role), the 80% warning, the 100% stop, the monthly reset, the usage view and its CSV, and the end of token budgets
- **Model services** (`docs/providers.md`) now covers getting an account and a credential from each service, linking to conduit's providers guide for how each is called; the 0.2 provider settings, model tables and `context_limits` are gone
- **In-app help and setup guides describe connections**: the user guide's Getting Started and Connections topics (in place of LLM Providers and its 0.2 model lists) and each provider setup guide's Spark steps now add a connection and choose its models, with credits on a server; an unknown setup guide redirects to the connections screen (`/admin/connections` on a server, `/settings#section-connections` in personal mode) in place of the removed providers section. The default `config.yaml` comments and examples use connection secrets and `connection/model` references, and say no code reads `token_management`
- **README**, getting started, configuration, security, architecture, development, containers and the server deployment pages describe connections, credits and allowances in place of providers and token budgets; the MCP guide gives the rule that plain `http` reaches loopback MCP servers only, conduit's failure classes and `secret://` resolution; the architecture describes MCP on the conduit loop (no MCP loop thread); conversations and tools describe compaction and skills on conduit; identity describes warden 0.1.0's password policy and forced password change

## [0.3.0rc8] - 2026-11-18

### Changed
- **MCP servers are reached through conduit's MCP client** (`cognisn-conduit[mcp]`, over the official MCP SDK): stdio (personal mode only, still refused on a server), streamable HTTP and SSE, with conduit's connection lifecycle, timeouts and clean shutdown. SPARK keeps its own policy above it: which servers a user may use (`spark.mcp.<server>`, now decided in the tool registry with the built-in tools), the audit event for every tool call, approvals, and the untrusted-content framing and inspection of every result, which happens once, in SPARK
- **MCP sessions run on the process's conduit loop**, the one the model connections use; the separate MCP loop thread is gone. The MCP settings endpoints run their connections there too, so a server saved or tested in personal mode no longer connects on the request's loop
- **MCP credentials reach conduit only as `secret://` references**, resolved through SPARK's resolver over konfig. A `secret://` value in a personal `config.yaml` MCP entry (a token or a stdio environment variable) is now resolved from the secrets store instead of being sent as written. Bearer tokens, API keys, basic credentials and custom headers all still work
- **Plain `http` MCP servers are accepted on this machine only** (`127.0.0.1`, `::1` or `localhost`); any other MCP server needs `https`. On a server an entry with a plain `http` URL to another host is refused when saved and ignored, with a warning, if already stored
- A server that cannot be reached at start-up is logged by name and left disconnected while the others connect; it is tried again when its settings change
- An MCP tool failure is reported with conduit's failure class (timeout, closed, rejected or protocol) and never the server's own error text
- **cognisn-conduit 0.1.0rc4 or later** is required, with its `mcp` extra (conduit 0.1.0rc4 accepts `mcp>=2.3,<3`)

## [0.3.0rc7] - 2026-11-18

### Added
- **Connections screens**: administrators manage model connections on a new Connections page (`/admin/connections`, server mode; in the Account menu and on the dashboard), and personal mode in a Connections section at the top of Settings. The list shows each connection's name, service, Region, residency policy, enabled models, last model discovery and status, and in server mode whether it is metered and how many assignments it has; a connection can be enabled, disabled, renamed and deleted. Deleting asks to confirm, and is refused while a scheduled action uses the connection, naming the actions
- **Add connection**: a drop-down of the nine services (Amazon Bedrock, Claude through Amazon Bedrock (mantle), Anthropic, Claude in Microsoft Foundry, OpenAI, X.AI, Microsoft Foundry (OpenAI-compatible), Google Gemini, Ollama) opens a modal with that service's fields from conduit's settings for its kind, an authentication chooser where it has several (long-term Bedrock API keys only once their allow setting is ticked), the Region and the residency policy (each service's default, or chosen scopes and Regions). Saving validates through conduit's provider registry and shows its refusal. Edit uses the same modal. Several connections of one service may exist
- **Write-only connection credentials**: a credential typed into the modal goes straight to the secrets store as `connections.<id>.<field>` (other server replicas are told to refresh), and the connection keeps only its `secret://` reference. Pages see each credential only as set or not set; a blank field keeps the stored one, and a credential no longer used (after a change of authentication, or a delete) is removed
- **Models view per connection**: conduit's catalogue models (with SPARK's own declarations) for the connection's service and Region, each marked reachable or not by the last model discovery (run on demand, and after each save, through conduit; the time of the last run is shown), refused with conduit's reason where the residency policy forbids it, with an enabled switch and a tier (lower, standard, higher). The first change keeps every model the connection offered until then. A reachable model the catalogue lacks (an Ollama model, say) is listed apart with a form declaring it to SPARK's catalogue (kind, context window, output limit, tools, vision, prompt caching, structured output, residency scope and Regions)
- **Metering and assignment on the connection** (server mode): metered or not, the base rate, the higher and lower tier multipliers and the four token weights, with a reset to the defaults and a worked example of a sample turn's credits at each tier; assignment to roles and named users, each with a monthly credit allowance. On a metered connection an allowance must be given, or No limit chosen explicitly
- **Permission `spark.admin.connections`** (server mode), held by the Administrator role: it guards every connections page and API (403 without it), and it is what lets a user see and try a connection that is not yet assigned to anyone
- Every connection change is recorded in the audit trail under the instance settings actions, naming the fields changed and never their values

### Changed
- **cognisn-conduit 0.1.0rc3 or later** is required (model discovery). Its `mcp` extra is not taken yet: conduit 0.1.0rc3 still asks for `mcp<2`, which SPARK's `mcp>=2.3` excludes
- **Administrators of connections**: a connection assigned to no one is offered to holders of `spark.admin.connections`, in place of `spark.settings.instance`
- The provider setup guides link back to the connections screens

## [0.3.0rc6] - 2026-11-16

### Added
- **Credits** (`spark.usage.credits`): every model call on a connection is charged credits when it is recorded, as (input x input weight + output x output weight + cache read x cache read weight + cache write x cache write weight) / the connection's base rate x the model's tier multiplier (standard 1, higher and lower set per connection; weights 1, 5, 0.1 and 1.25 by default). Credits are exact to six decimal places, rounded half up once per call, and each usage row keeps the rates it was charged at, so changing a connection's rates never changes what earlier calls cost. `credits.estimate(connection, counts)` gives what sample token counts would cost at each tier
- **Monthly credit allowances per metered connection** (server mode): a user's allowance on a metered connection is their own assignment's, otherwise the highest of their roles' assignments. Users are warned at 80%; at 100% new requests on that connection (chat turns on the stream and the send route, debate and panel turns and questions, scheduled actions and knowledge graph build chunks) are refused with a message naming the connection and the reset date, while a request already running finishes. Allowances reset at 00:00 UTC on the first of each month. Unmetered connections, and personal mode, have no limit
- **Knowledge graph builds are metered**: every extraction call is billed to the build's user (usage source `knowledge`)
- **The model picker** groups models by connection, shows each model's tier and, on a metered connection, the credits left this month, in a chat and when starting a conversation, debate or panel
- **`/api/usage/me`** answers in credits, for one connection (`?connection=` or `?model=`) or the user's most used metered connection, with every metered connection of theirs under `connections`

### Changed
- **The usage view and its CSV export** (`/admin/usage`) show usage per user, connection and model with the four token counts (input, output, cache read, cache write) and credits, totals per connection, and each user's standing on each metered connection
- **The credit banner** on the chat, debate and panel pages speaks of credits on a named connection instead of a token budget

### Removed
- **A14's token budgets**: role token budgets, per-user token budget overrides and their forms on the usage view (`/admin/usage/budgets/roles` and `/admin/usage/budgets/users`). Revision `credit_metering` drops `usage_role_budgets` and `usage_user_budgets` and adds `credits_micro` and `credit_inputs` to `usage_tracking`

### Upgrade notes
- **Server mode**: 0.3.0 was never released, so token budgets set on a release candidate are not migrated to credit allowances. Set allowances on each metered connection's assignments instead. Usage recorded before this revision costs no credits

## [0.3.0rc5] - 2026-11-16

### Changed
- **Skills on conduit**: SPARK's bundled and user skills are listed and loaded through conduit's skill layer (`spark.skills.source.SparkSkillSource` over conduit's filesystem source), keeping the rule that a bundled skill wins its name and serving each user only the skills they have turned on, globally and for the conversation. In chat, `use_skill` is conduit's progressive disclosure: a loaded skill's instructions join the system prompt, before its cache breakpoint, instead of the tool result, and stay loaded in later turns of the conversation (restored in order from its stored messages, across a compaction too), so the cached prefix is the same from call to call. `read_skill_resource` reads a skill's files once it is loaded. Debates, panels, sub-agents and scheduled actions keep receiving a skill's instructions as the tool result
- **SKILL.md validation is conduit's**: the skills page, import and skill authoring check every `SKILL.md` with conduit's parser, the one the model loads through. `version`, `license`, `compatibility`, `allowed-tools` (a list) and `metadata` are recorded; any other front matter key, a block value (`|` or `>`) or an empty body makes a skill invalid, with the reason shown. Authored skills write their description quoted, and their resource paths follow conduit's rule (letters, digits, `_`, `.` and `-` segments)
- **Compaction on conduit's compaction layer**: `ContextCompactor` keeps SPARK's summary prompt, markers and rollup history, and lets conduit's compactor decide and cut. The latest assistant turn now stays as it was after the summary, and the model reads the summary first; while a conversation still fits the model's window, a compaction happens only when it brings it under the threshold; past the emergency threshold without a summary, the older turns give way to the truncation notice and the latest turn stays. The system prompt and loaded skills are never touched, so the cached prefix is unchanged by a compaction
- **Compaction thresholds and prompt caching follow the instance settings at once** (server mode): `conversation.rollup_threshold`, `rollup_summary_ratio`, `emergency_rollup_threshold` and `prompt_caching` are read before each compaction check and model call, without a restart; a conversation's own prompt caching choice still applies

### Upgrade notes
- **Skills**: a user skill whose `SKILL.md` uses front matter keys other than conduit's, or block values, shows as invalid on the skills page until it is edited

## [0.3.0rc4] - 2026-11-16

### Added
- **A forced password change at sign-in** (server mode): when warden requires a new password before it issues a session (an administrator asked for it, the password expired, it no longer meets the password policy, or it is on a watch list), the sign-in goes on to a new-password step on the challenge screen (`POST /auth/challenge/change`) after the password and any second factor, and signs in once warden accepts the new password. After a forced enrolment the recovery codes are shown first, then the new-password step. No session cookie is set until then

### Changed
- **warden 0.1.0**: SPARK depends on `cognisn-warden>=0.1.0`, warden's first release, in place of 0.1.0b8. `spark migrate` brings warden's chain from 0.1.0b8's head (`7b2e9d4c1f08`) to 0.1.0's (`a9e4c27f13d8`), adding warden's passkey and password policy tables. warden brings `fido2` (BSD-2-Clause) as a new runtime dependency
- **Password refusals**: a password warden's policy refuses, on the account page, an invitation or a reset, shows warden's plain messages (for example "Use at least 12 characters. This password is too common.") instead of an error code list or, on the account page, an error page

### Upgrade notes
- **Server mode**: warden 0.1.0 enforces its default password policy, which refuses about 100,000 very common passwords wherever a password is set. A user whose current password is on that list is asked to choose a new one at their next password sign-in

## [0.3.0rc3] - 2026-11-16

### Added
- **Named model connections on conduit** (`spark.connections`): every model is now reached through conduit (`cognisn-conduit` 0.1.0rc2 or later, with the extras for Amazon Bedrock, Claude through Bedrock's mantle endpoint, Anthropic and Claude in Microsoft Foundry, OpenAI, X.AI and Microsoft Foundry, Google Gemini and Ollama, and konfig). A connection is one named service with its own conduit settings, Region and residency policy (in-Region for Bedrock, mantle and Foundry, global for direct APIs, local for Ollama, by default); several of one kind sit side by side, and every credential is a `secret://` reference resolved through konfig only when the provider is built. One connection runtime per process owns conduit's loop thread and builds one provider per enabled connection through conduit's provider registry, rebuilding a connection live when its settings or secrets change and never dropping a working one for a change that fails
- **Connection schema and repositories** (revision `connections`): connections, the models each offers (enabled, and a tier of lower, standard or higher), SPARK's catalogue overlay entries, per-connection metering settings (base rate, tier multipliers, and token weights of 1, 5, 0.1 and 1.25 for input, output, cache read and cache write) and assignments to roles or users with a monthly credit allowance; `usage_tracking` gains the connection and the cache read and write tokens apart. Every write notifies the other web replicas. The downgrade removes it all
- **Usage from conduit's events**: SPARK's event sink records every attributed model call from conduit's `model_call_finished` event, with the user, connection, model, task and the four token counts apart

### Changed
- **A model is a (connection, model) pair**, kept as `connection/model`. Chat turns, sub-agents, compaction, debates, panels, scheduled actions, knowledge graph builds and the action creation assistant each take a service of their own for it from the process's connection runtime, through conduit's sync facade; context windows and output limits come from conduit's catalogue plus SPARK's overlay. A model stored before connections (a bare model id) resolves to a connection that offers it
- **Models offered per connection**: a connection offers its enabled models, or, until some are chosen, every chat model the catalogue declares for its kind within its residency policy. On a server a user sees and may use only the connections assigned to them or their roles (a connection with no assignment yet is visible to administrators only); the model lists, every point where a model is chosen, each chat turn (403 on the send route) and each scheduled action's owner are held to it, and a sub-agent stays on its conversation's connection
- **Budget hook**: `spark.usage.budgets.check` and `status_for` take the connection a request will use; token budgets still apply across every connection. A user's monthly total counts uncached input, output, cache read and cache write tokens
- **The dashboard** lists the model connections the signed-in user may use, with their model counts
- **warden held at 0.1.0b8**, the build the 0.3.0 release line was proven against (warden 0.1.0b18 and 0.1.0 change its migration head and its typed session results)

### Removed
- **The 0.2 model layer** (`spark.llm`: the Anthropic, Bedrock, Gemini, Ollama and X.AI providers, `LLMManager`, its factory and `ContextLimitResolver`), and the direct `anthropic`, `boto3`, `botocore`, `google-genai`, `ollama` and `openai` dependencies (conduit's extras bring what its adapters need)
- **The providers settings**: the `providers.*` instance settings and `models.offered` (server), the LLM Providers section of the settings page, and `config.yaml`'s `providers` and `context_limits` sections. The connections screens arrive in a later 0.3.0 build

### Upgrade notes
- **Personal mode**: on the first start after upgrading, each provider in `config.yaml`'s `providers` section that is enabled or has a key becomes a named connection in a new `connections` section (`anthropic`, `aws-bedrock`, `ollama`, `google-gemini`, `xai`), keeping its keychain secret; a key still held in plain text moves into the keychain first. The `providers` section is removed, and the conversion never runs again. Bedrock connections start in-Region for their Region, so a cross-Region or global inference profile is refused until the connection's residency allows it. A conversation on a model conduit's catalogue does not declare answers with a message saying so: choose a model from the list
- **Server mode**: 0.3.0 was never released, so stored `providers.*` and `models.offered` settings are not migrated. They are ignored, and start-up lists them once; enter the services again as connections

## [0.3.0rc2] - 2026-11-05

### Fixed
- **Signing in from a browser in server mode**: the sign-in and account screens send no referrer, so browsers post their forms with `Origin: null`, which the Origin check refused for every browser sign-in. A `null` Origin now counts as no Origin, and the request passes only when the browser's fetch metadata says it came from the same origin (`Sec-Fetch-Site: same-origin`) and the Host is the public address; the screens keep `no-referrer`, so a link's token never leaves in a Referer
- **Docker Desktop guide**: the troubleshooting entry for the Origin refusal points to the web log's `serving` line and explains that changing the env file needs the `up -d` command again, not a restart

## [0.3.0rc1] - 2026-11-05

### Added
- **Docker Desktop stack** (`deploy/docker-desktop/compose.yaml`, `docs/deployment/docker-desktop.md`): server mode on one computer with every port on `127.0.0.1`, on `http://localhost` by default or behind Caddy on `https://localhost:8443` with the `https` profile, every credential a required variable from an env file, with the first administrator, backups that work from PowerShell, upgrades and troubleshooting
- **Portainer stack** (`deploy/portainer/stack.yaml`, `docs/deployment/portainer.md`): the server as a Portainer stack for a standalone Docker environment, configured only through the stack's environment variables (from the web editor or the Git repository), with a proxy container on the stack's network, the first administrator from the container console, standby workers, backups and upgrades

## [0.3.0a23] - 2026-11-05

### Fixed
- **Budgets on the plain send route**: `POST /chat/{id}/api/send` now gives the turn the signed-in user's roles, as the stream does, so a role budget stops it; a turn refused at 100% of the user's budget is answered 429 with the message and the user's standing instead of 500, and the model is not called
- **Live SSO test docstring**: the sample mock-oauth2-server configuration maps its token claims on `grant_type`, which the code exchange carries, and points to `deploy/live/stack.py` for the working configuration

## [0.3.0a22] - 2026-11-05

### Fixed
- **On/off settings from the environment**: konfig gives a `SPARK__` override as the string it was set to, so `SPARK__INTERFACE__BROWSER_HEARTBEAT__ENABLED=false` (set by the container image) read as on, and each web container stopped itself about every two minutes when no browser sent a heartbeat. Every on/off setting read from konfig now goes through one accessor (`spark.settings_values.setting_bool`) that takes `true`/`false`, `1`/`0`, `yes`/`no` and `on`/`off` in any case and refuses anything else, naming the setting: the browser heartbeat and auto-open, TLS, the LLM providers, autonomous actions and the daemon, prompt inspection, prompt caching, the voice cache, the email tool's TLS, and the switches shown on the settings and main menu pages
- **No browser heartbeat on a server**: the heartbeat monitor never starts in server mode, whatever `interface.browser_heartbeat.enabled` says
- **Live end-to-end overlay**: drops the day-long heartbeat interval it set to keep the web replicas running

## [0.3.0a21] - 2026-11-05

### Added
- **A separate connection for the audit purge** (server mode, `worker.audit_purge_database_url`): when set, to a PostgreSQL URL or a `secret://` reference resolved through the secrets store as `database.url` may be, the worker's `warden-audit-purge` duty connects with it for the purge alone, as warden's purger role, so the worker's own role can stay append-only on `warden.audit_events`. Unset, the purge uses `database.url` as before. A value that is not a PostgreSQL URL, or names a secret that is not set, stops `spark worker` at start-up with a message naming the setting, never the URL or its password

### Changed
- **Server deployment guide: database roles**: `docs/deployment/database.md` drops the `GRANT CREATE ON DATABASE` that web and worker roles needed, and says how to take it back; with an audit retention, a third login role, `spark_purger`, gets warden's purger grants (`warden audit grants --purger-role`) and the worker's env file names it in `SPARK__WORKER__AUDIT_PURGE_DATABASE_URL`, replacing the `DELETE` grant to the worker's role. The privilege checks cover `CREATE` on the database and the purger. The Compose guide, the operations page, the guide's index and a comment in `deploy/compose.yaml` follow

### Fixed
- **Server start-up as a restricted database role**: web and worker check the schema at start-up without running `CREATE SCHEMA IF NOT EXISTS spark`, which PostgreSQL refuses to a role without `CREATE` on the database even when the schema exists. Only `spark migrate` creates the schema, so web and worker can connect as login roles that own nothing and hold no `CREATE` on the database; an empty database is refused with "run `spark migrate`" as before. Personal mode is unchanged

## [0.3.0a20] - 2026-11-04

### Added
- **Server deployment guide** (`docs/deployment/`): running a Spark server with the Compose stack (services, roles, volumes, web and worker replicas, the migrate step, the files volume, pgvector 0.8 or later), konfig secrets in the encrypted store with `KONFIG_MASTER_KEY` or in AWS Secrets Manager with its IAM policy, and how a saved secret reaches every replica; the reverse proxy and TLS (`server.public_base_url`, the Origin and Host checks and the cookies), with Caddy and nginx examples; the first administrator (`spark identity create-admin`), roles, two-step verification, single sign-on through warden's settings and identity mail (`mail.smtp`, and links shown to administrators while it is unset); an external PostgreSQL, restricted database roles and the `DELETE` grant warden's audit purge needs on `warden.audit_events`; backups, restores, upgrades with `spark migrate` and rolling back; and moving people from personal mode with a user bundle. Each page says which of its commands were run for the guide and which were not
- **README: server mode**: a short section on running Spark as a multi-user server, linking the guide
- **Documentation index**: links the server deployment guide, and the container guide points to it instead of promising it for a later build

## [0.3.0a19] - 2026-11-04

### Added
- **Live end-to-end suite for rc1** (`tests/live`, `deploy/live`): the A18 checklist run against the Compose stack in server mode, marked `integration` and skipped unless `SPARK_LIVE_STACK` names a prepared stack, so CI and a plain `pytest` never run it. `deploy/live/stack.py` layers an overlay on `deploy/compose.yaml` with a second web replica, a standby worker, mock-oauth2-server and Mailpit behind a throwaway CA, and a scripted model server, writes the CA, certificates, `-dev-only` credentials and konfig key into a sandbox outside the repository, starts the stack and creates the first administrator with `spark identity create-admin`. The checks cover single sign-on, invitations and password resets mailed and completed from the link, a tool category a User may not have, the budget stop with the turn in flight finishing, a personal bundle exported and imported for a user, an untrusted tool result withheld, a chat attachment kept to its owner, a knowledge-graph build on the worker, worker failover, and a provider key saved on one replica used by the other without a restart. One live chat runs only when `SPARK_LIVE_PROVIDER` names the provider whose key the operator stored with `stack.py secret`

## [0.3.0a18] - 2026-11-04

### Changed
- **Container guide: identity mail**: `docs/container.md` describes setting `mail.smtp` on the instance page and the `mail_smtp_password` secret, and that invitations and password resets are mailed once a mail host is set
- **Reading your own files does not ask first**: `list_my_files` and `read_my_file` no longer prompt for approval in a conversation, as skill loading does not; they read only the user's own file area, and a server still refuses them to a role without the documents tools
- **Dependencies**: cognisn-konfig 0.5.0 or later, whose encrypted store reloads and locks, so a secret saved on one web replica reaches the others; the MCP SDK is pinned to its 2.x line (`mcp>=2.3,<3`), the major version the MCP client was rebuilt for
- **Strict typing in CI for the 0.3.0 server features**: the usage, bundles, MCP integration, chat attachment and knowledge graph job modules, with their endpoints and the model client factory, join CI's blocking `mypy --strict` step, replacing the three tests that ran mypy over them in the meantime

## [0.3.0a17] - 2026-11-04

### Added
- **Secrets reach every web replica** (server mode): saving or clearing a secret on the instance settings page sends a settings notification whose payload is the secret's key, never its value, and every replica's settings listener has konfig refresh its secrets store (the shared encrypted file or the AWS Secrets Manager bundle cache) before reloading, so the providers, voice and web search keys follow without a restart. The store is also refreshed whenever the listener reconnects. Two replicas saving different secrets at once both keep their change, through konfig's locked writes. Needs cognisn-konfig 0.5.0rc1 or later; with an older konfig a warning says secrets saved elsewhere apply only after a restart. The container guide's restart note is replaced

## [0.3.0a16] - 2026-11-04

### Added
- **Mail for invitations and password resets** (server mode, `mail.smtp`): administrators set an SMTP server on the instance page (host, port, TLS as STARTTLS, implicit TLS or none, sender address and name, username) with its password kept only in the secrets store (`mail_smtp_password`). Once a host is set, warden's invitations, resends, password reset links and second factor notices are mailed on a worker thread within 30 seconds, an administrator's screen says the link was sent instead of showing it, and a signed-out reset request is mailed while keeping its neutral answer. TLS is required and the server's certificate verified, except for plain text to a loopback relay; the instance page refuses plain text to any other host, and a host without a sender address. A message that cannot be delivered is reported without the credential or the server's reply. While the host is empty, links are shown to administrators once as before. Changes apply to the next message on every replica, without a restart. Personal mode has no mail settings
- **Test message** (server mode): an administrator sends a test message to their own address from the instance page (`POST /settings/api/mail/test`); a failure says why (for example the server refused the username or password) without echoing the credential. Each test is audited as `spark.mail.test_sent`, with its outcome; settings and password changes are audited by key, as other instance settings are

## [0.3.0a15] - 2026-11-04

### Added
- **Reading your own files** (both modes): two tools in the documents category, `list_my_files` and `read_my_file`, list and read the signed-in user's own file area: files attached in chat and documents Spark created. A file is addressed by its id; Word, Excel, PowerPoint and PDF files are read as text, other text files in pages of characters, and binary files are refused. Another user's file id answers as an id that does not exist. Personal mode reads the personal area (`<data directory>/files`) without any allowed paths configured; a server offers the tools only to a user holding `spark.tools.documents`. What they return enters the prompt as untrusted document content
- **Attachments in a chat message** (both modes): both send routes take the ids of files the user has uploaded to their area (`attachments`, a comma-separated query value on `/stream/chat`, a list on `/chat/<id>/api/send`). Each must be the signed-in user's own file, or the message is refused with 404 and nothing runs. The message the model receives then ends with a note naming each file by id and name, `[Attached files: read them with the read_my_file tool]`, never its content; the model reads the files with `read_my_file`. A message may carry up to 20 attachments, and may be attachments alone
- **Attach control in the chat composer** (both modes): a paperclip button uploads the chosen files to the user's own file area with the conversation id, through the page's CSRF-protected requests, and holds them as chips above the composer until the message is sent (each removable). Sent messages, live and from history, show their attachments as chips that download the file. A file over the upload limit is refused before it is sent, and refusals are shown above the composer naming the file: over the upload limit (with the limit), storage full (with the usage and quota), storage not available, or a refused upload. Personal mode attaches into the personal area

### Changed
- **The non-streaming send route follows the signed-in user's role** (server mode): `/chat/<id>/api/send` passes the user's permissions to the turn, as the streaming route does, so its tools follow the user's roles instead of being refused
- **Documentation**: the API reference gives the `attachments` parameter of both send routes and the note the model receives, and the architecture guide describes the attach flow and the two file tools

## [0.3.0a14] - 2026-11-04

### Added
- **User bundle format, version 1** (`spark.bundles`): one zip archive holding a user's conversations, memories, skills, knowledge graphs, scheduled actions and preferences, as JSON Lines per table plus file contents and skill files, under a manifest with the format version, a bundle id and each member's size and sha256. Only listed tables and columns are ever written, never a user guid or any instance configuration. Opening a bundle refuses one over the size limit, too many members or too large when unpacked, a member expanding too far, a member named outside the layout (absolute or parent paths, backslashes, hidden or device names), a link or encrypted member, a repeated member, another format or format version, a member that does not match the manifest, and anything shaped like a credential. Nothing is extracted to disk
- **Bundle export** (personal mode, `spark.bundles.exporter`): writes the local user's conversations (with their messages, files, links, tool and MCP toggles, debates, agent runs and context index), memories, knowledge graphs, skills (their folders and enable states), scheduled actions (with their tool permissions and run history), "Always" approvals, file area contents and preferences. Nothing of the instance travels: no provider, MCP server or other instance setting (only the transport of each MCP server the data refers to), no usage, voice usage, prompt inspection or daemon records, and only user-scope preferences. Every text value has the instance's secret values and anything shaped like a credential replaced, and a file or binary skill file holding one is left out and listed
- **Bundle import** (`spark.bundles.importer`): imports a checked bundle for one user in one transaction, every id mapped to a new one and every reference followed. Scheduled actions arrive disabled and unlocked (a clashing name gets " (imported)"). What a server cannot run is dropped and listed: approvals and per-conversation settings for the local-only tools and MCP tools, per-conversation MCP servers that are stdio or not offered by the server over HTTP or SSE, and the same in an action's tool permissions. The user's own memories, approvals, skill states and preferences win over the bundle's, and knowledge graph nodes and edges merge. Files land in the user's area under `imports/<bundle id>/`, charged to their quota; skills are kept there too, since a server's skills are instance-wide. On PostgreSQL imported vectors are added to pgvector. The report is kept as `imports/<bundle id>/report.json`, and importing the same bundle again for the same user is refused. A seeded personal SQLite database exported and imported into PostgreSQL is compared row for row in the tests
- **Export my data** (personal mode): a Settings button downloads the local user's bundle (`/bundles/export`, never cached), and `spark export [--output PATH]` writes it to a file (never overwriting one) and prints what it holds and left out. A server has no export
- **Import a user bundle** (server mode, `/admin/bundles`): an administrator uploads a bundle, chooses the warden user to import it for and sees the import report on screen. The page needs the new `spark.bundles.import` permission, which only the Administrator role holds, and is listed in the Account menu. The upload is cut off past 1 GB while it streams, and the bundle is checked before anything is written. The import and its audit record (`spark.bundle.imported`: the administrator, the target user, the bundle id and version and numbers of rows, files and items left out, never content) commit together; a refused import is audited as a failure with a reason code. Personal mode has no import page
- **User bundles guide** (`docs/bundles.md`): exporting, the version 1 format, what a bundle never holds, the import checks and what changes on the way in. A small synthetic version 1 bundle is committed as a test fixture and must keep importing

## [0.3.0a13] - 2026-11-04

### Added
- **MCP servers in server mode** (A12): a server allows HTTP and SSE MCP servers only. A stdio server runs a command on the host, so `mcp.servers` refuses one with a clear message however it is configured, and a stdio entry already stored is ignored with a warning while the other servers are kept. Server names are lower-case letters, digits, `-` and `_`, because each is part of its permission
- **MCP grants by role** (server mode): each server in `mcp.servers` lists the roles it is granted to (`roles`), which a user holds as the `spark.mcp.<server>` permission; a server listing no role is granted to no one. The MCP manager lists and calls only the servers a caller's permissions grant, and with no permissions lists nothing and refuses every call
- **MCP servers from the instance settings** (server mode, D37): the web process builds its MCP servers from the `mcp.servers` instance setting with credentials from konfig's secrets store, never from `config.yaml` (whose `mcp` section is ignored with a warning), and a change to a server or its credentials reconnects the affected servers on every replica without a restart
- **MCP editor on the instance page** (server mode): administrators add, edit, test, enable, disable and remove HTTP and SSE servers on the instance settings page, choose the roles each is granted to, and enter credentials write-only; the `/settings/mcp/*` API works on the instance setting and refuses stdio servers, unknown roles and invalid names with the reason
- **MCP servers shown per user** (server mode): the conversation tool panel, the main menu, the action tool list, the debate capabilities list and sub-agents show and use only the servers granted to the signed-in user's roles; requests made with an API key are granted no MCP server
- **MCP tools per user in a turn** (server mode): the tool list a chat turn sends to the model holds only the MCP servers granted to the turn's user, and each MCP call is checked against the same grants and audited with the turn's user and conversation; a sub-agent's MCP calls are audited in its parent conversation
- **MCP audit trail** (server mode): every MCP tool call is recorded in warden's audit trail with the user, conversation, server, tool and outcome (`spark.mcp.tool.called`), and every refusal as `spark.mcp.tool.refused`; arguments and results are never recorded

### Changed
- **MCP credentials** (server mode, A9): a server's bearer token, basic password and custom headers are not kept in `mcp.servers`; the setting refuses them, and a credential already stored there is dropped with a warning so it can be entered again into konfig's secrets store

### Fixed
- **MCP SDK 2.x**: HTTP MCP servers connect again (the SDK renamed its HTTP client), tool input schemas reach the model, a tool's own error is reported as an error, and an image result keeps its type. An unreachable HTTP server now fails to connect instead of cancelling the caller, and each connection is opened and closed in one task, as the SDK's transports require. MCP SDK 1.x still works

## [0.3.0a12] - 2026-11-04

### Added
- **Knowledge graph build jobs** (both engines): a new revision adds `kg_build_jobs`, one row per build, owned by its user, with its status (queued, running, complete, failed or cancelled), attempts, progress, result and error. A partial unique index allows one queued or running job per user and scope, so two web replicas cannot both start a build of the same graph. `spark.knowledge.jobs` enqueues, reads, cancels and retries a user's own jobs only; a worker claims the oldest queued job with `FOR UPDATE SKIP LOCKED` on PostgreSQL, so parallel workers never claim one job twice, and records progress and the outcome only while the job is still its own. The downgrade drops the table
- **Model clients without the web app** (`spark.llm.factory`): builds the enabled providers from a settings source with the web process's rules (Anthropic, AWS Bedrock, Ollama, Google Gemini, xAI), skipping a disabled or keyless provider and logging only the type of one that cannot start, and gives a model's own client (`ModelClients`), so the worker can call models without importing the web server
- **The worker builds queued knowledge graphs as their owner** (server mode): the active `spark worker` claims queued builds every `worker.knowledge_graph_poll_seconds` (default 5) and builds each as the user who queued it, reading and writing only that user's conversations and graph, with a model client from the instance settings as they are now. An owner with no warden user, a suspended or deactivated owner, or one without `spark.knowledge.instance` building the global graph is refused; the refusal is recorded on the job and audited (`spark.knowledge.build.refused`). A failed build is recorded with its error and can be retried; a cancel from any web replica stops the build before its next chunk, and a build left running by a stopped worker is failed after `worker.knowledge_graph_stale_seconds` (default 30 minutes) without progress, so it can be retried

### Changed
- **Knowledge graph builds are queued on a server** (server mode): starting a build queues a job for the worker instead of building in the web process (409 while one is queued or running for that graph), and the knowledge status, cancel and clear routes read the job table, so every web replica shows the same progress. `POST /knowledge/api/retry` queues a failed build again. Building, retrying or clearing the global graph needs `spark.knowledge.instance` (403 otherwise), and clearing waits until no build is active. The Knowledge page shows a queued build and offers Retry on a failed one. Personal mode still builds in-process

## [0.3.0a11] - 2026-11-04

### Added
- **Usage per model call and monthly token budgets** (both engines): a new revision gives every `usage_tracking` row the source of its model call (chat, compaction, agent, debate, panel or action), the action it ran for and its period, the UTC calendar month it was recorded in; existing rows take the month of their timestamp. Two new tables hold a monthly token budget per role and an optional per-user override, where an override may also be "unlimited". The usage repository records one row per call, sums a user's tokens for a month, reports usage by month, user and model, and sets and clears budgets. Downgrading removes the tables and columns
- **Usage metering and budget policy** (`spark.usage`): a metering wrapper records every model call a turn makes against the turn's user, with the model the call used and its source; input tokens include prompt-cache reads and writes, and a failure to record never breaks the call. The budget policy decides a user's monthly limit (their own override first, then on a server the most generous budget among their roles, otherwise unlimited), warns at 80%, refuses a new request at 100% with a message saying when the budget resets (00:00 UTC on the first of next month), and audits the refusal. Personal mode has no budget unless the local user's own budget is set. A new permission, `spark.usage.admin`, held only by Administrators, covers the usage view and budgets, and three audit actions record budget refusals, usage views and budget changes
- **Usage view, export and budgets** (`/admin/usage`, `spark.usage.admin`): an Administrator sees usage by month, user and model (users by email address on a server), each user's standing this month, and sets a monthly token budget per role and a per-user override (a number, `unlimited`, or empty to let the roles decide); `/admin/usage/export.csv` exports one month or every month, with cells a spreadsheet would run as formulas neutralised. Viewing, exporting and changing a budget are audited. Personal mode lists the view in its navigation and offers only the local user's own budget; a server lists it in the Account menu for Administrators only
- **Budget warning in the UI**: the chat, debate and panel pages show a banner from 80% of the user's monthly token budget, from `/api/usage/me` on load and from each finished turn, and say when it resets. A refused chat turn streams a `budget_exceeded` event with the message and stores nothing; a debate or panel run refused at the start, or paused part-way, says so and offers to resume; a question in QA past the budget is answered 429 without being stored

### Changed
- **Chat turns are metered and budgeted**: every model call a chat turn makes, its tool loop, its sub-agents and its context compaction (with a locked compaction model too) is recorded against the turn's user. A turn checks the user's monthly token budget before anything is stored: at 100% it is refused with a clear message, while a turn already running always finishes, even past the budget. The turn's result carries the user's budget standing for the UI's warning. The per-conversation token counters are unchanged
- **Debates and panels are metered and budgeted**: the judge's, moderator's, debaters' and panellists' model calls are recorded against the debate's or panel's user. A run or a question in QA is refused at 100% of the user's monthly token budget before anything starts; a run that reaches the budget part-way lets the speaker holding the floor finish, then pauses before the next turn with a `budget_exceeded` event, and resumes once the budget allows
- **Scheduled actions are metered and budgeted**: every model call of an action's run is recorded against its owner with the action. A run is refused at 100% of the owner's monthly token budget and the refusal is recorded in the action's run history, while a run already started finishes. On a server the worker reads the owner's roles from warden at run time with their permissions, and run now uses the signed-in user's roles

## [0.3.0a10] - 2026-11-03

### Added
- **warden's migration chain** (server mode): `spark migrate` runs warden's own migration chain, in its `warden` schema, after SPARK's and prints both revisions. The web process and `spark worker` refuse a database whose warden chain is behind, as they do for SPARK's own (`spark migrate` first). Personal mode is unchanged: SQLite has no warden schema, so the chain is skipped
- **User identities** (`user_identities`, both engines): each SPARK user guid is mapped onto one warden user. Existing data keeps its guid and stays attributable once that guid is linked to a warden user; a new warden user's guid is created on first use, and neither side of a mapping is ever rebound
- **Shared pool for warden**: warden works over SPARK's own PostgreSQL connection pool, and an audit event written inside a SPARK transaction commits or rolls back with it
- **Roles and permissions** (server mode, `spark.identity.permissions`): SPARK declares its permissions to warden, one per tool category (`spark.tools.<category>`) and one per capability (`spark.actions`, `spark.agents`, `spark.knowledge.instance`, `spark.settings.instance`, `spark.users.admin`, `spark.audit.read`, `spark.audit.export`, `spark.api_keys`), and four roles built from them: Administrator (everything), Auditor (reading and exporting the audit trail only), User (the tools a server offers, apart from sub-agents, and their own API keys) and Power user (a User who may also run scheduled actions, spawn sub-agents and build instance-wide knowledge graphs). Roles are data, so a new role needs no code change
- **Sign-in through warden** (server mode): users sign in at `/auth/sign-in` with their email address and password. warden's access and refresh tokens live in HttpOnly, Secure, SameSite=Strict cookies, the refresh token's scoped to the refresh path only, and an expired access token is refreshed on the server: a page load passes through the refresh path and comes back, and a script's request is answered `401 X-Spark-Session: refresh`, which `csrf.js` handles by refreshing once (one refresh at a time, shared across tabs where the browser allows) and retrying. Sign-out revokes the warden session. A second-factor challenge lands on a placeholder screen that a later build completes. Each request's user guid is the signed-in warden user's, so every user sees only their own data, and endpoints never fall back to the process's own guid. Personal mode keeps its terminal sign-in code
- **CSRF bound to the warden session** (server mode): every state-changing request carries a token that is an HMAC of its warden session, under a per-instance key kept in konfig's secrets store; a token from another session never matches. Requests authenticated by an API key (`Authorization: Bearer wdn_...`, limited to the key's scopes) need no token, but are still Origin checked when they come from a browser, and may not be combined with a session cookie
- **`spark identity create-admin`**: creates a server's first administrator through warden (safe to run again), reading the password from standard input or a prompt; `--link-user-guid` binds the interim single-user guid to the administrator so existing data stays theirs
- **warden at start-up** (server mode): the web process starts warden over SPARK's database and konfig's secrets store, rotating in a signing key and generating the TOTP and CSRF keys when they are missing, and installs warden's audit recorder

- **Audit events for SPARK's actions** (server mode): SPARK records its own actions in warden's audit trail beside warden's identity and administration events: instance setting, secret and preference changes, flagged tool results and tool result policy changes, tools refused by role or mode, file downloads, conversation and memories exports and skill downloads, and refused scheduled actions, from both the web process and the worker. The actor is the warden user; details never carry a value or content. An instance setting and its audit row commit or roll back together; any other failed audit is logged and never breaks the request
- **The worker prunes warden's data** (server mode): the active `spark worker` deletes warden's expired refresh and single-use tokens, second-factor challenges, sign-in throttle windows and single sign-on records every `worker.identity_prune_seconds` (default an hour) and, when `warden.audit.retention_days` is set, purges older audit rows behind a signed checkpoint every `worker.audit_purge_seconds` (default a day)
- **Sign-in and two-step verification screens** (server mode): the sign-in page offers single sign-on when it is configured and links to password reset; a second-factor challenge asks for a code from an authenticator app or a recovery code, with one message for every refused code; where warden requires a second factor the user has not set up, the challenge screen starts the enrolment with a QR code (drawn on the server with reportlab, already a dependency) and the key to copy, and confirming it signs in and shows the recovery codes once, never cached. The challenge stays in its own cookie, its forms carry a CSRF token bound to it, and `next` is followed only to a same-origin path. Personal mode's sign-in is unchanged
- **Invitation, password reset and single sign-on screens** (server mode): an invitation link (`/auth/invitation`) accepts with a password, applies the staged roles and signs the new user in, going on to the enrolment warden requires, or accepts through single sign-on; asking for a password reset (`/auth/password-reset`) answers the same whatever the address, before warden does any work, and a reset link (`/auth/reset`) sets the new password and ends every session. A bad, used or expired link gets one neutral message, and a password warden refuses leaves the link usable. Single sign-on starts at `/identity/auth/sso/start`; the provider returns to `/identity/auth/sso/callback`, and `/auth/sso/complete` exchanges the handoff code on the server with this browser's login binding and signs in, or shows warden's fixed failure message. Without a mail service warden's mails are not sent: a signed-out reset request stays neutral and administrators are shown invitation and reset links once instead (`spark.identity.mail`). A live single sign-on test against mock-oauth2-server is marked `integration`, which CI deselects
- **My account and my API keys** (server mode): `/account` shows the signed-in user's email address, roles and sign-in method, changes their password (ending their other sessions) and sets up an authenticator app when none is confirmed, showing the recovery codes once; replacing a confirmed one is an administrator's reset, as warden 0.1.0 has no self-service replacement. `/account/api-keys`, behind `spark.api_keys`, lists, creates and revokes the user's own keys: a key's scopes may not exceed the permissions of the request creating it, so a key cannot mint a wider key, and the key is shown once. An Account menu lists only the screens the user's roles allow, with sign-out; personal mode's menu is unchanged
- **User administration** (server mode, `spark.users.admin`): `/admin/users` lists users a page at a time, optionally of one status, and creates a user with a password or for single sign-on, with roles; each user's page assigns and revokes roles, suspends, reactivates or deactivates them, resets their two-step verification and sends a password reset link. `/admin/invitations` invites with roles granted on acceptance, resends (the old link stops working) and revokes pending invitations, and `/admin/api-keys` lists and revokes every user's API keys. warden's refusal to leave no active administrator is shown and changes nothing; warden audits every change. Without a mail service the invitation or reset link is shown to the administrator once, never cached or logged
- **Audit trail viewer and export** (server mode): `/audit`, behind `spark.audit.read`, shows warden's audit events newest first, a page at a time, filtered by actor (an email address or user id), action, outcome and dates, with actors shown by email address; `/audit/export`, behind `spark.audit.export`, streams the matching events as CSV or NDJSON through warden's export, which records the export itself. An Auditor reaches the audit trail and no other administration. The container guide describes creating the first administrator, inviting users, two-step verification and single sign-on

### Changed
- **Tools follow the signed-in user's role** (server mode): a tool category is offered and run only when the user's roles grant its `spark.tools.<category>` permission, in conversations, sub-agents, debates, panels, the tool lists and actions run from the web; a request with no signed-in user is refused every built-in tool. The local-only tools stay unavailable on a server whatever the role. Personal mode is unchanged
- **Instance settings follow the signed-in user's role** (server mode): the web start-up replaces the single-operator stub with a check backed by warden permissions, so only a user holding `spark.settings.instance` (an Administrator) may see or change instance settings and secrets; every signed-in user keeps their own preferences. Personal mode is unchanged
- **Dependencies**: `cognisn-warden>=0.1.0b8` (Apache-2.0) from PyPI, the identity, session, permission and audit library for server mode. pip and uv select its beta from the requirement alone, and its own requirements (alembic, argon2-cffi, cognisn-konfig, cryptography, fastapi, httpx, psycopg, pydantic, pyjwt and sqlalchemy) are MIT, BSD or Apache licensed or already accepted by the licence audit
- **Origin pinned to the public address** (server mode): the Origin and Host checks accept exactly the origin of `server.public_base_url` (plus `interface.allowed_origins`), event streams included, never the request's own Host header; personal mode keeps its bind-address rule
- **`server.public_base_url` is required in server mode** (https unless the host is loopback, and an origin with no path): Spark refuses to start without it. warden's own public address is derived from it, so it is set once. Upgrade note: the `warden.url`, `warden.client_id` and `warden.client_secret` placeholders are retired and refused, since warden runs inside Spark; warden's settings are the `warden` section of the configuration (for example `warden.identity.require_mfa`), and `warden.http` is Spark's to derive
- **Strict type checking**: CI also blocks on `mypy --strict` for the rewritten filesystem tool, the process liveness check, the web database accessors, the container's no-nvidia check and the server-mode sign-in endpoints, so every module added or rewritten in 0.3.0 is checked on Linux, macOS and Windows alike
- **Every read is scoped to the signed-in user** (server mode): each repository read and write takes the caller's user guid, and rows reached through a conversation, action or debate turn are scoped through its owner, so another user's id returns nothing and changes nothing. Scheduled actions are listed per user, and an action's runs and tool settings belong to its owner. Endpoints answer another user's conversation, message history, tool activity, agent runs, links, export, debate, panel, action, memory, file or knowledge graph with 404, as for an id that does not exist, and knowledge graph builds, their cancellation and their results are kept per user. In both modes a conversation, action or knowledge graph scope that does not exist now answers 404 where some routes answered 200 without effect. Upgrade note: repository functions that take a parent id now take the user guid after the executor (for example `messages.get_messages(db, user_guid, conversation_id)`)
- **Each chat turn acts for its own user** (server mode): the shared conversation manager passes a turn's user guid to memory tools, the knowledge graph, file tools and sub-agents, and a stream's tool and model approval prompts and agent cancel tokens travel with its turn (`TurnCallbacks`), so concurrent users never share a memory index, an agent's user or a prompt. Personal mode keeps its single local user
- **The worker runs every user's actions as their owner** (server mode): `spark worker` schedules every user's enabled actions and runs each as its owner, with the owner's run records, memories and file area, and tools that follow the owner's warden roles read at run time. An owner without `spark.actions`, a suspended or deactivated owner, or one with no warden user is refused, and the refusal is recorded in the action's run history (status `refused`); run now from the web is refused the same way for a user without `spark.actions`. Neither the web nor the worker uses the process's own user guid on a server any more; data made under the interim single-user guid stays attributable through `spark identity create-admin --link-user-guid`. Personal mode keeps its single local user
- **Action names are unique per user** (both modes): a new revision replaces the global unique action name with one per user, so users of a server never block or learn each other's action names; a clash answers 409 and names only the caller's own action. Downgrading past it refuses while two users share an action name
- **Host-process endpoints are refused on a server**: `/api/quit`, `/api/open-folder`, `/settings/api/lock` and `/settings/api/unlock` answer 404 in server mode, and the MCP server settings (`/settings/mcp/*`, which write `config.yaml`) need `spark.settings.instance`. Personal mode is unchanged
- **`spark worker` resolves a `secret://` database URL** (server mode): the worker configures its runtime with konfig's secrets before any database or tool work, as `spark web` and `spark migrate` do, so a `database.url` kept in the secrets store no longer stops it starting
- **Pending chat interactions belong to their user** (server mode): a stream's tool permission prompts, agent model approvals, agent cancel tokens and the stream itself are bound to the user whose turn raised them, so `/chat/permission/respond`, `/chat/agent/model-approve`, `/chat/agent/cancel` and `/stream/cancel` answer another user's id, or one that has ended, with 404 and change nothing. Personal mode is unchanged
- **Actions and skills follow the user's role** (server mode): creating, editing, toggling, running now and AI-creating actions need `spark.actions` (a Power user's), and a User is refused with 403 while still listing their own actions; importing, deleting and reloading skills, shared by every user, need `spark.settings.instance`, while each user still turns skills on or off for themselves. Personal mode is unchanged
- **Sub-agents need `spark.agents`** (server mode): spawning a sub-agent needs `spark.agents` wherever the spawn comes from (a chat turn, an action or another agent), beyond the `spark.tools.agents` permission that offers the tool; a refused spawn returns a tool error and starts nothing. Personal mode is unchanged
- **Sub-agents and the action assistant choose only offered models** (server mode): when `models.offered` is set, a sub-agent may be spawned only with an offered model (one spawned without a model keeps using its conversation's, even one that has left the list), the models listed to the LLM for sub-agents and for their approval prompt are only those offered, and the action creation assistant may create an action only with an offered model. `LLMManager.is_offered()` answers by the model list's own rule. Creating a conversation on a server no longer sets the shared manager's model, which every user's turns share. Personal mode is unchanged
- **The models offered are enforced where a model is chosen** (server mode): when `models.offered` is set, creating a conversation (its debate and panel agents included), changing a conversation's model, creating or editing an action, AI-creating an action, approving a sub-agent's model and the default model preference refuse a model that is not offered with 409 and a message naming it. A conversation pinned to a model that has left the list keeps working; its info carries `model_offered: false` and `model_notice`, and the chat page shows the notice. AI-creating an action answers through a service of its own for the chosen model instead of changing the shared manager's model, so one user's choice never changes another's. Personal mode, which has no list of models offered, is unchanged
- **Each chat turn answers through a model service of its own** (both modes): a turn no longer sets its conversation's model on the shared LLM manager and then invokes the manager's active provider, so two users' turns on different models at once each answer with their own model. `LLMManager.service_for()` gives a copy of the provider that lists the model, with the model set on the copy (sharing the provider's client and caches), and the turn uses it for invoking, counting tokens, the tool loop, prompt caching and compaction; the shared manager's provider and model never move. A conversation pinned to a model that has left `models.offered` keeps working, and a model no provider lists still falls back to the active provider. A locked compaction model (`compaction_model`) now compacts with a service of its own for that model, and a sub-agent, debate or panel service whose provider cannot be cloned is a copy, never the shared provider changed in place. The models listed for sub-agents come from the provider of the conversation's own model. A single user in personal mode sees no difference
- **The default model is the signed-in user's** (server mode): `/conversations/api/models` names the user's `default_model.model_id` preference (else the instance's), only when it is offered, and `default_model.mode` comes from the instance settings, never from `config.yaml`. A knowledge graph build without `knowledge_graph.build_model` extracts with the user's default model (in personal mode `config.yaml`'s), else the first model listed, through a service of its own, never whatever the shared manager last had; with no model at all the build is refused with 409. Personal mode's model list is unchanged
- **Developer guide**: `CLAUDE.md` lists the identity rules for server mode (how to find the user, check a permission, scope a repository call and record an audit event) and the shared modules for the next wave

## [0.3.0a9] - 2026-11-02

### Added
- **Untrusted content for files and commands** (personal mode): results of the filesystem read tools (`read_file`, `find_in_file`, `search_files`, `list_directory`, `get_file_info`, `get_directory_tree`) and system command output (`run_command`) now reach the model as marked, untrusted data and are inspected like web, MCP, document and sub-agent results. Each has its own action on a prompt injection or jailbreak match, `embedded_tools.tool_results.files` and `embedded_tools.tool_results.commands` (mark, warn or withhold; default warn), set on the personal settings page with the other result actions. A server never offers these tools, so it hides and refuses both settings

### Changed
- **Filesystem tool containment** (personal mode): the filesystem tools (`read_file`, `write_file`, `list_directory`, `search_files`, `get_file_info`, `find_in_file`, `get_directory_tree`) now use the same resolved-path check as the document and archive tools, so every file tool follows one containment rule over the configured allowed paths. Symlinks are resolved; `..` components, absolute paths outside the allowed paths, Windows drive, UNC and device forms, reserved device names and alternate data streams are refused with a clear message. A relative path is taken against the first allowed path rather than the process's working directory. Listings, trees and searches never show or descend into an entry that lies outside the allowed paths, and a search pattern may not leave the directory being searched

## [0.3.0a8] - 2026-11-02

### Changed
- **File areas at start-up**: `spark web` now sets up the file area from `files.root` while it validates the start-up configuration, so uploads and the file tools are available in the running app in both modes (they were set up only on the older start-up path)
- **Container image**: the build fails if any `nvidia-*` package is installed (`scripts/check_no_nvidia.py`, run after Spark is installed on the CPU-only PyTorch wheel), and `deploy/check-image.sh` checks a built image for them too. The image prepares `/var/lib/spark-files` for users' file areas
- **Compose stack**: users' file areas live on a named `spark-files` volume shared by the web and worker roles (`SPARK__FILES__ROOT=/var/lib/spark-files`), and the shared secrets file is named on the `spark-data` volume (`SPARK__SECRETS__FILE_PATH`), so every container reads the same one. [Running Spark in containers](docs/container.md) names the pgvector minimum (0.8 or later), the new volume and running several web replicas
- **Dependencies**: `cognisn-konfig[aws]>=0.4.0` (konfig with its AWS extra, for the AWS Secrets Manager secrets backends in server mode); konfig is MIT and its extra adds only boto3 (Apache-2.0), which SPARK already uses
- **Strict type checking**: CI now blocks on `mypy --strict` for the 0.3.0 modules added or rewritten since 0.3.0a1 (the vector store and embeddings, knowledge store, instance settings and their consumers, file areas, web security, sign-in and sessions, the files, settings and sign-in endpoints, tool registry and command policy, the file tools, untrusted tool results and the LLM manager)
- **Embeddings**: the web start-up warm-up and the knowledge graph tools construct `spark.index.SentenceTransformerEmbedding`. The 0.2.0 class name `spark.index.embeddings.EmbeddingModel` is retired; `spark.index.EmbeddingModel` is the embedding protocol only (upgrade note: code that constructed `EmbeddingModel()` constructs `SentenceTransformerEmbedding()` instead)
- **Server-mode web process**: the web role no longer starts the tray daemon in server mode (scheduled actions run in `spark worker`); personal mode starts it as before when actions and the daemon are enabled
- **Settings propagation in the running app**: the web lifespan starts the instance settings listener in server mode once the database is open, and stops it before the database closes, so an administrator's change on one web replica reaches every other replica without a restart. A replica whose listener cannot connect at start-up refuses to serve. Personal mode installs the `config.yaml` settings source as before
- **Server mode follows the instance settings** (`spark.instance_settings.consumers`): the LLM providers, the models offered, the conversation manager's embedded tools configuration (with prompt inspection) and the tool execution limits are read from the administrator's instance settings and secrets store, and follow every change without a restart. Providers are rebuilt only when a provider setting or credential changes; the model list shows only the models offered when that list is set. Local-only tool categories are left out of a server's tools configuration. Personal mode keeps reading `config.yaml`
- **Tool result actions as administrator policy** (server mode): the action for a flagged result from web, MCP, document and sub-agent tools (`embedded_tools.tool_results.<source>`: mark, warn or withhold) is an instance setting, shown under Security on the administrator's instance page and saved through `/settings/api/instance`. Each change is reported to the audit hook as `tool_result.policy_changed` (key, source, action, previous action, actor). Users cannot set it as a preference, and the personal settings endpoint does not accept it on a server. Personal mode keeps the setting on its own settings page
- **Local-only tools leave a server's settings**: the system command, filesystem and email settings no longer appear on a server's instance page or in its view of the settings registry and secrets (`spark.instance_settings.registry.offered_keys`), and saving them is still refused
- **Theme on a server** is each user's own preference: `/api/theme` reads and saves the signed-in user's `interface.theme` in server mode instead of writing `config.yaml`

## [0.3.0a7] - 2026-10-30

### Added
- **Worker role** (server mode): `spark worker` runs scheduled actions away from the web processes. Several workers may run against one database; one is active, holding a PostgreSQL advisory lock, and the others stand by and take over when it stops or loses its database connection. The worker refuses to start in personal mode, on SQLite, or on a database behind the current schema (run `spark migrate` first). Later releases add background duties through a registration point for periodic jobs and long-running services
- `spark web` starts the web interface; plain `spark` remains an alias for it
- **Container image**: a multi-stage `Dockerfile` (Python 3.12 slim, CPU-only PyTorch, no compiler or pip in the final image) running as the unprivileged user `spark` (uid 10001), with a healthcheck on the web role and volumes for data and the embedding model cache. The licence audit runs during the build. `deploy/check-image.sh` checks a built image (non-root, no build tools, healthcheck, no tests)
- **Compose stack** (`deploy/compose.yaml`): PostgreSQL with pgvector, a one-shot `spark migrate`, the web role and the worker role; the web port is published on 127.0.0.1 by default and credentials come only from an env file the operator writes (`deploy/spark.env.example`)
- **Image workflows**: CI builds and checks the image on every push and pull request; the Container publish workflow pushes to ghcr.io from a `v*` tag or a manual run, tagged only with a release candidate or final version (`0.3.0rcN`, `0.3.0`), never `latest`
- [Running Spark in containers](docs/container.md): build, roles, Compose and upgrades

### Changed
- The tray daemon and the background action daemon refuse to start in server mode, with a message pointing to `spark worker`. Personal mode is unchanged

## [0.3.0a6] - 2026-10-30

### Added
- **Per-user file areas** (`spark.files`): each user's files live in their own area behind a storage interface (`FileStore`); 0.3.0 stores them on a directory or mounted volume set by `files.root`, which defaults to `files` in the data directory in personal mode and must be set in server mode. Keys are always relative to the user's area
- **Storage quotas and upload limit**: `files.quota_mb` (per user; default 1024 in server mode, no quota in personal mode) and `files.max_upload_mb` (default 50); `0` means no limit. A file that would exceed either is refused with a message saying which limit applies, and nothing is stored. Usage is charged in the same database transaction that records the file, so parallel uploads cannot overrun a quota. New tables `user_files` and `user_file_usage` (migration `file_areas`)
- **Files API** (`/files/api`): upload a file (optionally to one of your conversations), list your files with your usage and limits, download and delete them. Every route is scoped to the signed-in user; another user's file is reported as not found. Downloads are always sent as attachments

### Changed
- **File tool containment**: the document, document creation and archive tools read and write only inside the signed-in user's file area in server mode (paths are relative to the area, and documents and extracted files count towards the quota), and only inside the configured allowed paths in personal mode. Every path is checked once, after resolving symlinks; `..` components, absolute paths outside the permitted area, Windows drive, UNC and device forms, reserved device names and alternate data streams are refused. Images embedded in created documents come from the same permitted area. In server mode these tools no longer need `allowed_paths`
- **Archive extraction** checks every member before writing anything: an archive with a member that would land outside the destination, or a link or special file member, is refused as a whole

## [0.3.0a5] - 2026-10-30

### Added
- **Instance settings** (`spark.instance_settings`): a typed registry of every setting SPARK accepts (key, scope, default and validation), and one accessor to read a setting in either mode. In server mode the administrator's non-secret settings (providers and models offered, MCP servers, tool policy actions, email and ElevenLabs switches, file quotas) live in a new `instance_settings` table and each user's preferences (default model, system instructions, theme, voice) in `user_preferences`; personal mode keeps `config.yaml`. Run `spark migrate` in server mode for the new tables
- **Settings propagation between web replicas**: a change made on one replica reaches the others over PostgreSQL LISTEN/NOTIFY; a dropped listening connection is re-established with back-off and every setting reloaded once it is back
- **Start-up configuration** validated before SPARK serves anything: the database URL (a URL or a `secret://` reference resolved through konfig), `server.public_base_url`, placeholder `warden` keys, and the secrets store. Server mode refuses the OS keychain and needs konfig's encrypted store with `KONFIG_MASTER_KEY` (`secrets.backend: encrypted_file`) or AWS Secrets Manager (`secrets.backend: aws_secrets_manager`, or `KONFIG_AWS_SECRETS_MANAGER`); each refusal names the setting

- **Settings pages in server mode**: administrators get an instance settings page (providers, models offered, tools, integrations, quotas) whose changes apply to every replica, and every user gets a "My preferences" page (default model, system instructions, theme, voice). Until warden is integrated the operator signed in with the start-up code is the administrator. Personal mode keeps the one settings page

### Changed
- **Secrets on the settings page are write-only**: each is shown as set or not set and can be replaced or cleared; no stored value is sent back to the browser
- **Settings are validated before anything is saved**: an unknown key, a setting of the wrong kind for the page, or an invalid value refuses the whole save with a message naming the setting, and nothing is written
- **Secret names now include their group**: `database.url` is stored as `database_url` (it was stored as `url`), `providers.anthropic.api_key` as `providers_anthropic_api_key`, and so on. On start-up (and in `spark migrate`) existing entries are moved to the new names and the references in `config.yaml` rewritten; secrets that 0.2 kept as plain text in `config.yaml` (the web search API keys) are moved into the secrets store

### Fixed
- A PostgreSQL URL saved on the settings page was stored as a `secret://` reference that start-up never resolved, so server mode refused to start with it

## [0.3.0a4] - 2026-10-30

### Added
- **Untrusted content in tool results**: results from web search and fetch, MCP tools, documents and archives, and sub-agents now reach the model inside marked untrusted-content blocks with a delimiter that is random for each turn, and the system prompt tells the model to treat their contents as data, never instructions. This applies to chat, sub-agents, debates, panels and scheduled actions. Each result is also checked for prompt injection and jailbreak patterns; for each source (web, MCP, documents, sub-agents) Spark marks a match, warns the model about it (the default) or withholds the result and tells the model why. Matches are shown in the chat sidecar and recorded with the other prompt inspection violations. Personal mode sets the actions under Settings, Security; a server reads them from `embedded_tools.tool_results.<source>`
- **Tool availability by mode**: in server mode the system command, filesystem and email tools are not offered at all. They are refused by name wherever a request comes from (a model turn, a sub-agent, a scheduled action), their settings sections are hidden, and the settings API refuses to save their settings, test the email connection or browse the server's directories. Personal mode keeps them as before. Every built-in tool now belongs to a category (`spark.tools.<category>`), and one registry function decides whether a category is available
- **Command blocklist across chained commands** (personal mode): the system command tool now checks every command in a command line against the blocklist, not only the first. It understands the chaining and nesting forms of each shell: `;`, `&&`, `||`, `|`, `&`, newlines, backticks, `$( )`, groups and `bash -c` on macOS and Linux; `&`, `|`, groups and `cmd /c` for cmd.exe; and `-Command` and `-EncodedCommand` payloads, `;`, script blocks and `Invoke-Expression` for PowerShell. A command line it cannot split with confidence (an unclosed quote or substitution, or a command name built from a variable or a wildcard) is refused with a message saying why

## [0.3.0a3] - 2026-10-30

### Added
- **Sign-in codes (personal mode)**: each code works once and expires after five minutes (`interface.login.code_ttl_seconds`), including the code in the link opened in the browser at start-up. Loading the sign-in page when no code is live shows a new one in the terminal. An address that fails five times within five minutes is locked out for fifteen (`interface.login.max_failures`, `failure_window_seconds`, `lockout_seconds`); failed attempts are logged with the address, never the code
- **Origin and CSRF checks**: every POST, PUT, PATCH and DELETE must come from Spark's own pages and carry the session's CSRF token, which the pages send automatically; chat, debate and panel event streams must come from Spark's own pages. A refused request gets a 403 saying which check failed. Further origins (for example a reverse proxy's public address) can be allowed with `interface.allowed_origins`
- Sessions also end 24 hours after sign-in, however active (`interface.session_max_age_hours`), alongside the existing inactivity timeout

### Changed
- The session cookie is `SameSite=Strict`, and `Secure` when Spark is served over HTTPS. Following a link to Spark from another site opens the sign-in page
- Signing out is a POST from the dashboard's Sign Out button, and ends the session on the server; `GET /logout` is no longer served
- Scripts that call the web API directly must send an `Origin` header naming the instance and an `X-CSRF-Token` header with the session's token

## [0.3.0a2] - 2026-10-30

### Added
- **Vector search in server mode**: memories and conversation context are searched in PostgreSQL with pgvector (an HNSW cosine index), filtered to the signed-in user in the same query. `spark migrate` creates the `vector` extension if it is missing (the database role needs the right to create it, or an administrator creates it first) and copies existing embeddings into the new tables. Personal mode keeps its SQLite storage and search unchanged
- **Embedding and vector store interfaces** (`spark.index.EmbeddingModel`, `spark.index.VectorStore`): the local sentence-transformers model on the CPU is the one implementation for now, so other embedding providers can be added later. Each stored vector records its dimension; after a change to an embedding model of another dimension, adding or searching is refused with a message asking for the index to be rebuilt, and the memory and context indexes gain `rebuild()`

### Fixed
- Knowledge graph entities and relationships, skill states and per-conversation skill states could be duplicated when two requests created the same one at the same moment (seen on PostgreSQL). They are now unique on their natural keys and merged in one statement. Upgrading merges existing duplicates, keeping the earliest entry: entity and relationship weights are added together and relationships are moved onto the kept entity, and skills keep their most recent on or off state

### Changed
- The installation guide shows how to install the CPU-only PyTorch on Linux (`uv tool install cognisn-spark --torch-backend cpu`, or PyTorch from its CPU index before `pip install cognisn-spark`), avoiding about 2.4 GB of unused NVIDIA CUDA packages
- New runtime dependency `pgvector` (MIT), the psycopg adapter for PostgreSQL's `vector` type, used in server mode

## [0.3.0a1] - 2026-10-29

### Added
- **Deployment mode**: a `mode` setting (`personal` or `server`, environment `SPARK__MODE`) read once at start-up through konfig. Personal mode keeps today's defaults (SQLite in the platform data directory). Server mode requires `database.url` to be a PostgreSQL URL and refuses to start otherwise
- **Versioned migrations**: an Alembic chain for SPARK, kept in a `spark` PostgreSQL schema with its own version table (the default schema on SQLite). The baseline reproduces the 0.2.0 schema exactly. `spark migrate` runs the chain (and, from a later release, warden's)

### Changed
- **Upgrading from 0.2.x (personal mode)**: on first start SPARK upgrades the existing SQLite database once: it applies 0.2.0's own schema statements, checks every column and index against the 0.2.0 baseline, and stamps the database. If anything differs it refuses with a list of the differences and changes nothing. Later schema changes are applied automatically at start-up in personal mode; in server mode run `spark migrate` first (SPARK refuses to start on a database behind the current schema)
- **Async data layer** (`spark.db`): a psycopg 3 connection pool for PostgreSQL and a WAL-mode aiosqlite pool for SQLite, replacing the single shared connection whose cursors could be read by another thread (the knowledge-graph status race). Synchronous code reaches it through one documented bridge. New runtime dependencies: `aiosqlite`, `psycopg[binary,pool]` and `alembic`
- README installation instructions now cover PyPI and uv only; the standalone download table is replaced by a note that standalone builds are paused
- The Database settings page offers the mode (personal or server) and, for server mode, the PostgreSQL URL (stored in the keychain); host, port, user and MySQL or SQL Server choices are gone

### Removed
- The `html2text` dependency (GPL-3.0-or-later). The web fetch tool converts pages to Markdown with `markdownify` (MIT), keeping links and headings and dropping images, scripts and styles as before
- **MySQL, MariaDB and SQL Server support**, the psycopg2 driver, and the `mysql`, `postgresql`, `mssql` and `all-databases` extras. Upgrade note: personal mode uses SQLite as before; PostgreSQL is supported in server mode (`mode: server` with `database.url`), through psycopg 3, which is now a standard dependency. A configuration that still sets `database.type` to `mysql`, `mariadb` or `mssql` is refused at start-up with a message saying so

### Fixed
- On Windows, checking whether the action daemon or the tray was already running sent a Ctrl+C to the console it shared (`os.kill(pid, 0)` is a Ctrl+C there); the check now asks Windows for the process state instead
- Windows path handling for skill resources
- The knowledge graph status page could fail with an error while a build was running, because the build and the status request shared one database connection
- Web requests no longer block the server while they read or write the database, and a slow conversation turn no longer delays other requests' database work
- Scheduled actions no longer open a new database connection (and re-check the schema) for every run and every tool call; the tray daemon reads its statistics through the same connection pool instead of opening the database file directly
- Stale scheduled-action locks are now released after 30 minutes as intended (the age check compared timestamps in two different text formats)

## [0.2.1] - 2026-10-28

0.2.0 was released on GitHub but did not reach PyPI. 0.2.1 is the first PyPI release of the 0.2 line and contains everything listed under 0.2.0.

### Fixed
- Releases publish to PyPI again. The pinned PyPI publish action used a twine that rejects the wheel metadata (version 2.5) written by current hatchling; it is now pinned to v1.14.3. The publish step no longer ignores errors, so a failed upload fails the release run, and re-releasing an existing version is skipped instead

## [0.2.0] - 2026-10-28

First stable release since 0.1.0. It consolidates the betas 0.2.0b1 to 0.2.0b17, released between 15 April and 26 July 2026, and is distributed through PyPI only: install it with `pip install cognisn-spark` or `uv tool install cognisn-spark`.

### Added
- **Conversation types**: conversation creation offers a type selection (Standard chat, Debate or Panel) as the framework for further chat styles
- **Debate mode**: a Pro and an Against agent, each with its own model, brief and full tool access, argue a user-defined topic across rounds and present structured evidence exhibits, while a Judge agent moderates, rules on the presented arguments only and answers follow-up questions; three-pane UI with per-turn cancellation and pause and resume
- **Debate agent capabilities**: per-agent tool and skill allowlists chosen at debate creation (judge: skills only), enabling asymmetric debates
- **Debate view polish**: per-pane chat-style tool activity groups, auto-scroll toggles, a highlighted Final Judgement card, Markdown and HTML export, and a floor indicator glow on the active agent's pane
- **Panel conversations**: 2 to 5 named AI panellists (per-panellist models, briefs and capability allowlists) plus an optional human panellist discuss a topic in moderator-directed rounds with shared visibility, a moderated synthesis, follow-up questions, a threaded discussion UI with a speaker rail, and Markdown and HTML export
- **Skills**: Claude-compatible SKILL.md skill folders with bundled resources; enabled skills are advertised in every LLM surface (chats, sub-agents, autonomous actions, debates) and loaded on demand via `use_skill`; `/skill-name` explicit trigger; approval-gated `create_skill` and `update_skill` authoring behind a bundled skill-creator skill; Skills management page with import, export and per-conversation toggles
- **Knowledge graphs**: two-level knowledge graphs built on demand by LLM extraction: a global graph over all conversations and memories, optional per-conversation graphs (a creation-time option), per-conversation opt-out of the global graph, and link-based pooling of conversation graphs; queryable by the model via `query_knowledge_graph` with automatic injection of relevant subgraph context; Knowledge page with build controls and an interactive force-directed visualisation
- **ElevenLabs voice (optional)**: natural text-to-speech as an opt-in integration. Enable it in Settings with an API key (stored in the OS keychain, never sent to the browser) and voice mode speaks with natural voices instead of the browser synthesiser, which remains the default and the automatic fallback on any error, quota exhaustion or missing key. Voice mode now works in debate and panel as well as chat, with a distinct voice per agent chosen at creation, three interaction modes (listen-along, immersive, listen-only), a monthly character cap, and an audio cache so repeated text is never billed twice
- **Run with uv**: Spark can be installed and run with `uv tool install cognisn-spark` (or `uvx cognisn-spark`); a `cognisn-spark` command alias makes the natural `uvx` invocation work. New `interface.port` and `interface.open_browser` settings (overridable via `SPARK__INTERFACE__PORT` and `SPARK__INTERFACE__OPEN_BROWSER`) allow a fixed port and a suppressed browser for headless and server runs. A CI smoke test installs the built wheel with uv and confirms it launches
- **System command tool**: execute shell commands (git, docker, aws, curl and so on) with OS-aware execution, a blocked command list and configurable approval prompts
- **Agent spawning**: the LLM can spawn independent sub-agents via the `spawn_agent` tool, with a dedicated Agents tab in the resizable sidecar panel; supports orchestrator-workers and chain modes; model auto-selection with user approval
- **Email tool**: send and draft emails via SMTP with HTML or plain text, to, cc and bcc, and file attachments; SMTP test connection button; passwords stored in the OS keychain
- **Document creation**: create Word (.docx), Excel (.xlsx), PowerPoint (.pptx) and PDF documents with advanced formatting (headings, tables, lists, images, styles)
- **Provider setup guides**: in-app setup guides for all LLM providers (Anthropic, AWS Bedrock, Ollama, Google Gemini, X.AI) with step-by-step instructions
- **Conversation to action**: create autonomous actions directly from conversations with AI-guided setup
- **AWS Bedrock API key authentication**: explicit access key, secret key and session token authentication alongside SSO
- **Windows code signing**: the release workflow signs the Windows executable and NSIS installer with SSL.com eSigner (binary builds are currently disabled; see Changed)
- **4-level tool approval**: Deny, Approve Once, Always (Conversation) and Always (Global), with a `global_tool_permissions` table
- **MCP UI enhancements**: edit MCP server configurations, view tools from the dashboard, and a manage servers link
- **Tool activity date grouping**: sidecar entries grouped by date with collapsible headers and call counts
- **Resizable sidecar**: Tools and Agents tabs with a drag-to-resize handle; the width persists in the session
- **Run now**: execute autonomous actions immediately from the Actions page
- **Theme persistence**: the dark or light theme preference is saved to config.yaml and persists across restarts
- **Directory browser**: filesystem `allowed_paths` uses a folder browser modal instead of a text input
- **Tool documentation**: documentation for `run_command`, `spawn_agent`, `list_provider_models`, `create_word`, `create_excel`, `create_powerpoint` and `create_pdf`
- Development tooling: `scripts/stamp_version.py` stamps a version and moves `[Unreleased]` into a dated changelog section, refusing a version that does not follow the current one under PEP 440; a worktree recipe at `dev/worktree.json`; contributor rules and project configuration in `CLAUDE.md`; `.gitattributes` enforcing LF line endings

### Changed
- **Releases are PyPI only**: the standalone macOS and Windows binaries, DMG and NSIS installers are not built for this release
- **Skill loading is transparent**: loading a skill (`use_skill` or `read_skill_resource`) no longer pauses for approval; it runs silently as a read-only progressive-disclosure step, in chats, debates, panels and sub-agents. Authoring skills (`create_skill` or `update_skill`) is still approval-gated
- **Debate and panel capabilities honour global skill settings**: the per-agent capability checklists in the debate and panel creation wizards list only skills that are enabled in the global settings, so a globally disabled skill no longer appears there (tools were already gated by their category settings)
- **Per-conversation skills control is easier to find**: in a conversation's tools panel, the Skills section is a distinct, labelled card with an enabled count and a note that it defaults to your global settings
- Autonomous action system prompt includes tool context, filesystem paths and OS information
- Autonomous action max_tokens guidance reflects the configured limit
- Autonomous action tool iterations increased to 25 (was 10)
- Action run history records the full activity log (tool calls and results)
- Max_tokens truncation triggers an automatic retry with a concise output instruction
- Prompt caching enabled for the daemon action executor
- CI now runs on pushes to release and workstream branches and on pull requests to release branches, as well as on `main`
- The `web_fetch` and `web_search` tool documentation now uses LF line endings, like the rest of the tree

### Fixed
- Debate and panel turns could fail with "No submit_argument call" (or discard a panellist's contribution) when the agent spent its whole tool budget researching, often after repeated web searches returned no results, and never reached the final submission tool. Agents now get a firm, tool-restricted prompt to submit before a turn is abandoned, and debaters and panellists have a larger research budget (25 tool iterations), so heavy research no longer throws the turn away
- Debate and panel modes now use prompt caching (on providers that support it: Anthropic, AWS Bedrock and Google Gemini) for every debater, panellist, judge and moderator turn. The system prompt and tool definitions are cached and reused across a turn's tool calls and across rounds, cutting token cost and latency. Previously these turns never requested caching, even with it enabled globally; they now follow the same `conversation.prompt_caching` setting as normal chats
- AWS Bedrock now honours prompt caching. The Converse provider previously ignored the caching flag entirely; it now inserts `cachePoint` blocks on the system prompt and tool definitions, reports cache read and write token metrics, and safely retries without caching for models that do not support it
- Debate and panel turns failed with "temperature is deprecated for this model" (HTTP 400) on the Claude 5 family (Sonnet 5, Fable 5) and Opus 4.7 and 4.8. The Anthropic Direct provider no longer sends the `temperature` parameter to models that reject it, and defensively retries without it if a model returns 400 on temperature
- Email settings `use_tls` and `require_approval` were never coerced to booleans, because a duplicate `_BOOL_STRING_KEYS` declaration silently overwrote the first
- Home page conversation lists now open debate and panel conversations in their own views (they were opening the standard chat view)
- Debate view now renders markdown in all three panes (was plain text)
- MCP stdio tool execution failing during conversations (event loop mismatch)
- Memory storage and dashboard using the wrong user GUID
- Tool activity sidecar empty when reopening past conversations
- Filesystem `allowed_paths` stored as a string instead of a list
- macOS app PATH missing common tool directories (Homebrew, Docker)
- Daemon MCP connections: independent connections per action execution
- Scheduler timezone: cron schedules now use the local timezone
- Scheduler sleep and wake recovery with stale lock clearing
- Email TLS string normalisation and secret resolution
- Agent provider isolation: concurrent conversations no longer conflict
- Settings tool configuration refreshes without a restart
- SSL auto-generates a self-signed certificate when enabled without certificate files

### Beta history
- 0.2.0b1 to 0.2.0b11 (15 April to 10 July 2026): system command tool, agent spawning, email and document creation tools, provider setup guides, AWS Bedrock key authentication, 4-level tool approval, sidecar and MCP UI improvements, and scheduler, daemon, MCP and settings fixes
- 0.2.0b12 (10 July 2026): conversation types, debate mode, panel conversations, skills and knowledge graphs
- 0.2.0b13 (14 July 2026): optional ElevenLabs voice; email settings and home page fixes
- 0.2.0b14 (23 July 2026): run with uv; releases become PyPI only
- 0.2.0b15 (25 July 2026): temperature fix for models that reject the parameter
- 0.2.0b16 (25 July 2026): transparent skill loading and skills configuration changes
- 0.2.0b17 (26 July 2026): forced final submission in debate and panel turns; prompt caching for debate, panel and AWS Bedrock

## [0.1.0] - 2026-04-06

First production release of Spark -- Secure Personal AI Research Kit.

### Added

#### LLM Providers
- **Anthropic** (Direct API) -- Claude models with prompt caching support
- **AWS Bedrock** -- Claude and other foundation models via AWS
- **Google Gemini** -- dynamic model discovery from Gemini API
- **Ollama** -- local model support with automatic model detection
- **X.AI (Grok)** -- Grok models via OpenAI-compatible API
- Dynamic model discovery from provider APIs with static fallback
- Model list caching across all providers
- Transient error retry (503, 500, rate limits) with exponential backoff
- Prompt caching for Anthropic (cache_control blocks on system prompt and tools)
- Per-conversation prompt caching toggle with global default
- Cache stats displayed in UI (tokens read, created, savings percentage)

#### Conversations
- Real-time streaming via Server-Sent Events (SSE)
- Intelligent context compaction (LLM-driven summarisation)
- Conversation linking for shared context across conversations
- RAG retrieval from compacted history (filters active messages to avoid duplication)
- Favourites with star toggle
- Export as Markdown, HTML, CSV, or JSON
- Per-conversation settings: model, instructions, RAG, compaction thresholds
- Model badge on each assistant response showing which model generated it
- Model selector modal with search, grouping by provider, tool support indicators
- Intermediate tool-use messages preserved in separate bubbles

#### Tools
- **Tool Activity Sidecar Panel** -- dedicated right-side panel for tool calls with timestamps, expandable parameters and results
- Inline "Used N tools" indicator in chat linking to sidecar
- **Built-in tools:** filesystem (read/write), documents (Word, Excel, PDF, PowerPoint), archives (ZIP, TAR), web search/fetch, datetime
- **Web search engines:** DuckDuckGo (default, no API key), Brave Search, Google (SerpAPI), Bing (Azure), SearXNG (self-hosted)
- **Tool documentation system:** 22 markdown docs, get_tool_documentation tool for LLM self-reference
- **MCP integration:** stdio, HTTP streamable, and SSE transports with hot-reload
- Per-conversation tool enable/disable for embedded and MCP tools
- Category-based tool approval (approving web_search also approves web_fetch)
- Tool permission system with Allow Once, Always Allow, and Deny

#### Memory
- Persistent memory with semantic vector search (sentence-transformers)
- Categories: facts, preferences, projects, instructions, relationships
- Auto-retrieval of relevant memories injected into conversation context
- Proactive memory storage when user shares information
- Import/export as JSON
- Memory management page with stats, edit, delete, and delete-all

#### Voice
- **Speech-to-text input** -- mic button for manual dictation
- **Voice Conversation Mode** -- full hands-free operation via headset button
- Auto-send after 1.5s silence, TTS reads response, auto-resumes listening
- Voice selector dropdown with all available browser TTS voices (persisted)

#### Autonomous Actions
- Scheduled AI tasks with cron or one-off schedules
- AI-assisted action creation (describe what you want, Spark builds it)
- Context modes: fresh (clean each run) or cumulative (previous results in prompt)
- Failure tracking with auto-disable after threshold
- Run history with status, results, and token usage
- System tray daemon (macOS, Windows) with stats polling

#### Web Interface
- Cognisn design system (Bootstrap 5.3, dark/light theme with persistence)
- Dashboard with provider status cards and clickable provider models modal
- Settings page with providers, database, interface, conversation, security, tools, MCP
- Global system instructions
- Settings lock with password protection
- Secret reveal (eye toggle fetches actual value from server)
- Built-in searchable user guide
- Auto-update checker with rendered markdown release notes and download link
- Keyboard shortcuts

#### Security
- Prompt inspection with pattern matching (injection, jailbreak, PII detection)
- Configurable levels (basic, standard, strict) and actions (block, warn, log_only)
- Session-based authentication with cookie security (HTTPOnly, SameSite, Secure)
- API keys stored in OS keychain via cognisn-konfig

#### Platform
- **macOS:** signed and notarized DMG (ARM64, x86_64) with native splash screen
- **Windows:** NSIS installer with clean upgrade handling
- **Linux:** pip install
- PyApp distribution with Cognisn fork splash screen (v0.29.0-splash.4)

#### Database
- SQLite (default), MySQL, PostgreSQL, MSSQL
- Idempotent schema with automatic migrations

#### Documentation
- 16 comprehensive docs with Mermaid diagrams
- Covers installation, configuration, providers, conversations, tools, MCP, memory, actions, voice, web search, security, auto-update, architecture, development, API reference

#### Quality
- 398 automated tests across 19 test files
- SonarCloud: all A ratings (0 bugs, 0 vulnerabilities, 0 hotspots)
- CI on Ubuntu, macOS, Windows (Python 3.12, 3.13)

[0.2.1]: https://github.com/Cognisn/spark/releases/tag/v0.2.1
[0.2.0]: https://github.com/Cognisn/spark/releases/tag/v0.2.0
[0.1.0]: https://github.com/Cognisn/spark/releases/tag/v0.1.0
