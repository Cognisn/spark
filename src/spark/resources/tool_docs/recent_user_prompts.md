# recent_user_prompts

Short excerpts of the messages the user wrote themselves over the last days.

## Purpose

Returns the user's own messages from their conversations, newest first, each cut to 200 characters on one line, to notice a request or process they keep repeating and could keep as a canned prompt. Only the user's own words: never your messages, other people's messages in a shared conversation, or tool results. Withheld while the user has turned canned prompt suggestions off.

## Parameters

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| days | integer | No | How many days back (default 30, at most 90) |
| limit | integer | No | How many excerpts at most (default 50, at most 100) |

## Return Value

One line per message: the date, the conversation id and the excerpt. When suggestions are off, an error saying so and nothing else.

## Examples

```json
{"days": 14, "limit": 30}
```

## Best Practices

- Look for substantially the same request several times, not a shared topic.
- Never quote the excerpts back at length; use them only to decide whether to suggest.

## Common Pitfalls

- Suggesting from one or two similar messages: wait for a clear pattern.

## Related Tools

- `propose_canned_prompt` - Suggest the repeated request as a canned prompt
