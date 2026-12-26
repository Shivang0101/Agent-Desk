"""See migrations/sql/0003_edge_cases.sql."""

from pathlib import Path

from alembic import op

revision, down_revision = "0003_edge_cases", "0002_security"


def upgrade() -> None:
    sql = (Path(__file__).parents[1] / "sql" / f"{revision}.sql").read_text()
    op.get_bind().connection.cursor().execute(sql)  # as written: no parameter handling


def downgrade() -> None:
    raise NotImplementedError("write a new migration that puts things back")
