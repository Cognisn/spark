# Canned Prompts

Canned prompts are saved prompts you drop into the prompt box: a **title** and its
**instructions** (the text that goes into the box). You keep them on the **Canned prompts**
page, in the navigation beside Skills, grouped in folders, and share them the way skills
are shared.

## The three sections

- **System**: prompts provided for everyone on the instance. Spark ships three examples in
  a System folder named "Examples" (a summary for a busy reader, a plain English rewrite and
  a list of action items). Everyone can see and use them; only an administrator (the
  `spark.canned_prompts.system` permission) creates, edits, moves or deletes System prompts
  and folders.
- **My Canned Prompts**: your own prompts and folders. Nobody else sees them unless you
  share a prompt.
- **Shared** (server only): prompts other people have shared with you, grouped by their
  owner, with your role. The owner's folders stay theirs: you see the prompt, not where the
  owner keeps it.

In personal mode there is no Shared section and nothing is shared. The one local user holds
every permission, so manages System as well as My Canned Prompts.

## Limits

- A title is at most 200 characters; instructions at most 20,000 characters.
- A folder name is at most 100 characters, and folders in the same place have different
  names (ignoring case).
- Folders nest at most three levels deep.

## Folders

Create a folder at the top of a section or inside another folder, rename it, or move it
(with everything in it) to another folder of the same section or to the top level. A folder
never moves inside itself.

Deleting an empty folder asks for a confirmation. Deleting a folder that holds prompts or
folders asks what to do with them: **move them up a level** (to the folder's parent, or the
top level) and delete the folder, or **delete everything** in it.

## Sharing and transfer (server)

Sharing follows the skills page: from My Canned Prompts, share a prompt with everyone on the
instance or with named people, as

- **Read-only**: see and use the prompt;
- **Modifier**: also change its title and instructions.

Only the owner moves, deletes, shares, changes or removes a share, or transfers a prompt.
Transferring gives the prompt to another active user: it goes to the top level of their My
Canned Prompts, and you keep access as a modifier (the new owner may remove it). System
prompts are already everyone's: they are never shared or transferred.

Creating, editing, deleting, sharing, changing a share, removing a share and transferring a
prompt are recorded in the audit trail (`spark.canned_prompt.created`, `edited`, `deleted`,
`shared`, `share_changed`, `unshared`, `transferred`), without the title or instructions.

## API

The routes are listed in the [API Reference](api-reference.md#canned-prompts).
