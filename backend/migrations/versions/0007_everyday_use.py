"""See migrations/sql/0007_everyday_use.sql."""

from pathlib import Path

from alembic import op

revision, down_revision = "0007_everyday_use", "0006_limits_and_line"


def upgrade() -> None:
    sql = (Path(__file__).parents[1] / "sql" / f"{revision}.sql").read_text()
    op.get_bind().connection.cursor().execute(sql)  # as written: no parameter handling


def downgrade() -> None:
    raise NotImplementedError("write a new migration that puts things back")
