"""MCP sign-in for each user: their OAuth tokens, encrypted, and the pending sign-ins.

Revision ID: mcp_user_tokens
Revises: action_buttons

* ``mcp_user_tokens``: one person's OAuth token set for one MCP server whose sign-in
  mode is ``per_user`` (server mode). The token set is sealed with AES-256-GCM
  (:mod:`spark.mcp_integration.token_crypto`): ``key_id`` names the data key in the
  secrets store, ``nonce`` and ``ciphertext`` are base64, and the server and user are
  bound into the seal, so a row moved to another user or server does not open.
  ``version`` grows with every write (compare-and-swap); ``refresh_lease_until`` and
  ``refresh_lease_holder`` let one process at a time refresh the tokens; ``expires_at``
  is the access token's expiry, kept plain for the status. One row per server and user.
* ``mcp_sign_ins``: a per-user sign-in waiting for its callback, so a callback that
  reaches another web replica can be handed to the one holding the sign-in. Keyed by
  the SHA-256 of the binding cookie's nonce; holds no token, code or verifier. The
  replica that holds it records the outcome there for the callback's replica.

Times are ISO 8601 text in UTC, so both engines compare them the same way. The
downgrade drops both tables.
"""

from __future__ import annotations

from alembic import op

revision = "mcp_user_tokens"
down_revision = "action_buttons"
branch_labels = None
depends_on = None


def upgrade() -> None:
    auto = (
        "SERIAL PRIMARY KEY"
        if op.get_bind().dialect.name == "postgresql"
        else "INTEGER PRIMARY KEY AUTOINCREMENT"
    )
    op.execute(f"""CREATE TABLE mcp_user_tokens (
            id {auto},
            server_name TEXT NOT NULL,
            user_guid TEXT NOT NULL,
            key_id TEXT NOT NULL,
            nonce TEXT NOT NULL,
            ciphertext TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1,
            expires_at TEXT,
            refresh_lease_until TEXT,
            refresh_lease_holder TEXT,
            created_at TEXT NOT NULL,
            refreshed_at TEXT NOT NULL,
            last_used_at TEXT,
            UNIQUE (server_name, user_guid)
        )""")
    op.execute("CREATE INDEX idx_mcp_user_tokens_user ON mcp_user_tokens(user_guid)")
    op.execute("""CREATE TABLE mcp_sign_ins (
            binding TEXT PRIMARY KEY,
            server_name TEXT NOT NULL,
            user_guid TEXT NOT NULL,
            replica TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            outcome TEXT CHECK (outcome IS NULL OR outcome IN ('signed_in', 'failed')),
            reason TEXT,
            created_at TEXT NOT NULL
        )""")


def downgrade() -> None:
    op.execute("DROP TABLE mcp_sign_ins")
    op.execute("DROP INDEX idx_mcp_user_tokens_user")
    op.execute("DROP TABLE mcp_user_tokens")
