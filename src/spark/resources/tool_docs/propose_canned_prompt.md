# propose_canned_prompt

Propose a canned prompt to the user, who edits it and decides whether to save it.

## Purpose

Shows the user a card with a canned prompt's title, folder and instructions, all editable, with Save and Dismiss. Spark checks the draft against the canned prompt limits and the user's own folders and writes nothing: Save on the card saves the prompt to the user's My Canned Prompts, as if they had made it on the Canned prompts page, and Dismiss closes the card. You are not told what the user chose; never say the prompt was saved.

Use it when the user asks for a canned prompt ("save this as a canned prompt"), and, at most once per conversation, when you notice they keep typing substantially the same request. An unprompted suggestion is refused when the user has turned canned prompt suggestions off, and after a proposal has already been shown in the conversation.

## Parameters

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| title | string | Yes | A short, specific title (at most 200 characters) |
| instructions | string | Yes | The reusable prompt text, as the user's request to an assistant (at most 20,000 characters) |
| folder | string | No | One of the user's own folders by name or path (`Work/Reports`), or one new folder name for the top level (at most 100 characters) |
| requested_by_user | boolean | Yes | True only when the user's own message in this turn asks for a canned prompt; Spark checks that message |

## Return Value

A line beginning `[spark-canned-prompt]` that the chat page draws as the card, then a sentence saying the card is shown and nothing has been saved. When nothing is proposed, the reason (a limit, the user's message did not ask, suggestions are off, or this conversation has already had a proposal).

## Examples

```json
{"title": "Weekly summary", "instructions": "Summarise the notes I paste as a list of decisions made and open questions, with an owner for each.", "folder": "Reports", "requested_by_user": false}
```

## Best Practices

- Call `list_canned_prompts` first: if a prompt already does the job, point the user to it instead.
- Write instructions that work next time: no one-off details, names, dates, secrets or personal data from this conversation.

## Common Pitfalls

- Setting `requested_by_user` to true when the user did not ask: Spark refuses.
- Suggesting again after the user dismissed a card: Spark refuses, and it would be unwelcome.

## Related Tools

- `list_canned_prompts` - What the user already has
- `recent_user_prompts` - The user's own recent requests
