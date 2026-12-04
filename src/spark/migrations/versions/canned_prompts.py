"""Canned prompts, their folders and their shares (SC13, SC14).

Revision ID: canned_prompts
Revises: skill_sharing

* ``canned_prompt_folders``: a folder of one owner (``owner_guid``), or a System folder
  when ``owner_guid`` is NULL. ``parent_id`` nests it inside another folder of the same
  owner (the depth limit is kept by :mod:`spark.database.canned_prompts`).
* ``canned_prompts``: a prompt's ``title`` and ``instructions`` (the text dropped into
  the prompt box), its owner (NULL for a System prompt) and its folder (NULL for the top
  level of its section).
* ``canned_prompt_shares``: who else a prompt is shared with, as for skills (revision
  skill_sharing): ``grantee`` is a user guid, or ``*`` for every user of the instance,
  and ``role`` is ``reader`` or ``modifier``. The owner has no row; System prompts have
  none.

Shares go with their prompt (``ON DELETE CASCADE``); folders and prompts are removed by
the repository, which decides what happens to a folder's contents. Times are ISO 8601
text in UTC. Three shipped examples are added as System prompts in a System folder
"Examples"; an administrator may change or delete them.
"""

from __future__ import annotations

from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "canned_prompts"
down_revision = "skill_sharing"
branch_labels = None
depends_on = None

EXAMPLES_FOLDER = "Examples"

#: The shipped examples: (title, instructions).
EXAMPLES: tuple[tuple[str, str], ...] = (
    (
        "Summarise for a busy reader",
        "Summarise the text below in five bullet points or fewer for a busy reader. Keep "
        "names, figures and dates exactly as written, and end with one line on what needs "
        "to happen next.",
    ),
    (
        "Rewrite in plain English",
        "Rewrite the text below in plain English for a general audience. Use short "
        "sentences, explain any technical term the first time it appears, and keep the "
        "meaning unchanged.",
    ),
    (
        "List the action items",
        "List every action item in the text below as a table with the columns Action, "
        'Owner and Due date. Write "Not stated" where the text does not say.',
    ),
)


def upgrade() -> None:
    bind = op.get_bind()
    postgres = bind.dialect.name == "postgresql"
    auto = "SERIAL PRIMARY KEY" if postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"
    op.execute(f"""CREATE TABLE canned_prompt_folders (
            id {auto},
            owner_guid TEXT,
            parent_id INTEGER REFERENCES canned_prompt_folders(id),
            name TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""")
    op.execute(f"""CREATE TABLE canned_prompts (
            id {auto},
            owner_guid TEXT,
            folder_id INTEGER REFERENCES canned_prompt_folders(id),
            title TEXT NOT NULL,
            instructions TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""")
    op.execute("""CREATE TABLE canned_prompt_shares (
            prompt_id INTEGER NOT NULL REFERENCES canned_prompts(id) ON DELETE CASCADE,
            grantee TEXT NOT NULL,
            role TEXT NOT NULL CHECK (role IN ('reader', 'modifier')),
            shared_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (prompt_id, grantee)
        )""")
    op.execute("CREATE INDEX ix_canned_prompt_folders_owner ON canned_prompt_folders (owner_guid)")
    op.execute("CREATE INDEX ix_canned_prompts_owner ON canned_prompts (owner_guid)")
    op.execute("CREATE INDEX ix_canned_prompts_folder ON canned_prompts (folder_id)")
    op.execute("CREATE INDEX ix_canned_prompt_shares_grantee ON canned_prompt_shares (grantee)")

    now = datetime.now(UTC).replace(tzinfo=None).isoformat(sep=" ")
    folder_id = bind.execute(
        sa.text(
            "INSERT INTO canned_prompt_folders (owner_guid, parent_id, name, created_at,"
            " updated_at) VALUES (NULL, NULL, :name, :now, :now) RETURNING id"
        ),
        {"name": EXAMPLES_FOLDER, "now": now},
    ).scalar_one()
    for title, instructions in EXAMPLES:
        bind.execute(
            sa.text(
                "INSERT INTO canned_prompts (owner_guid, folder_id, title, instructions,"
                " created_at, updated_at) VALUES (NULL, :folder, :title, :text, :now, :now)"
            ),
            {"folder": folder_id, "title": title, "text": instructions, "now": now},
        )


def downgrade() -> None:
    op.execute("DROP INDEX ix_canned_prompt_shares_grantee")
    op.execute("DROP INDEX ix_canned_prompts_folder")
    op.execute("DROP INDEX ix_canned_prompts_owner")
    op.execute("DROP INDEX ix_canned_prompt_folders_owner")
    op.execute("DROP TABLE canned_prompt_shares")
    op.execute("DROP TABLE canned_prompts")
    op.execute("DROP TABLE canned_prompt_folders")
