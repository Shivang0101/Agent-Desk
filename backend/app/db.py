"""Database access: plain SQL through SQLAlchemy, always inside a transaction that says who is asking.

    async with db.member(tenant_id, member_id) as tx:   # the api, for a signed-in person
    async with db.tenant(tenant_id) as tx:              # worker or guard, for one workspace
    async with db.system() as tx:                       # worker or guard, across workspaces

The three set Postgres settings that the row-level security policies check (migrations/sql/0002).
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

from psycopg.errors import FeatureNotSupported
from psycopg.types.json import Jsonb
from sqlalchemy import URL, event, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from app.settings import Settings
from app.text import clean

Row = dict[str, Any]


def J(value: Any) -> Jsonb:
    """Wrap a value for a jsonb column. UUIDs, dates and decimals are written as text."""
    return Jsonb(clean(value), dumps=lambda v: json.dumps(v, default=str))


class Tx:
    def __init__(self, conn: AsyncConnection) -> None:
        self.conn = conn

    async def all(self, sql: str, **params: Any) -> list[Row]:
        result = await self.conn.execute(text(sql), clean(params))
        return [dict(r) for r in result.mappings().all()]

    async def one(self, sql: str, **params: Any) -> Row | None:
        row = (await self.conn.execute(text(sql), clean(params))).mappings().first()
        return dict(row) if row else None

    async def value(self, sql: str, **params: Any) -> Any:
        row = (await self.conn.execute(text(sql), clean(params))).first()
        return row[0] if row else None

    async def run(self, sql: str, **params: Any) -> int:
        """Execute a write; returns how many rows it touched."""
        return (await self.conn.execute(text(sql), clean(params))).rowcount

    async def many(self, sql: str, rows: Sequence[Row]) -> None:
        if rows:
            await self.conn.execute(text(sql), list(rows))


class RdsToken:
    """On AWS there is no database password: each connection uses a 15-minute token signed by the task's role."""

    def __init__(self, st: Settings) -> None:
        self.st, self._token, self._until, self._lock = st, "", 0.0, threading.Lock()
        self._client: Any = None

    def __call__(self) -> str:
        with self._lock:
            if time.monotonic() >= self._until:
                if self._client is None:
                    import boto3

                    self._client = boto3.client("rds", region_name=self.st.aws_region)
                self._token = self._client.generate_db_auth_token(
                    DBHostname=self.st.db_host,
                    Port=self.st.db_port,
                    DBUsername=self.st.db_user,
                    Region=self.st.aws_region,
                )
                self._until = time.monotonic() + 600
            return self._token


def make_engine(st: Settings) -> AsyncEngine:
    url = URL.create(
        "postgresql+psycopg", username=st.db_user, host=st.db_host, port=st.db_port, database=st.db_name
    )
    args: dict[str, Any] = {
        "options": "-c statement_timeout=30000",
        "application_name": st.db_user,
        # A database that vanishes says nothing. Without these, its connections look busy for half a minute after it is back.
        "connect_timeout": 5,
        "keepalives_idle": 5,
        "keepalives_interval": 2,
        "keepalives_count": 3,
        "tcp_user_timeout": 8000,
    }
    if st.db_ca_file:
        args |= {"sslmode": "verify-full", "sslrootcert": st.db_ca_file}
    engine = create_async_engine(
        url,
        pool_size=st.db_pool_size,
        max_overflow=st.db_pool_size,
        pool_pre_ping=True,
        pool_recycle=900,
        pool_timeout=8,  # seconds to wait for a free connection. Longer, and hundreds of people pile up in memory
        connect_args=args,
        hide_parameters=True,  # an error in the log says which statement failed, and not what somebody wrote
    )
    password = (
        RdsToken(st)
        if st.db_auth == "iam"
        else (lambda: st.db_password.get_secret_value() if st.db_password else None)
    )

    @event.listens_for(engine.sync_engine, "do_connect")
    def _password(dialect: Any, record: Any, cargs: Any, cparams: dict[str, Any]) -> None:
        if value := password():
            cparams["password"] = value

    @event.listens_for(engine.sync_engine, "handle_error")
    def _tables_changed(it: Any) -> None:
        """While an update is under way, this version still runs and the tables have a new column already. Postgres then refuses the
        plans that a connection has kept. New connections have none, so all of them are replaced; see `_changed` in web/http.py."""
        if isinstance(it.original_exception, FeatureNotSupported) and "cached plan" in str(it.original_exception):
            it.is_disconnect = True

    return engine


class Db:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    @asynccontextmanager
    async def _tx(
        self, tenant: UUID | None = None, member: UUID | None = None, system: bool = False
    ) -> AsyncIterator[Tx]:
        async with self.engine.begin() as conn:
            await conn.execute(
                text(
                    "SELECT set_config('app.tenant_id', :t, true), set_config('app.member_id', :m, true), "
                    "set_config('app.system', :s, true)"
                ),
                {"t": str(tenant or ""), "m": str(member or ""), "s": "on" if system else ""},
            )
            yield Tx(conn)

    def member(self, tenant_id: UUID, member_id: UUID) -> Any:
        return self._tx(tenant=tenant_id, member=member_id)

    def tenant(self, tenant_id: UUID) -> Any:
        return self._tx(tenant=tenant_id)

    def system(self) -> Any:
        return self._tx(system=True)

    def anonymous(self) -> Any:
        """No workspace yet: only the lookup functions work."""
        return self._tx()

    async def close(self) -> None:
        await self.engine.dispose()


async def audit(
    tx: Tx, tenant_id: UUID, actor: UUID | None, action: str, target: Any = None, **detail: Any
) -> None:
    await tx.run(
        "INSERT INTO audit_log (tenant_id, actor_id, action, target_id, detail) VALUES (:t, :a, :ac, :ti, :d)",
        t=tenant_id,
        a=actor,
        ac=action,
        ti=str(target) if target is not None else None,
        d=J(detail),
    )


async def notify(
    tx: Tx,
    tenant_id: UUID,
    member_id: UUID,
    kind: str,
    body: str,
    *,
    ref_id: UUID | None = None,
    agent_id: UUID | None = None,
) -> None:
    """A line in someone's inbox; the worker also sends it to Slack if they linked it."""
    nid = await tx.value(
        "INSERT INTO notifications (tenant_id, member_id, kind, body, ref_id, agent_id) "
        "VALUES (:t, :m, :k, :b, :r, :a) RETURNING id",
        t=tenant_id,
        m=member_id,
        k=kind,
        b=body[:2000],
        r=ref_id,
        a=agent_id,
    )
    await enqueue(tx, tenant_id, "notification", {"notification_id": str(nid)})


async def enqueue(tx: Tx, tenant_id: UUID | None, topic: str, payload: dict[str, Any], delay_s: int = 0) -> None:
    """Queue work in the same transaction as the change that caused it (see app/queue/outbox.py)."""
    await tx.run(
        "INSERT INTO outbox (tenant_id, topic, payload, delay_seconds) VALUES (:t, :to, :p, :d)",
        t=tenant_id,
        to=topic,
        p=J(payload),
        d=min(max(delay_s, 0), 900),
    )
