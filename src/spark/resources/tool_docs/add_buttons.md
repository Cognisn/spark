# add_buttons

Put buttons under your reply: action buttons that run one saved tool call when the user clicks, and reply buttons that send a chosen option back to you.

## Purpose

Buttons let the user act without typing. Spark keeps every button on its server: the page holds only the button's id, and a click runs exactly the call you bound, as the person who clicks, with their own tools and permissions, with no model step. You learn of the clicks at the start of the next turn, in a note Spark writes from its own log. A reply choice comes back to you as the user's message, and the note gives its option id.

There are four kinds:

- **action**: one exact tool call. Use `targets` to name the argument that lists the items the call acts on (for example `document_ids`); a write that acts on more than one item asks the user to confirm the count first.
- **toggle**: shows whether something is on and turns it on or off. Either give `on`, `off` and `state` (a read call, the `path` into its JSON result and the `value` that means on), or a `list` toggle for a write that replaces a whole list, such as a document's tags: the `read` call, `path`, `value`, and a `write` call whose `list_argument` Spark fills with the list it reads immediately before writing, with the one value added or removed.
- **open**: a read call whose JSON result holds a document link at `link_path`; Spark opens the document in the preview pane and keeps it for later clicks. Give `job` when the call may return a rendition job instead of a link: where the job id is (`id_path`), the `status` call that takes it as `id_argument`, where its state is (`state_path`), the `ready` value (and `failed`), and where the link is (`link_path`).
- **reply** (`reply.options`): each option has an `id` and a `label`; the user's choice is sent as their message. Set `multi_select` to let them choose several and press Send. Once a choice is made the set locks, and older sets lock when the conversation moves on. Action buttons never lock.

Only read and write tools can be bound. Destructive tools (delete, send, publish, share, run code) never can, and an MCP tool whose server gives no hints counts as destructive until an administrator classes it. A call to a tool the user does not have, a destructive or switched-off tool, or arguments that do not fit the tool's input schema are refused, and nothing is added.

## Parameters

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| buttons | array | One of buttons or reply | Up to 12 action buttons |
| reply | object | One of buttons or reply | Reply options sent back to you as the user's message |

Each button:

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| kind | string | Yes | action, toggle or open |
| label | string | Yes | Plain text, at most 40 characters |
| call | object | action, open | `{"tool": ..., "arguments": {...}}`: one exact call |
| targets | string | No | action: the argument listing the items the call acts on |
| on | object | toggle | The call that turns it on |
| off | object | toggle | The call that turns it off |
| state | object | toggle | `{"call": ..., "path": [...], "value": ...}`: how to read whether it is on |
| list | object | list toggle | `{"read": ..., "path": [...], "value": ..., "write": {"tool", "arguments", "list_argument"}}` |
| link_path | array | open | Keys and list positions to the document link in the call's result |
| job | object | No | open: `{"id_path", "status": {"tool", "arguments", "id_argument"}, "state_path", "ready", "failed", "link_path"}` |

The reply set:

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| options | array | Yes | Up to 10 options, each `{"id": ..., "label": ...}`; ids are 1 to 40 letters, digits, dots, dashes or underscores |
| multi_select | boolean | No | Let the user choose several, then Send |

A path is a list of 1 to 8 keys (text) or list positions (whole numbers) into the call's JSON result. A value is text (at most 200 characters), a number, or true or false.

## Return Value

A line beginning `[spark-buttons]` that the chat page draws the set from (it holds only the set's id), then a sentence naming what the user sees. When the set is refused, the reason, so you can change it (for example that a tool is classed destructive, or that an argument does not fit).

## Examples

### Tag toggles and an open button for a knowledge base document
```json
{"buttons": [
  {"kind": "toggle", "label": "Relevant",
   "list": {"read": {"tool": "get_document_tags", "arguments": {"document_id": "doc-1"}},
            "path": ["tags"], "value": "relevant",
            "write": {"tool": "update_document_tags", "arguments": {"document_id": "doc-1"},
                      "list_argument": "tags"}}},
  {"kind": "open", "label": "Open as PDF",
   "call": {"tool": "get_document_binary", "arguments": {"document_id": "doc-1", "format": "pdf"}},
   "link_path": ["url"]}
]}
```

### A bulk action that confirms its count
```json
{"buttons": [{"kind": "action", "label": "Tag all 12 reviewed",
  "call": {"tool": "update_document_tags",
           "arguments": {"document_ids": ["doc-1", "doc-2"], "tags": ["reviewed"]}},
  "targets": "document_ids"}]}
```

### Reply buttons
```json
{"reply": {"options": [{"id": "summary", "label": "Summarise them"},
                       {"id": "table", "label": "List them in a table"}]}}
```

## Best Practices

- Offer reply buttons when the user's next step is one of a few clear answers, rather than asking them to type one.
- Bind the exact ids a tool returned; never retype or guess them.
- Keep labels short and say what happens ("Tag Relevant", "Open as PDF").
- A tag toggle on a server that replaces the whole tag set should be a `list` toggle, so the tags another person set in the meantime are kept.
- Do not describe a button as having run: you hear about clicks on the next turn.
