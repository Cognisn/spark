# list_canned_prompts

List the canned prompts the user can see, by title and folder.

## Purpose

Lists the System canned prompts, the user's own (Mine) with their folders, the user's own folder paths and, on a server, the prompts other people have shared with the user. Titles and folders only, never the instructions. Use it before proposing a canned prompt, to avoid a duplicate and to choose a folder, or to point the user to a prompt they already have (the drop-down under the prompt box lists them).

## Parameters

None.

## Return Value

The prompts by section (`System`, `Mine`, `Shared with the user`), each as its id and title with its folder, then `My folders`. When the user has turned canned prompt suggestions off, a closing line says so.

## Examples

```json
{}
```

## Best Practices

- Reuse an existing folder of the user's when one fits.

## Common Pitfalls

- Proposing a prompt the user already has under a slightly different title.

## Related Tools

- `propose_canned_prompt` - Propose a new one on a card
