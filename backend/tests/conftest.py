from __future__ import annotations

import asyncio
import base64
import os
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from fakes import FakeRazorpay, MemoryQueue, ScriptedModels
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine

from app import checks, cli, jobs
from app.api.app import create_app as api_app
from app.db import Db, Row, make_engine
from app.engine.guard_client import GuardClient
from app.guard import people
from app.guard.app import create_app as guard_app
from app.guard.connectors import LOCAL_SERVERS
from app.guard.service import Guard
from app.queue.leases import let_in
from app.queue.outbox import relay
from app.settings import Settings
from app.web.auth import TokenVerifier
from app.web.issuer import Signer
from app.worker import Worker

PG = {
    "host": os.environ.get("TEST_PG_HOST", "127.0.0.1"),
    "port": int(os.environ.get("TEST_PG_PORT", "5432")),
    "user": os.environ.get("TEST_PG_USER", "postgres"),
    "password": os.environ.get("TEST_PG_PASSWORD", "postgres"),
}
NAME = f"test_{uuid4().hex[:10]}"
ISSUER = "https://issuer.test"
signer = Signer(ISSUER)


class LocalKeys:
    def get_signing_key_from_jwt(self, token: str) -> Any:
        import jwt

        return jwt.PyJWKSet.from_dict(signer.jwks).keys[0]


def settings(service: str, **kw: Any) -> Settings:
    base: dict[str, Any] = {
        "app_env": "test",
        "db_host": PG["host"],
        "db_port": PG["port"],
        "db_name": NAME,
        "db_user": f"app_{service}",
        "db_password": SecretStr(f"pw-{service}"),
        "oidc_issuer": ISSUER,
        "oidc_client_id": "console",
        "oidc_approvals_client_id": "approvals",
        "console_url": "https://desk.test",
        "guard_public_url": "https://desk.test",
        "rate_limit_public_per_minute": 100_000,
        "rate_limit_member_per_minute": 100_000,
        "rate_limit_workspace_per_minute": 100_000,
    }
    if service in ("guard", "worker"):
        base["internal_token"] = SecretStr("internal-test-token")
    if service == "guard":
        base |= {
            "master_key": SecretStr(base64.urlsafe_b64encode(b"k" * 32).decode()),
            "allow_private_destinations": True,
        }
    if service == "api":
        base["slack_signing_secret"] = SecretStr("slack-secret")
    return Settings(_env_file=None, **(base | kw))


@pytest.fixture(scope="session", autouse=True)
def database() -> Iterator[None]:
    with psycopg.connect(**PG, dbname="postgres", autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{NAME}"')
    env = {
        "DB_HOST": PG["host"],
        "DB_PORT": str(PG["port"]),
        "DB_NAME": NAME,
        "DB_ADMIN_USER": PG["user"],
        "DB_ADMIN_PASSWORD": PG["password"],
        "DB_PASSWORD": "pw-owner",
        "APP_OWNER_PASSWORD": "pw-owner",
        "APP_API_PASSWORD": "pw-api",
        "APP_WORKER_PASSWORD": "pw-worker",
        "APP_GUARD_PASSWORD": "pw-guard",
    }
    os.environ.update(env)
    cli.bootstrap_db()
    cli.migrate()
    for k in env:
        del os.environ[k]
    yield
    with psycopg.connect(**PG, dbname="postgres", autocommit=True) as c:
        c.execute(f'DROP DATABASE "{NAME}" WITH (FORCE)')


@dataclass
class Member:
    id: UUID
    tenant_id: UUID
    subject: str
    role: str

    def everyday(self, age_s: int = 0) -> dict[str, str]:
        return {
            "authorization": f"Bearer {signer.token(self.subject, 'console', age_s=age_s)}",
            "x-workspace": str(self.tenant_id),
        }

    def approvals(self, age_s: int = 0) -> dict[str, str]:
        return {
            "authorization": f"Bearer {signer.token(self.subject, 'approvals', age_s=age_s)}",
            "x-workspace": str(self.tenant_id),
        }


@dataclass
class World:
    """One whole installation, in one process: api, worker, guard, queue and a pretend outside."""

    owner_db: Db
    api: httpx.AsyncClient
    guard: httpx.AsyncClient
    svc: Guard
    worker: Worker
    queue: MemoryQueue
    models: ScriptedModels
    razorpay: FakeRazorpay
    api_db: Db
    worker_db: Db
    guard_db: Db
    outside: dict[str, Any] = field(default_factory=dict)

    async def workspace(self, name: str | None = None) -> Member:
        """A new workspace and its owner, who is also the first approver."""
        async with self.owner_db.system() as tx:
            t = await tx.value("INSERT INTO tenants (name) VALUES (:n) RETURNING id", n=name or "Acme")
            m = await tx.value(
                "INSERT INTO members (tenant_id, display_name, role) VALUES (:t, 'Olive', 'owner') RETURNING id",
                t=t,
            )
            code = await people.invite(tx, t, m, True, None)
        return await self.join(m, t, code, "owner")

    async def join(self, member: UUID, tenant: UUID, code: str, role: str) -> Member:
        who = Member(member, tenant, f"user-{uuid4().hex[:12]}", role)
        r = await self.guard.post(
            "/guard/join",
            json={"code": code},
            headers={"authorization": f"Bearer {signer.token(who.subject, 'approvals')}"},
        )
        assert r.status_code == 200, r.text
        return who

    async def add_member(
        self, by: Member, role: str = "member", approver: bool = False, name: str = "Max"
    ) -> Member:
        r = await self.guard.post(
            "/guard/members",
            json={"display_name": name, "role": role, "approver": approver},
            headers=by.approvals(),
        )
        assert r.status_code == 201, r.text
        return await self.join(UUID(r.json()["id"]), by.tenant_id, r.json()["join_link"].split("#")[1], role)

    async def agent(self, by: Member, name: str = "Ledger", **kw: Any) -> Row:
        r = await self.api.post(
            "/v1/agents", json={"name": name, "visibility": "workspace", **kw}, headers=by.everyday()
        )
        assert r.status_code == 201, r.text
        return r.json()

    async def money(
        self, by: Member, payee: str = "Paper Co", per: float = 1000, daily: float = 2000, monthly: float = 5000
    ) -> dict[str, Any]:
        """RazorpayX and Checkout accounts, one payee and a workspace limit."""
        out = {}
        for kind in ("razorpayx", "razorpay"):
            r = await self.guard.post(
                "/guard/payments/accounts",
                headers=by.approvals(),
                json={
                    "kind": kind,
                    "label": kind,
                    "key_id": FakeRazorpay.KEY,
                    "key_secret": FakeRazorpay.SECRET,
                    "webhook_secret": FakeRazorpay.HOOK,
                    "account_number": "7878780080316316",
                },
            )
            assert r.status_code == 201, r.text
            out[kind] = r.json()["id"]
        r = await self.guard.post(
            "/guard/payments/payees",
            headers=by.approvals(),
            json={"account_id": out["razorpayx"], "name": payee, "fund_account_id": "fa_00000000000001"},
        )
        assert r.status_code == 201, r.text
        r = await self.guard.put(
            "/guard/payments/limits",
            headers=by.approvals(),
            json={"per_payment": per, "daily": daily, "monthly": monthly},
        )
        assert r.status_code == 200, r.text
        return out

    async def chat(self, who: Member, agent: Row, text: str, thread: str | None = None) -> str:
        if thread is None:
            thread = (
                await self.api.post("/v1/threads", json={"agent_id": agent["id"]}, headers=who.everyday())
            ).json()["id"]
        r = await self.api.post(f"/v1/threads/{thread}/messages", json={"text": text}, headers=who.everyday())
        assert r.status_code == 201, r.text
        await self.work()
        return thread

    async def replies(self, who: Member, thread: str) -> list[str]:
        r = await self.api.get(f"/v1/threads/{thread}/messages", headers=who.everyday())
        return [m["content"] for m in r.json()["messages"] if m["author_kind"] == "agent"]

    async def waiting(self, who: Member) -> list[dict[str, Any]]:
        r = await self.guard.get("/guard/approvals", headers=who.approvals())
        assert r.status_code == 200, r.text
        return r.json()

    async def answer(
        self, who: Member, a: dict[str, Any], decision: str = "allow", age_s: int = 0, **kw: Any
    ) -> httpx.Response:
        r = await self.guard.post(
            f"/guard/approvals/{a['id']}",
            headers=who.approvals(age_s),
            json={"decision": decision, "digest": a["digest"], **kw},
        )
        await self.work()
        return r

    async def work(self, rounds: int = 60) -> None:
        """Run the relay and the worker until nothing is left to do. Delays are skipped, not waited for."""
        for _ in range(rounds):
            sent = await relay(self.worker_db, self.queue)
            got = await self.queue.receive(10, 0)
            for m in got:
                await self.worker.handle(m)
            if not sent and not got and await let_in(self.worker_db, self.worker.fair, most=20):
                continue
            if not sent and not got and await jobs.advance(self.worker_db, self.worker.live):
                continue
            if not sent and not got and await checks.judge(self.worker_db, self.models, 1):
                continue
            if not sent and not got and await checks.advance(self.worker_db, self.worker.live):
                continue
            if not sent and not got:
                if not len(self.queue):
                    return
                self.queue.shift += 400
        raise AssertionError("the work never settled")

    async def rows(self, sql: str, **p: Any) -> list[Row]:
        async with self.owner_db.system() as tx:
            return await tx.all(sql, **p)

    async def run_sql(self, sql: str, **p: Any) -> int:
        async with self.owner_db.system() as tx:
            return await tx.run(sql, **p)


@pytest.fixture(scope="session")
async def dbs() -> AsyncIterator[dict[str, Db]]:
    out = {s: Db(make_engine(settings(s, db_pool_size=8))) for s in ("api", "worker", "guard")}
    out["owner"] = Db(
        create_async_engine(f"postgresql+psycopg://app_owner:pw-owner@{PG['host']}:{PG['port']}/{NAME}")
    )
    yield out
    for db in out.values():
        await db.close()


@pytest.fixture
async def world(dbs: dict[str, Db]) -> AsyncIterator[World]:
    models, razorpay, queue = ScriptedModels(), FakeRazorpay(), MemoryQueue()
    gst, wst = settings("guard"), settings("worker")
    outside = httpx.AsyncClient(transport=razorpay.transport())
    svc = Guard(gst, dbs["guard"], models, http=outside, outside=outside)
    g_app = guard_app(gst, guard=svc, verifier=TokenVerifier(ISSUER, "approvals", keys=LocalKeys()))
    a_app = api_app(settings("api"), db=dbs["api"], verifier=TokenVerifier(ISSUER, "console", keys=LocalKeys()))
    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=g_app, raise_app_exceptions=False), base_url="https://desk.test"
        ) as guard,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=a_app, raise_app_exceptions=False), base_url="https://desk.test"
        ) as api,
    ):
        worker = Worker(wst, dbs["worker"], queue, models, GuardClient(wst, guard))
        yield World(
            dbs["owner"], api, guard, svc, worker, queue, models, razorpay, dbs["api"], dbs["worker"], dbs["guard"]
        )
    LOCAL_SERVERS.clear()
    async with dbs["owner"].system() as tx:  # leave nothing queued for the next test
        await tx.run("DELETE FROM outbox")
        await tx.run(
            "UPDATE sessions SET status = 'cancelled', queued_at = NULL WHERE status IN ('running', 'waiting')"
        )
        await tx.run(
            "UPDATE sessions SET lease_token = NULL, lease_until = NULL, queued_at = NULL WHERE lease_token IS NOT NULL OR queued_at IS NOT NULL"
        )
        await tx.run("UPDATE jobs SET state = 'cancelled' WHERE state = 'running'")
        await tx.run("UPDATE check_runs SET state = 'stopped' WHERE state = 'running'")
        await tx.run("DELETE FROM checks_due")


@pytest.fixture(autouse=True)
async def _no_test_runs_for_ever() -> AsyncIterator[None]:
    async with asyncio.timeout(40):
        yield
