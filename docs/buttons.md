# Buttons in Replies

The assistant can put buttons under its reply. Action buttons run one saved tool call
when clicked, with no model step: opening a knowledge base document as a PDF, or
turning a tag on and off. Reply buttons send a chosen option back to the assistant as
your message. Buttons work in personal and server mode.

## Kinds of button

- **Action**: runs one exact tool call. When it acts on several items it asks you to
  confirm the count first.
- **Toggle**: shows whether something is on (for example whether a document carries a
  tag) and turns it on or off. Spark reads the state when the message is drawn or
  reopened and after each click, for the buttons on screen, and keeps that reading for
  15 seconds.
- **Open**: fetches a document and opens it in the preview pane, with Download. While a
  rendition is still being made the button shows how long it has waited (up to two
  minutes). The document is kept under Generated or retrieved and reused on later clicks
  while the link the call returns is unchanged.
- **Reply**: sends the option's label as your message, and the assistant is told which
  option it was. A set allows one choice and then locks, showing the choice; a set the
  assistant marks as multi-select lets you choose several and press **Send**. A set in
  an older message locks once the conversation moves on. Action buttons never lock and
  work in any message of the conversation.

Hover over a button, or move to it with the keyboard, to see what it does: the tool, the
items it acts on and the change. This comes from the saved call, not from the
assistant's words. Buttons are ordinary page buttons: **Tab** moves between them, and
**Enter** or **Space** presses one. A button you cannot use stays focusable and says why.

## What a click does

The page holds only each button's id. When the assistant adds buttons, Spark checks
every call and keeps it on its server; a click sends the id and nothing else, and the
server runs exactly the saved call, as the person who clicked, with their own tools,
roles and MCP servers. Clicks never start a turn. When someone next sends a message,
the assistant receives Spark's own record of the clicks since its last reply (who
clicked, the tool, the items and the outcome, and any reply choice with its option id),
labelled as Spark's record, at most 2,000 characters. The full record is in the audit
log.

A click is the approval for that one call, so a tool you have not yet allowed does not
ask. A tool you have set to never be allowed (in the conversation, or for every
conversation) stays refused.

A toggle that changes a list the tool replaces whole (such as a document's tags) reads
the list immediately before it writes, and writes it back with the one value added or
removed. Two people changing the same list at the same moment can still overwrite each
other's change, because the tool offers no way to add or remove a single value.

## Tool classes

Every tool is classed **read**, **write** or **destructive**. Buttons can run read and
write tools; destructive tools (delete, send, publish, share, run code) never.

- Spark's built-in tools are classed by Spark.
- An MCP tool takes its class from its server's hints: read-only when it says so;
  otherwise write when it says it is not destructive; otherwise destructive. A tool
  without hints is destructive, as the MCP specification's defaults say. (Spark's MCP
  connection does not yet pass a server's hints on, so today every MCP tool starts as
  destructive.)

An administrator can change any tool's class and switch any tool off for buttons on the
**Button tools** page (Administration, `/admin/button-tools`; in personal mode, from
Settings). In server mode these are instance settings,
`buttons.tool_classes` and `buttons.disabled_tools`, recorded in the audit log like
every setting; in personal mode they are kept in `config.yaml`. A class or a switch
applies to every button at its next click, including buttons already in conversations:
a tool classed destructive or switched off is refused at the click. For a knowledge
base whose tools carry no hints, class its tag and document reads as read and its tag
update as write once for the instance.

## Who can click

Every click and state check runs as the person viewing.

- The conversation's owner and Contributors can use read and write buttons.
- Read-only members can use read buttons. Write buttons are shown disabled with the
  reason; a toggle still shows its state when its read call is one they may run.
- Anyone without the button's tool (their roles do not grant the tool, or the MCP
  server is not granted to them) sees the button disabled with the reason.
- Reply buttons need the right to send in the conversation; the turn runs as the person
  who chose.
- Anyone who cannot read the conversation cannot see or click its buttons.

## For developers

- The tool is `add_buttons`; its input schema is the button definition
  (`spark.buttons.definition.INPUT_SCHEMA`).
- `GET /buttons/api/sets/{set_id}`: the set as the viewer sees it.
- `GET /buttons/api/state?ids=a,b`: toggle states, at most 50 ids.
- `POST /buttons/api/{button_id}/click`: body `{}`, `{"confirmation": token}` or
  (buttons in tables) `{"row": id}`; any other field is refused.
- `POST /buttons/api/{set_id}/choose`: body `{"options": [ids]}`.
- Audit actions: `spark.buttons.added`, `spark.buttons.clicked`, `spark.buttons.refused`
  and `spark.buttons.reply_chosen`.
