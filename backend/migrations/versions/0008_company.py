"""See migrations/sql/0008_company.sql."""

from pathlib import Path

from alembic import op

revision, down_revision = "0008_company", "0007_everyday_use"


def upgrade() -> None:
    sql = (Path(__file__).parents[1] / "sql" / f"{revision}.sql").read_text()
    op.get_bind().connection.cursor().execute(sql)  # as written: no parameter handling


def downgrade() -> None:
    raise NotImplementedError("write a new migration that puts things back")
