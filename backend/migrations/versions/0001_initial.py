"""Initial comment hub schema."""

import sqlite3
from pathlib import Path

from alembic import op

revision = "0001"
down_revision = None


def upgrade() -> None:
    # executescript would implicitly commit before running the DDL.
    statement = ""
    for line in Path(__file__).with_suffix(".sql").read_text(encoding="utf-8").splitlines(True):
        statement += line
        if sqlite3.complete_statement(statement):
            op.get_bind().exec_driver_sql(statement)
            statement = ""
    if statement.strip():
        raise ValueError("Incomplete migration SQL")


def downgrade() -> None:
    for table in (
        "audit_log",
        "alerts",
        "settings",
        "printers",
        "job_actions",
        "jobs",
        "comments_fts",
        "comments",
        "capture_sessions",
        "streams",
    ):
        op.drop_table(table)
