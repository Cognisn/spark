"""Buttons in replies: saved button sets, their buttons, clicks, confirmations and the
documents open buttons keep (TB6 to TB13).

Revision ID: action_buttons
Revises: project_cards

* ``button_sets``: one ``add_buttons`` call, kept under an unguessable ``id`` in its
  conversation, with the turn's sender (``user_guid``), the message that carries it
  (``message_id``, once the turn stores it), the newest message when it was made
  (``after_message_id``: a later message from a person locks its reply set), and the
  reply set (``reply``, JSON) with what was chosen, by whom and when.
* ``buttons``: the action buttons of a set, each under its own unguessable ``id``, with
  its kind, label, tool, class at creation and the saved calls (``spec``, JSON). The
  page holds only the ids; the calls never leave the server.
* ``button_clicks``: every click and reply choice, with what it did (``summary``, JSON)
  and the user message whose turn noted it to the model (``noted_message_id``, TB13).
* ``button_confirmations``: a bulk write's pending confirmation, single use, bound to
  its button and user, until ``expires_at``.
* ``button_documents``: the document an open button fetched for a person, reused while
  the link its call returns is unchanged (TB12).

A deleted conversation takes all of them. Times are ISO 8601 text in UTC, so both
engines compare them the same way. The downgrade drops the tables.
"""

from __future__ import annotations

from alembic import op

revision = "action_buttons"
down_revision = "project_cards"
branch_labels = None
depends_on = None

_KINDS = "'action', 'toggle', 'open'"
_CLASSES = "'read', 'write', 'destructive'"


def upgrade() -> None:
    auto = (
        "SERIAL PRIMARY KEY"
        if op.get_bind().dialect.name == "postgresql"
        else "INTEGER PRIMARY KEY AUTOINCREMENT"
    )
    op.execute("""CREATE TABLE button_sets (
            id TEXT PRIMARY KEY,
            conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            user_guid TEXT NOT NULL,
            message_id INTEGER,
            after_message_id INTEGER NOT NULL DEFAULT 0,
            reply TEXT,
            chosen TEXT,
            chosen_by TEXT,
            chosen_at TEXT,
            created_at TEXT NOT NULL
        )""")
    op.execute("CREATE INDEX idx_button_sets_conversation ON button_sets(conversation_id)")
    op.execute(f"""CREATE TABLE buttons (
            id TEXT PRIMARY KEY,
            set_id TEXT NOT NULL REFERENCES button_sets(id) ON DELETE CASCADE,
            conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            position INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ({_KINDS})),
            label TEXT NOT NULL,
            tool TEXT NOT NULL,
            tool_class TEXT NOT NULL CHECK (tool_class IN ({_CLASSES})),
            spec TEXT NOT NULL,
            created_at TEXT NOT NULL
        )""")
    op.execute("CREATE INDEX idx_buttons_set ON buttons(set_id, position)")
    op.execute(f"""CREATE TABLE button_clicks (
            id {auto},
            conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            button_id TEXT,
            set_id TEXT,
            user_guid TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ({_KINDS}, 'reply')),
            tool TEXT,
            outcome TEXT NOT NULL CHECK (outcome IN ('done', 'failed', 'refused')),
            summary TEXT NOT NULL,
            noted_message_id INTEGER,
            created_at TEXT NOT NULL
        )""")
    op.execute(
        "CREATE INDEX idx_button_clicks_note ON button_clicks(conversation_id, noted_message_id)"
    )
    op.execute("""CREATE TABLE button_confirmations (
            id TEXT PRIMARY KEY,
            button_id TEXT NOT NULL REFERENCES buttons(id) ON DELETE CASCADE,
            conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            user_guid TEXT NOT NULL,
            count INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used_at TEXT
        )""")
    op.execute("""CREATE TABLE button_documents (
            button_id TEXT NOT NULL REFERENCES buttons(id) ON DELETE CASCADE,
            user_guid TEXT NOT NULL,
            conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            link TEXT NOT NULL,
            file_id INTEGER NOT NULL,
            card TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (button_id, user_guid)
        )""")


def downgrade() -> None:
    op.execute("DROP TABLE button_documents")
    op.execute("DROP TABLE button_confirmations")
    op.execute("DROP INDEX idx_button_clicks_note")
    op.execute("DROP TABLE button_clicks")
    op.execute("DROP INDEX idx_buttons_set")
    op.execute("DROP TABLE buttons")
    op.execute("DROP INDEX idx_button_sets_conversation")
    op.execute("DROP TABLE button_sets")
