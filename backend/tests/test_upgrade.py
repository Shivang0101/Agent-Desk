"""Moving a database with data in it to the newest tables, also when it is cut off half way."""

import os
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from conftest import PG

ENV = {"DB_HOST": PG["host"], "DB_PORT": str(PG["port"]), "DB_PASSWORD": "pw-owner"}


@pytest.fixture
def old(database, monkeypatch) -> Iterator[psycopg.Connection]:
    """A database as version 0.1 left it, with two members, their agents and a payment."""
    name = f"upgrade_{uuid4().hex[:10]}"
    with psycopg.connect(**PG, dbname="postgres", autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{name}"')
        with psycopg.connect(**PG, dbname=name, autocommit=True) as db:
            db.execute("CREATE EXTENSION vector; GRANT USAGE, CREATE ON SCHEMA public TO app_owner")
            for k, v in (ENV | {"DB_NAME": name}).items():
                monkeypatch.setenv(k, v)
            to("0002_security")
            db.execute("INSERT INTO tenants (name) VALUES ('Old')")
            db.execute("INSERT INTO members (tenant_id, display_name, role) SELECT id, 'O', 'owner' FROM tenants")
            for agent in ("Ledger", "ledger", "LEDGER", "ledger (2)", "Scout"):  # 0.1 told these apart
                db.execute(
                    "INSERT INTO agents (tenant_id, owner_member_id, name) SELECT tenant_id, id, %s FROM members",
                    (agent,),
                )
            yield db
        c.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


def to(revision: str) -> None:
    command.upgrade(Config(str(Path(__file__).parents[1] / "alembic.ini")), revision)


def test_names_that_used_to_be_different_do_not_stop_the_upgrade(old):
    to("head")
    names = [r[0] for r in old.execute("SELECT name FROM agents ORDER BY created_at, name").fetchall()]
    assert len({n.lower() for n in names}) == len(names) == 5 and "Scout" in names


def test_an_upgrade_that_is_cut_off_can_simply_be_run_again(old, monkeypatch):
    from alembic import op

    real, calls = op.get_bind, []

    def dies_once(*a):
        calls.append(1)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return real(*a)

    monkeypatch.setattr(op, "get_bind", dies_once)
    with pytest.raises(KeyboardInterrupt):
        to("head")
    to("head")
    [(version,)] = old.execute("SELECT version_num FROM alembic_version").fetchall()
    newest = sorted(p.stem for p in (Path(__file__).parents[1] / "migrations/versions").glob("0*.py"))[-1]
    assert version == newest and old.execute("SELECT count(*) FROM agents").fetchone() == (5,)
    assert os.environ["DB_NAME"].startswith("upgrade_")


def test_version_0_5_with_a_waiting_payment_keeps_it(old):
    to("0004_people_and_apps")
    old.execute(
        "INSERT INTO sessions (tenant_id, agent_id, kind, requested_by, root_id, chain_id) "
        "SELECT tenant_id, id, 'chat', owner_member_id, id, id FROM agents WHERE name = 'Ledger'"
    )
    old.execute(
        "INSERT INTO approvals (tenant_id, session_id, call_id, agent_id, requested_by, kind, tool_name, args, digest, risk, destination, summary, "
        "scopes_offered, reason, expires_at) SELECT tenant_id, id, 'c', agent_id, requested_by, 'payment', 'pay_vendor', '{}', 'd', 'spend', "
        "'payee:x', 'Pay x', '{once}', 'r', now() + interval '1 day' FROM sessions"
    )
    to("head")
    assert old.execute("SELECT status, sources FROM approvals").fetchall() == [("waiting", None)]
    assert old.execute("SELECT practice, drills_on FROM tenants").fetchall() == [(False, False)]


def test_version_0_7_keeps_its_work_and_can_be_gone_back_to(old):
    to("0005_practice")
    old.execute("INSERT INTO tenants (name, practice) VALUES ('A game', true)")
    old.execute(
        "INSERT INTO sessions (tenant_id, agent_id, kind, requested_by, root_id, chain_id) "
        "SELECT tenant_id, id, 'chat', owner_member_id, id, id FROM agents WHERE name = 'Scout'"
    )
    to("head")
    assert old.execute("SELECT doing, doing_since FROM sessions").fetchall() == [(None, None)]
    assert old.execute("SELECT count(*) FROM agent_limits").fetchone() == (0,)  # nobody is narrowed by an update
    # What the older program writes and calls still works on the newer tables.
    old.execute(
        "INSERT INTO sessions (tenant_id, agent_id, kind, requested_by, root_id, chain_id) "
        "SELECT tenant_id, id, 'chat', owner_member_id, id, id FROM agents WHERE name = 'Ledger'"
    )
    assert old.execute("SELECT count(*) FROM pg_proc WHERE proname = 'open_practice'").fetchone() == (1,)


def test_version_0_9_keeps_its_people_memories_and_costs(old):
    [before] = sorted(p.stem for p in (Path(__file__).parents[1] / "migrations/versions").glob("0007*.py"))
    to(before)
    old.execute(
        "INSERT INTO sessions (tenant_id, agent_id, kind, requested_by, root_id, chain_id) "
        "SELECT tenant_id, id, 'chat', owner_member_id, id, id FROM agents WHERE name = 'Ledger'"
    )
    old.execute(
        "INSERT INTO usage_events (tenant_id, agent_id, session_id, kind, model, cost_usd) "
        "SELECT tenant_id, agent_id, id, 'model', 'm', 0.5 FROM sessions"
    )
    old.execute(
        "INSERT INTO memories (tenant_id, agent_id, member_id, content) SELECT tenant_id, id, owner_member_id, 'from ' || name FROM agents"
    )
    old.execute("UPDATE agents SET max_concurrency = 1 WHERE name = 'Scout'")
    to("head")
    assert old.execute("SELECT count(*) FROM usage_events u JOIN members m ON m.id = u.member_id").fetchone() == (
        1,
    )
    assert old.execute(
        "SELECT count(*), bool_and(memory_on) FROM memories JOIN members m ON m.id = member_id"
    ).fetchone() == (5, True)
    chosen = dict(old.execute("SELECT name, max_concurrency FROM agents").fetchall())
    assert chosen["Scout"] == 1 and chosen["Ledger"] == 10  # what somebody chose stays
    old.execute("DELETE FROM agents WHERE name = 'Scout'")  # an agent goes, what it learned about the person stays
    assert old.execute("SELECT count(*) FROM memories").fetchone() == (5,)
