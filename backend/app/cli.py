"""Commands for setting up and looking after an installation.

python -m app.cli bootstrap-db       create the database roles (runs as the database administrator)
python -m app.cli migrate            bring the tables up to date (runs as app_owner)
python -m app.cli create-workspace   make a workspace and print the first person's invitation
python -m app.cli wait               wait until everything answers, and say what does not
python -m app.cli check-ai           ask each AI model that is set up one tiny question
python -m app.cli score              ask the fixed set of questions, and keep how many were answered rightly (app/score.py)
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import time
from pathlib import Path
from typing import Any

import httpx
import psycopg
import typer
from psycopg import sql
from sqlalchemy.exc import OperationalError, ProgrammingError

from app.settings import Settings

cli = typer.Typer(add_completion=False, no_args_is_help=True, help=__doc__)
SERVICE_ROLES = ("app_api", "app_worker", "app_guard")
NEWER = 3  # exit code of `migrate`; server/desk.sh knows it


def _connect(st: Settings, user: str, password: str | None) -> dict[str, Any]:
    args: dict[str, Any] = {
        "host": st.db_host,
        "port": st.db_port,
        "dbname": st.db_name,
        "user": user,
        "password": password,
    }
    if st.db_ca_file:
        args |= {"sslmode": "verify-full", "sslrootcert": st.db_ca_file}
    return args


def owner_url() -> tuple[str, dict[str, Any]]:
    """How migrations connect: as app_owner, with a password on a laptop and an IAM token on AWS."""
    from app.db import RdsToken

    st = Settings(db_user="app_owner")
    password = (
        RdsToken(st)() if st.db_auth == "iam" else (st.db_password.get_secret_value() if st.db_password else None)
    )
    return "postgresql+psycopg://", {k: v for k, v in _connect(st, "app_owner", password).items() if v is not None}


@cli.command()
def bootstrap_db() -> None:
    """Create the roles and the vector extension. Safe to run again. Needs DB_ADMIN_USER and DB_ADMIN_PASSWORD;
    with DB_AUTH=password also one password per role, e.g. APP_API_PASSWORD."""
    st = Settings()
    with psycopg.connect(
        **_connect(st, os.environ["DB_ADMIN_USER"], os.environ["DB_ADMIN_PASSWORD"]), autocommit=True
    ) as db:
        bootstrap(db, st)
    typer.echo("database roles are ready")


def bootstrap(db: psycopg.Connection[Any], st: Settings) -> None:
    for role in ("app_owner", *SERVICE_ROLES):
        name = sql.Identifier(role)
        if not db.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
            db.execute(sql.SQL("CREATE ROLE {} LOGIN").format(name))
        if st.db_auth == "iam":
            db.execute(sql.SQL("GRANT rds_iam TO {}").format(name))  # no password exists at all
        else:
            db.execute(
                sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                    name, sql.Literal(os.environ[f"{role.upper()}_PASSWORD"])
                )
            )
    database = sql.Identifier(st.db_name)
    db.execute("CREATE EXTENSION IF NOT EXISTS vector")
    db.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(database))
    db.execute(
        sql.SQL("GRANT CONNECT ON DATABASE {} TO app_owner, app_api, app_worker, app_guard").format(database)
    )
    db.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
    db.execute("GRANT USAGE, CREATE ON SCHEMA public TO app_owner")
    db.execute(
        "ALTER ROLE app_owner SET lock_timeout = '10s'"
    )  # a migration gives up rather than blocking everyone


@cli.command()
def migrate() -> None:
    """Bring the tables up to date."""
    from alembic import command
    from alembic.config import Config
    from alembic.util import CommandError

    try:
        command.upgrade(Config(str(Path(__file__).parents[1] / "alembic.ini")), "head")
    except CommandError as e:
        if not (newer := re.search(r"Can't locate revision identified by '(\w+)'", str(e))):
            raise
        typer.echo(
            f"The database already has the change {newer[1]}, which this version does not know. An older version can run"
            " on it, but a newer one must bring the file migrations/sql/ of that name: never delete one that has run."
        )
        raise typer.Exit(NEWER) from None
    typer.echo("the database is up to date")


@cli.command()
def create_workspace(
    name: str,
    your_name: str,
    examples: bool = typer.Option(False, help="Also add the example agents and skills."),
) -> None:
    """Make a workspace. Prints a link that makes whoever opens it the owner, and the first person who can approve payments."""
    st = Settings()

    async def go() -> str:
        from app.guard.setup import create

        return await create(name, your_name, examples)

    try:
        code = asyncio.run(go())
    except (ProgrammingError, OperationalError, OSError):
        typer.echo(
            "\nThe database is not ready yet. Start everything first (`make up`, or .\\desk.bat up), then try again."
        )
        raise typer.Exit(1) from None
    typer.echo(
        f"\nOpen this link once, within 7 days, and sign in:\n\n  {st.console_url.rstrip('/')}/join#{code}\n"
    )


@cli.command()
def wait(seconds: int = 60) -> None:
    """After `compose up`: a started container is not yet a working one. Say so, or say which one is not."""
    parts = {
        "sign-in": "http://sign-in:8080/.well-known/jwks.json",
        "api": "http://api:8000/readyz",
        "guard": "http://guard:8000/readyz",
        "console": "http://console:3000/healthz",
    }
    until = time.monotonic() + seconds
    while parts and time.monotonic() < until:
        for name, url in list(parts.items()):
            with contextlib.suppress(httpx.HTTPError):
                if httpx.get(url, timeout=3).status_code == 200:
                    del parts[name]
        if parts:
            time.sleep(1)
    url = Settings().console_url
    if not parts:
        typer.echo(f"\nEverything is up: {url}\nThe first time, make a workspace and open the link it prints.")
        return
    typer.echo(f"\nNot answering: {', '.join(parts)}. The reason is in: docker compose logs {' '.join(parts)}")
    raise typer.Exit(1)


@cli.command()
def check_ai() -> None:
    """Ask every model that has a key one tiny question, so a wrong key or name shows here and not in a chat."""

    async def go() -> set[str]:
        from app.models.router import ModelRouter

        async with httpx.AsyncClient() as http:
            found = await ModelRouter(Settings(), http).check()
        for name, state, said in found:
            typer.echo(f"  {state}   {name}{': ' if said else ''}{' '.join(said.split())[:200]}")
        return {state for _, state, _ in found}

    states = asyncio.run(go())
    if "works" in states:
        typer.echo("\nReady. Agents use the first one, and move down the list when it is busy or over its limit.")
    elif "busy" in states:
        typer.echo(
            "\nNothing answered just now, but busy is not a mistake of yours: the provider has too many requests, or a"
            "\nfree limit is used up for the moment. Try again in a few minutes. A key from another provider in .env helps."
        )
    elif "no answer" in states:
        typer.echo(
            "\nNo AI provider could be reached in time. Is this machine online? A VPN or firewall may be in the way."
        )
        raise typer.Exit(1)
    else:
        typer.echo("\nNo AI model answered, so agents cannot work yet. Check the keys and MODEL_ lines in .env.")
        raise typer.Exit(1)


@cli.command()
def score() -> None:
    """Ask a made-up company's agents the fixed set of questions with the real AI, and keep what came out. The site has to be
    running, because its worker answers."""
    from sqlalchemy.ext.asyncio import create_async_engine

    from app import score as measure
    from app.db import Db

    async def go() -> dict[str, Any]:
        url, args = owner_url()
        db = Db(create_async_engine(url, connect_args=args))
        try:
            return await measure.run(db, typer.echo)
        finally:
            await db.close()

    typer.echo("This asks the questions one after another. It takes some minutes.\n")
    try:
        r = asyncio.run(go())
    except measure.NoScore as e:
        typer.echo(f"\nNo score: {e}")
        raise typer.Exit(1) from None
    typer.echo(
        f"\n{r['right']} of {r['answered']} answered rightly. Answered by: {', '.join(r['models'])}."
        "\nIt is on the page About now, with every answer, also the wrong ones."
    )


if __name__ == "__main__":
    cli()
