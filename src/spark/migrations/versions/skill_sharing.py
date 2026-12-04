"""Skills owned by one user, their files and their shares (SC6 to SC9).

Revision ID: skill_sharing
Revises: plan_alerts_requests

* ``user_skills``: a skill one user owns (server mode). ``name`` is unique per owner;
  ``revision`` goes up whenever the skill's content changes, so each process can keep a
  materialised copy keyed by id and revision.
* ``user_skill_files``: the skill's files, ``SKILL.md`` included, by relative path.
  ``content`` is binary (BLOB, BYTEA), so a skill may carry a document template.
* ``skill_shares``: who else a skill is shared with: ``grantee`` is a user guid, or
  ``*`` for every user of the instance, and ``role`` is ``reader`` (see, use, download)
  or ``modifier`` (also edit). The owner has no row.

Files and shares go with their skill (``ON DELETE CASCADE``). Times are ISO 8601 text
in UTC. The enable switches stay in ``skills`` and ``conversation_skills``, by name.
"""

from __future__ import annotations

from alembic import op

revision = "skill_sharing"
down_revision = "plan_alerts_requests"
branch_labels = None
depends_on = None


def upgrade() -> None:
    postgres = op.get_bind().dialect.name == "postgresql"
    auto = "SERIAL PRIMARY KEY" if postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"
    blob = "BYTEA" if postgres else "BLOB"
    op.execute(f"""CREATE TABLE user_skills (
            id {auto},
            owner_guid TEXT NOT NULL,
            name TEXT NOT NULL,
            description TEXT NOT NULL,
            version TEXT,
            revision INTEGER NOT NULL DEFAULT 1,
            total_bytes INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (owner_guid, name)
        )""")
    op.execute(f"""CREATE TABLE user_skill_files (
            skill_id INTEGER NOT NULL REFERENCES user_skills(id) ON DELETE CASCADE,
            path TEXT NOT NULL,
            content {blob} NOT NULL,
            size INTEGER NOT NULL,
            PRIMARY KEY (skill_id, path)
        )""")
    op.execute("""CREATE TABLE skill_shares (
            skill_id INTEGER NOT NULL REFERENCES user_skills(id) ON DELETE CASCADE,
            grantee TEXT NOT NULL,
            role TEXT NOT NULL CHECK (role IN ('reader', 'modifier')),
            shared_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (skill_id, grantee)
        )""")
    op.execute("CREATE INDEX ix_skill_shares_grantee ON skill_shares (grantee)")


def downgrade() -> None:
    op.execute("DROP INDEX ix_skill_shares_grantee")
    op.execute("DROP TABLE skill_shares")
    op.execute("DROP TABLE user_skill_files")
    op.execute("DROP TABLE user_skills")
