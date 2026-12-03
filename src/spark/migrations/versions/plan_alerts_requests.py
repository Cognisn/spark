"""Plan alerts and plan requests (MP10, MP11).

Revision ID: plan_alerts_requests
Revises: managed_connection

* ``plan_alert_sent``: which alert threshold (50, 75, 90 or 100) has been dealt with for
  a connection in a plan month (``YYYY-MM``, Sydney), so each is sent once per month.
  ``state`` is ``sent`` (the alert went, or is being sent), ``covered`` (a higher
  threshold went instead, or the threshold was off) or ``failed`` (it could not be
  sent; ``retry_at`` says when to try again).
* ``plan_requests``: a client administrator's request for a top-up (this plan month) or
  a plan change (from next month). Amounts are decimal text. A connection has at most
  one ``pending`` request (a partial unique index), and ``reference`` is unique.

Both tables describe the instance's one managed plan, not a user's data, so they are
instance-wide like the other plan tables. Times are ISO 8601 text in UTC.
"""

from __future__ import annotations

from alembic import op

revision = "plan_alerts_requests"
down_revision = "managed_connection"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE plan_alert_sent (
            connection_id TEXT NOT NULL,
            plan_month TEXT NOT NULL,
            threshold INTEGER NOT NULL CHECK (threshold IN (50, 75, 90, 100)),
            state TEXT NOT NULL CHECK (state IN ('sent', 'covered', 'failed')),
            sent_at TEXT NOT NULL,
            recipients INTEGER NOT NULL DEFAULT 0,
            retry_at TEXT,
            PRIMARY KEY (connection_id, plan_month, threshold)
        )""")
    op.execute("""CREATE TABLE plan_requests (
            id TEXT PRIMARY KEY,
            connection_id TEXT NOT NULL,
            reference TEXT NOT NULL UNIQUE,
            option_id TEXT NOT NULL,
            option_kind TEXT NOT NULL CHECK (option_kind IN ('plan', 'top_up')),
            option_name TEXT NOT NULL,
            currency TEXT NOT NULL CHECK (currency IN ('AUD', 'USD')),
            option_amount TEXT NOT NULL,
            plan_month TEXT NOT NULL,
            effective_month TEXT NOT NULL,
            total_at_request TEXT NOT NULL,
            requested_by TEXT NOT NULL,
            state TEXT NOT NULL CHECK (state IN ('pending', 'applied', 'cancelled', 'expired')),
            created_at TEXT NOT NULL,
            resolved_at TEXT
        )""")
    op.execute(
        "CREATE UNIQUE INDEX ux_plan_requests_pending ON plan_requests (connection_id) "
        "WHERE state = 'pending'"
    )
    op.execute("CREATE INDEX ix_plan_requests_created ON plan_requests (connection_id, created_at)")


def downgrade() -> None:
    op.execute("DROP INDEX ix_plan_requests_created")
    op.execute("DROP INDEX ux_plan_requests_pending")
    op.execute("DROP TABLE plan_requests")
    op.execute("DROP TABLE plan_alert_sent")
