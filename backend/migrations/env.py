"""Alembic: runs the numbered SQL files in migrations/sql as the owner of the tables."""

from alembic import context
from sqlalchemy import create_engine

from app.cli import owner_url

connection = context.config.attributes.get("connection")
if connection is None:
    url, args = owner_url()
    with create_engine(url, connect_args=args).connect() as connection:
        context.configure(connection=connection, transaction_per_migration=True)
        with context.begin_transaction():
            context.run_migrations()
else:
    context.configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()
