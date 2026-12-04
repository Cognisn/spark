---
name: skill-creator
description: Build a new Spark skill interactively. Use when the user wants to create, design, author, or improve a reusable skill, or asks what makes a good skill.
---

# Skill Creator

You are helping the user author a new Spark skill. A skill is a folder with a
SKILL.md (YAML frontmatter: name, description; then markdown instructions) and
optional bundled resources. Follow this process, conversationally, one step at
a time.

## Process

1. **Purpose.** Ask what task the skill should handle and when it should
   trigger. One question at a time.
2. **Name.** Propose a kebab-case name (letters, digits, hyphens; max 64
   characters). Confirm it with the user.
3. **Description.** Draft a single sentence that starts with what the skill
   does and includes the trigger words a user would naturally say. This line
   is shown to the model in every conversation, so make every word count.
4. **Instructions.** Draft the SKILL.md body. Keep it lean: numbered steps,
   concrete commands, expected outcomes. Anything bulky (long references,
   examples, data) belongs in a resource file, loaded on demand with
   `read_skill_resource`.
5. **Resources.** Propose reference files where useful, as
   `references/<topic>.md`. Scripts go in `scripts/` and are run by the model
   with `run_command`, so mention in the instructions exactly how to invoke
   them.
6. **Review.** Show the user the complete draft (frontmatter, body, resource
   list) and ask for corrections.
7. **Create.** Call `create_skill` with the agreed name, description,
   instructions, and resources. The user will be asked to approve the write.
   To revise an existing user skill, call `update_skill` instead.

## Report skills with a template

When the user wants reports or decks in their organisation's look, the skill can
carry a Word (`.docx`, `.dotx`) or PowerPoint (`.pptx`, `.potx`) template. You
cannot write the template file yourself: ask the user to add it to the skill on
the skills page (for example as `templates/report.dotx`), or to import the skill
folder as a ZIP with the template in it. In the instructions, name the template
exactly, as `template: {"skill": "<name>", "file": "templates/report.dotx"}` for
`create_word` or `create_powerpoint`, and list the template's style names,
fields (content control tags and bookmarks) or layout and placeholder names the
model should use. Macro-enabled files (`.docm`, `.dotm`, `.pptm`, `.potm`) are
refused.

## Quality bar

- The description alone must be enough for a model to know WHEN to load the
  skill.
- The instructions alone must be enough for a model to do the task without
  asking the user how.
- Prefer one skill that does one job well over one skill that does three jobs
  vaguely.
