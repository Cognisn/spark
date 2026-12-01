# Buttons

`add_buttons` puts buttons under your reply. The same definitions go in a table's buttons column (see `cell-types.md`). SPARK keeps every button on its server: the page holds only a button's id, and a click runs exactly the call you saved, as the person who clicks, with no model step. You are told about clicks on the next turn.

`add_buttons` takes `buttons` (up to 12 action buttons) and `reply` (reply options), at least one of them.

## The button fields

| Field | Used by | Meaning |
|---|---|---|
| `kind` | all | `action`, `toggle` or `open` |
| `label` | all | Plain text, at most 40 characters: say what happens ("Open PDF", "Tag Relevant") |
| `call` | `action`, `open` | One exact call: `{"tool": ..., "arguments": {...}}` |
| `targets` | `action` | The argument that lists the items the call acts on |
| `on` and `off` | `toggle` | The calls that turn it on and off |
| `state` | `toggle` | `{"call", "path", "value"}`: a read call, the `path` into its JSON result and the `value` that means on |
| `list` | `toggle` | A list toggle: `{"read", "path", "value", "write"}` |
| `link_path` | `open` | Where the document link is in the call's result |
| `job` | `open` | A rendition that may still be made: `{"id_path", "status", "state_path", "ready", "failed", "link_path"}` |

A `path` is a list of 1 to 8 keys (text) or list positions (whole numbers) into the call's JSON result. A `value` is text (at most 200 characters), a number, `true` or `false`.

## Which tools may be bound

- Every tool is classed read, write or destructive. Buttons run read and write tools only, never destructive ones: delete, send, publish, share and run-code tools are refused.
- A built-in tool is classed by SPARK. An MCP tool takes its class from its server's hints, and one without hints counts as destructive until an administrator classes it. Expect a refusal for a tool nobody has classed.
- A call to a tool the user does not have, a switched-off tool, or arguments that do not fit the tool's input schema are refused, and nothing is added. The message names what to change. A refusal means exactly that: do not retry the same button, and do not rename or wrap the tool to get round it. Tell the user, and offer another route.
- The same checks run again at every click, so a tool reclassed as destructive later stops working.
- Read-only members of a conversation can use read buttons only; write buttons show disabled, with the reason.

A destructive tool is refused (this example is the refused case, never send it):

```json
{"buttons": [{"kind": "action", "label": "Delete document (refused)",
  "call": {"tool": "delete_document", "arguments": {"document_id": "doc-1"}}}]}
```

## Action

One exact call. Use `targets` when the call acts on a list of items (for example `document_ids`). A write that acts on more than one item asks the user to confirm first ("This changes 12 items").

```json
{"buttons": [{"kind": "action", "label": "Tag both reviewed",
  "call": {"tool": "update_document_tags",
           "arguments": {"document_ids": ["doc-1", "doc-2"], "tags": ["reviewed"]}},
  "targets": "document_ids"}]}
```

## Toggle

A toggle shows whether something is on and turns it on or off. SPARK reads the state when the buttons are drawn and after each click.

Give `on`, `off` and `state`:

```json
{"buttons": [{"kind": "toggle", "label": "Reviewed",
  "on": {"tool": "update_document_tags", "arguments": {"document_id": "doc-1", "tags": ["reviewed"]}},
  "off": {"tool": "update_document_tags", "arguments": {"document_id": "doc-1", "tags": []}},
  "state": {"call": {"tool": "get_document_tags", "arguments": {"document_id": "doc-1"}},
            "path": ["tags", 0], "value": "reviewed"}}]}
```

### The list toggle (KVASIR tags)

A tag toggle on a server whose write replaces the whole tag list (KVASIR's `update_document_tags` does) must be a `list` toggle, so the tags another person set in the meantime are kept. Give the `read` call, the `path` to the list in its result, the `value` (the one tag) and the `write` call. SPARK reads the list immediately before writing, adds or removes the one value, and fills the `list_argument` of the write with the new list. Do not put the list argument in the write's `arguments`.

```json
{"buttons": [{"kind": "toggle", "label": "Relevant",
  "list": {"read": {"tool": "get_document_tags", "arguments": {"document_id": "doc-1"}},
           "path": ["tags"], "value": "relevant",
           "write": {"tool": "update_document_tags", "arguments": {"document_id": "doc-1"},
                     "list_argument": "tags"}}}]}
```

Two people toggling the same list at the same moment can still overwrite each other, because the tool has no way to add or remove one value.

## Open

An open button calls a read tool whose JSON result holds a document link at `link_path`, and opens the document in the preview pane with Download. Give `job` when the call may return a job id while the rendition is still being made: `id_path` is where the job id is, `status` is the call that takes it (`id_argument` names the argument), `state_path` is where the job's state is, `ready` and `failed` are the values for done and failed, and `link_path` is where the link is in the finished result.

```json
{"buttons": [{"kind": "open", "label": "Open as PDF",
  "call": {"tool": "get_document_binary", "arguments": {"document_id": "doc-1", "format": "pdf"}},
  "link_path": ["url"]}]}
```

## Buttons in a table

In a buttons column, write arguments as `{"$column": "<name>"}` and SPARK fills each row's own value, hidden columns included. A row with no value for a column its button uses gets no button. A table with buttons holds at most 500 rows.

`table_buttons` act on several rows. Each is an action with `kind`, `label`, `call` and `targets`: the `targets` argument's value is `{"$column": "<name>"}`, and SPARK fills it with that column's values from the rows chosen. `scopes` lists which rows the user may choose: `selected` (the rows ticked), `view` (the current filters and sort, every page) or `all`. A write over more than one row asks once with the count.

## Reply buttons

`reply` (with its `options`) sends the chosen label back to you as the user's message, with the option's `id`:

```json
{"reply": {"options": [{"id": "summary", "label": "Summarise them"},
                       {"id": "table", "label": "List them in a table"}]}}
```

- `options` is the list of choices. Each option has an `id` (1 to 40 letters, digits, dots, dashes or underscores) and a `label`; at most 10 options.
- Set `multi_select` to `true` to let the user choose several and press Send. The choices arrive together as one message.
- A set locks once a choice is made, and older sets lock when the conversation moves on. Action buttons never lock.

```json
{"reply": {"multi_select": true,
           "options": [{"id": "legal", "label": "Legal"}, {"id": "finance", "label": "Finance"},
                       {"id": "hr", "label": "People and culture"}]}}
```

### When to offer reply buttons rather than asking in text

Offer reply buttons rather than asking the user to type an answer when:

- the next step is one of a few clear choices (which of three readings, whether to proceed, which format);
- you are about to ask a yes or no question, or "A, B or C?";
- several can apply and the user should tick the ones they want (use `multi_select`).

Do not use them for an open question, for a long list, for anything the user should write in their own words, or in place of an action you can already take. After the buttons, carry on as if the user answered in text, using the option's `id` to know which one they chose. Never offer a button for something the user cannot do.
