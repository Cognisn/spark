"""The managed connection flag and the plan ledger (MP9, MP14).

Revision ID: managed_connection
Revises: plan_rates

* ``connections.managed``: 1 for the Cognisn-managed Amazon Bedrock connection,
  which ``spark bootstrap`` alone sets (``bootstrap.bedrock.managed``). Its settings
  and residency are the deployment's and it cannot be deleted; every other
  connection is 0.
* ``plan_usage``: one row per model call on the managed connection, in the plan's
  currency, written with the call's usage row. ``call_id`` (conduit's id for the
  call) is unique, so a call is never counted twice. ``plan_month`` is the calendar
  month in Australia/Sydney (``YYYY-MM``). Amounts are whole micro-units
  (millionths) of the plan currency and of US dollars. A call made while the plan
  documents could not be read is ``unpriced`` (no currency or amounts) and is priced
  later from its token counts.

The ledger is instance-wide (the plan belongs to the client), never per user.
Times are ISO 8601 text in UTC. The downgrade drops the table and the column.
"""

from __future__ import annotations

from alembic import op

revision = "managed_connection"
down_revision = "plan_rates"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE connections ADD COLUMN managed INTEGER NOT NULL DEFAULT 0")
    op.execute("""CREATE TABLE plan_usage (
            call_id TEXT PRIMARY KEY,
            client_id TEXT NOT NULL,
            plan_month TEXT NOT NULL,
            connection_id TEXT NOT NULL,
            model_id TEXT NOT NULL,
            region TEXT NOT NULL,
            input_tokens BIGINT NOT NULL,
            output_tokens BIGINT NOT NULL,
            cache_read_tokens BIGINT NOT NULL,
            cache_write_tokens BIGINT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('priced', 'unpriced')),
            currency TEXT CHECK (currency IN ('AUD', 'USD')),
            amount_micro BIGINT,
            usd_micro BIGINT,
            priced_as TEXT,
            estimated INTEGER NOT NULL DEFAULT 0,
            rates_version TEXT,
            client_version TEXT,
            created_at TEXT NOT NULL,
            priced_at TEXT
        )""")
    op.execute("CREATE INDEX ix_plan_usage_month ON plan_usage (client_id, plan_month)")


def downgrade() -> None:
    op.execute("DROP INDEX ix_plan_usage_month")
    op.execute("DROP TABLE plan_usage")
    op.execute("ALTER TABLE connections DROP COLUMN managed")
