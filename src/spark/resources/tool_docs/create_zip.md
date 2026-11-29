# create_zip

Create a ZIP archive, with folders, for the user to download.

## Purpose

Bundles things the user has or asked for into one archive: their files and attachments, files of this conversation, resources the conversation inherits from its project, documents linked by their MCP servers (such as a knowledge base), public web pages and files, and text you write. The archive is kept in the user's files as a file of the conversation, and the chat page shows a card with a download that every member of the conversation can open.

## Parameters

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| title | string | Yes | A short, specific title for the archive (no file extension). It names the archive in the conversation |
| name | string | No | The archive's file name. Default: the title, with `.zip` added |
| entries | array | Yes | The archive's entries, 1 to 100 |

Each entry has a `path` inside the archive and exactly one source:

| Field | Type | Description |
|-------|------|-------------|
| path | string | Relative, with `/` between folders, for example `reports/2026/summary.md`. End it with `/` (and give no source) for an empty folder |
| file_id | integer | One of the user's files, a file of this conversation, or a project resource, by its id from `list_my_files` |
| link | string | A document link one of the user's MCP servers returned, exactly as it was returned |
| url | string | A public web address, http or https |
| text | string | Text to store as the file, in UTF-8 |

## Rules and Limits

- Paths: at most 240 characters; no `.` or `..` parts, no leading `/`, no drive letter, colon or backslash, no control characters, no name that starts or ends with a space or ends with a dot. Each path once only (letter case aside), and never both a file and a folder of the same name. A path problem refuses the whole archive before anything is fetched: fix the paths and call again.
- Links are fetched only from the hosts of the MCP servers the user is connected to. Web addresses are fetched only from public addresses, never with a user name or password in them, and a redirect to another host is not followed. In server mode a web address also needs the web tools.
- Each entry, and all entries together, must fit within the attachment limit. Each fetch has 30 seconds, and all fetches for one archive 120 seconds.
- A source that cannot be read is left out and named in the answer with the reason; the rest of the archive is still made. When no file is left, no archive is made.
- The archive counts towards the user's storage quota.

## Return Value

A line naming the archive, its file name and size, and its file id; one line per entry with its size (or `folder`); a `Left out:` list with each source that could not be used and why; then, in a conversation, a line beginning `[spark-preview]` that the chat page draws as the archive's download card.

## Examples

### A research pack with folders
```json
{
  "title": "Supplier research pack",
  "entries": [
    {"path": "notes/summary.md", "text": "# Summary\n\nThe three suppliers compared."},
    {"path": "sources/brief.pdf", "file_id": 12},
    {"path": "sources/kb/policy.pdf", "link": "https://kb.example.org/document-links/v1/abc123"},
    {"path": "sources/web/pricing.html", "url": "https://www.example.com/pricing"},
    {"path": "drafts/"}
  ]
}
```

## Best Practices

- Find file ids with `list_my_files` first; do not guess them.
- Pass links exactly as the MCP server returned them. Do not build links or change their host.
- Tell the user what was left out and why, from the answer, rather than retrying the same source.
- Use `create_word`, `create_pdf` and the other create tools first when the user wants a new document inside the archive, then add it by its file id.

## Related Tools

- `list_my_files` - Find a file's id
- `show_document` - Show one document in the preview pane
- `list_archive` - List an archive's contents
