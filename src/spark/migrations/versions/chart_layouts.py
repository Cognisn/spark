"""Each user's saved layout of a network chart (CL1 to CL3).

Revision ID: chart_layouts
Revises: canned_prompts

* ``chart_layouts``: one row per user (``user_guid``) and chart (``file_id``, a row of
  ``user_files``): whether the user locked the chart's nodes (``locked``) and each
  node's normalised position (``positions``, JSON text ``{"name": [x, y]}``, checked by
  :mod:`spark.charts.layout`). A member of a shared conversation keeps a row of their
  own; nobody else's row is ever read or written (:mod:`spark.database.chart_layouts`).

A layout goes with its chart (``ON DELETE CASCADE``). Times are ISO 8601 text in UTC.
"""

from __future__ import annotations

from alembic import op

revision = "chart_layouts"
down_revision = "canned_prompts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE chart_layouts (
            user_guid TEXT NOT NULL,
            file_id INTEGER NOT NULL REFERENCES user_files(id) ON DELETE CASCADE,
            locked INTEGER NOT NULL CHECK (locked IN (0, 1)),
            positions TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (user_guid, file_id)
        )""")
    op.execute("CREATE INDEX ix_chart_layouts_file ON chart_layouts (file_id)")


def downgrade() -> None:
    op.execute("DROP INDEX ix_chart_layouts_file")
    op.execute("DROP TABLE chart_layouts")
