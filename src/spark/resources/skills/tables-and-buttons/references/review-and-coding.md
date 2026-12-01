# A document review and coding table

The user wants to work through a set of documents and code each one: open it, then mark it Relevant or Privileged. The result is one table where every row has its own Open button and a toggle per code, and buttons that tag several rows at once. The tools below are KVASIR's (a knowledge base reached through MCP); the same shape suits any knowledge base with a read tool for tags, a write tool for tags and a read tool that returns a document link.

## Steps

1. Search for the documents with the knowledge base's search tool. Keep the result: you will fill the table from it. Ask for no more rows than the user can review (a table with buttons holds at most 500).
2. Make the table in a later step with `create_table`, filled from the search result with `tool_result`. Take the document id from the result into a `hidden` column, show the title and the tags, and add one `buttons` column.
3. In the buttons column give an `open` button (Open PDF) and one `list` toggle per code. Use `{"$column": "Document id"}` wherever a call takes the document id.
4. Name the shown tags column in `tags_column`, so the table shows each document's tags as they are now and refreshes them after each click. Set `export` to `state` if the user will want the codes in a download.
5. Add `table_buttons` for the bulk step, such as Tag as reviewed. The `targets` argument takes the id column.
6. Tell the user what they can do, in a sentence or two: open a document, switch a code on or off, or tick rows and use a bulk button. Do not describe the buttons as pressed.
7. On the next turn you are told what was clicked. Report on it only if asked or if it matters.

## The definition

```json
{
  "title": "Supplier documents for review",
  "definition": {
    "columns": [
      {"name": "Title", "type": "text"},
      {"name": "Sent", "type": "date"},
      {"name": "Tags", "type": "tags"},
      {"name": "Document id", "type": "text", "hidden": true},
      {"name": "Code", "type": "buttons", "export": "state", "tags_column": "Tags", "buttons": [
        {"kind": "open", "label": "Open PDF",
         "call": {"tool": "get_document_binary",
                  "arguments": {"document_id": {"$column": "Document id"}, "format": "pdf"}},
         "link_path": ["url"]},
        {"kind": "toggle", "label": "Relevant",
         "list": {"read": {"tool": "get_document_tags",
                           "arguments": {"document_id": {"$column": "Document id"}}},
                  "path": ["tags"], "value": "relevant",
                  "write": {"tool": "update_document_tags",
                            "arguments": {"document_id": {"$column": "Document id"}},
                            "list_argument": "tags"}}},
        {"kind": "toggle", "label": "Privileged",
         "list": {"read": {"tool": "get_document_tags",
                           "arguments": {"document_id": {"$column": "Document id"}}},
                  "path": ["tags"], "value": "privileged",
                  "write": {"tool": "update_document_tags",
                            "arguments": {"document_id": {"$column": "Document id"}},
                            "list_argument": "tags"}}}
      ]}
    ],
    "tool_result": {
      "tool": "search_documents",
      "items": "results",
      "fields": {"Title": "title", "Sent": "metadata.date", "Tags": "tags",
                 "Document id": "document_id"}
    },
    "table_buttons": [
      {"kind": "action", "label": "Tag as reviewed",
       "call": {"tool": "update_document_tags",
                "arguments": {"document_ids": {"$column": "Document id"}, "tags": ["reviewed"]}},
       "targets": "document_ids",
       "scopes": ["selected", "view", "all"]}
    ]
  },
  "caption": "Open each document, then code it. Tick rows to tag several at once."
}
```

## Why it is built this way

- The id is hidden so the table stays readable, and SPARK still uses it for every button. A hidden id appears only in a button's hover text.
- The toggles are `list` toggles because KVASIR's tag write replaces the whole list. The `list_argument` (`tags`) is filled by SPARK with the list it just read, plus or minus the one code, so tags set by anyone else survive.
- The Open button reads a document link and opens it in the preview pane, where it is kept for later clicks.
- A bulk button over more than one row asks the user to confirm the count ("This changes 12 items") before anything changes. It acts on at most 500 rows at once.
- Each person clicks as themselves. A Read-only member sees the toggles' states and can open documents, but the write buttons are disabled with the reason.
- Toggle states are read for the rows on screen only, so a long table stays quick.

## If SPARK refuses

| Refusal says | Do |
|---|---|
| A tool is destructive or not classed | Tell the user an administrator must class the tag tools (read for the tag read, write for the tag update). Offer the table without buttons meanwhile |
| An argument does not fit the tool | Check the tool's input schema and the column name in `$column` |
| A path matches nothing | Read the fields it lists from the first item, and fix the `fields` mapping |
| More than 500 rows | Ask the search for fewer, or filter first |

Then make the table again with the fix. Never tell the user the buttons exist before the table has been drawn.

## A lighter variant

When the user only wants to open documents, drop the toggles and the table buttons: one `open` button per row is enough. When they want to choose a code for one document at a time, a single reply set with `multi_select` is enough:

```json
{"reply": {"multi_select": true,
           "options": [{"id": "relevant", "label": "Relevant"},
                       {"id": "privileged", "label": "Privileged"}]}}
```
