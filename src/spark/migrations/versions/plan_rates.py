"""Managed Bedrock plans: the last good rate documents, the monthly lock and refresh state.

Revision ID: plan_rates
Revises: mcp_user_tokens

* ``plan_documents``: the last good copy of each plan document Cognisn keeps in
  Secrets Manager (MP7): ``kind`` is ``rates`` (the shared rate document) or
  ``client`` (this instance's client document); ``slot`` is ``current`` (in force)
  or ``pending`` (an effective date still to come). The document JSON, the Secrets
  Manager version id and its SHA-256 are kept, never logged.
* ``plan_month_locks``: the rates, plan amount and currency in force at the start
  of each plan month (the calendar month in Australia/Sydney, ``YYYY-MM``), written
  once per client and month. Amounts and rates are decimal text.
* ``plan_state``: small named values (the refresh-soon flag, the last read and the
  last failure reported).
* ``plan_reports``: what has been reported on a day (a missing price, once a day).

None of these is per user: they describe the instance's managed connection. Times
are ISO 8601 text in UTC. The downgrade drops all four tables.
"""

from __future__ import annotations

from alembic import op

revision = "plan_rates"
down_revision = "mcp_user_tokens"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE plan_documents (
            kind TEXT NOT NULL CHECK (kind IN ('rates', 'client')),
            slot TEXT NOT NULL CHECK (slot IN ('current', 'pending')),
            client_id TEXT NOT NULL,
            document TEXT NOT NULL,
            version_id TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            effective_from TEXT NOT NULL,
            read_at TEXT NOT NULL,
            PRIMARY KEY (kind, slot)
        )""")
    op.execute("""CREATE TABLE plan_month_locks (
            client_id TEXT NOT NULL,
            plan_month TEXT NOT NULL,
            currency TEXT NOT NULL CHECK (currency IN ('AUD', 'USD')),
            plan_amount TEXT NOT NULL,
            rates TEXT NOT NULL,
            rates_version TEXT NOT NULL,
            client_version TEXT NOT NULL,
            locked_at TEXT NOT NULL,
            PRIMARY KEY (client_id, plan_month)
        )""")
    op.execute("""CREATE TABLE plan_state (
            name TEXT PRIMARY KEY,
            value TEXT,
            updated_at TEXT NOT NULL
        )""")
    op.execute("""CREATE TABLE plan_reports (
            report_key TEXT NOT NULL,
            day TEXT NOT NULL,
            reported_at TEXT NOT NULL,
            PRIMARY KEY (report_key, day)
        )""")


def downgrade() -> None:
    op.execute("DROP TABLE plan_reports")
    op.execute("DROP TABLE plan_state")
    op.execute("DROP TABLE plan_month_locks")
    op.execute("DROP TABLE plan_documents")
