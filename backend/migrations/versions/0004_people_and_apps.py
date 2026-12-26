"""See migrations/sql/0004_people_and_apps.sql."""

from pathlib import Path

from alembic import op

revision, down_revision = "0004_people_and_apps", "0003_edge_cases"


def upgrade() -> None:
    sql = (Path(__file__).parents[1] / "sql" / f"{revision}.sql").read_text()
    op.get_bind().connection.cursor().execute(sql)  # as written: no parameter handling


def downgrade() -> None:
    raise NotImplementedError("write a new migration that puts things back")
