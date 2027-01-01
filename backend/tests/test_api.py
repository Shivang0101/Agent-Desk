"""The api: who can see what, retries, rate limits, Slack, and the MCP server."""

import asyncio
import hashlib
import hmac
import json
import time
from uuid import uuid4

import httpx
import pytest
from conftest import ISSUER, LocalKeys, World, settings, signer
from fakes import says

from app.api.app import create_app
from app.web.auth import TokenVerifier


async def test_signing_in(world: World):
    owner = await world.workspace("Acme")
    me = (await world.api.get("/v1/me", headers=owner.everyday())).json()
    assert (me["workspace"]["name"], me["member"]["role"]) == ("Acme", "owner")
    good = signer.token(owner.subject, "console")
    for token in (
        "",
        "nonsense",
        good[:-4] + "AAAA",
        signer.token(owner.subject, "another-app"),
        signer.token(owner.subject, "console", iss="https://evil.test"),
        signer.token(owner.subject, "console", exp=int(time.time()) - 100),
        signer.token(owner.subject, "console", token_use="id"),
    ):
        assert (await world.api.get("/v1/me", headers={"authorization": f"Bearer {token}"})).status_code == 401
    assert (
        await world.api.get("/v1/me", headers={"authorization": f"Bearer {signer.token('stranger', 'console')}"})
    ).status_code == 403


async def test_a_token_signed_with_the_public_key_as_a_password_is_refused(world: World):
    import jwt

    owner = await world.workspace()
    forged = jwt.encode(
        {"sub": owner.subject, "iss": ISSUER, "client_id": "console", "iat": 1, "exp": 9_999_999_999},
        "x" * 32,
        algorithm="HS256",
    )
    assert (await world.api.get("/v1/me", headers={"authorization": f"Bearer {forged}"})).status_code == 401


# ------------------------------------------------------------------ one workspace cannot see another


async def test_workspaces_are_separate(world: World):
    a, b = await world.workspace("A"), await world.workspace("B")
    agent = await world.agent(a, "Secretary")
    thread = await world.chat(a, agent, "our secret plan")
    for path in (
        "/v1/agents",
        "/v1/threads",
        "/v1/sessions",
        "/v1/notifications",
        "/v1/schedules",
        "/v1/skills",
        "/v1/api-keys",
        "/v1/alerts",
    ):
        assert (await world.api.get(path, headers=b.everyday())).json() == [], path
    assert [m["id"] for m in (await world.api.get("/v1/members", headers=b.everyday())).json()] == [str(b.id)]
    for method, path in (
        ("GET", f"/v1/agents/{agent['id']}"),
        ("GET", f"/v1/threads/{thread}/messages"),
        ("PUT", f"/v1/agents/{agent['id']}"),
        ("POST", f"/v1/threads/{thread}/messages"),
    ):
        r = await world.api.request(method, path, headers=b.everyday(), json={"name": "Mine", "text": "hi"})
        assert r.status_code == 404, path
    # Naming the other workspace does not help: the person is not a member of it.
    assert (
        await world.api.get("/v1/me", headers=b.everyday() | {"x-workspace": str(a.tenant_id)})
    ).status_code == 403


async def test_the_database_itself_keeps_workspaces_apart(world: World):
    """Even a query that forgets to filter returns one workspace only."""
    a, b = await world.workspace(), await world.workspace()
    await world.agent(a, "Only A")
    async with world.api_db.member(b.tenant_id, b.id) as tx:
        assert await tx.all("SELECT * FROM agents") == []
        with pytest.raises(Exception, match="row-level security"):
            await tx.run(
                "INSERT INTO agents (tenant_id, owner_member_id, name) VALUES (:t, :m, 'x')", t=a.tenant_id, m=a.id
            )
    async with world.api_db.member(a.tenant_id, b.id) as tx:  # the right workspace, but someone who is not in it
        assert await tx.all("SELECT * FROM agents") == []
    async with world.api_db.anonymous() as tx:
        assert await tx.all("SELECT * FROM agents") == [] and await tx.all("SELECT * FROM members") == []


async def test_people_in_two_workspaces_choose_one(world: World):
    a, b = await world.workspace("A"), await world.workspace("B")
    r = await world.guard.post("/guard/members", json={"display_name": "Bo"}, headers=a.approvals())
    joined = await world.guard.post(
        "/guard/join",
        json={"code": r.json()["join_link"].split("#")[1]},
        headers={"authorization": f"Bearer {signer.token(b.subject, 'approvals')}"},
    )
    assert joined.status_code == 200
    names = {
        (await world.api.get("/v1/me", headers=b.everyday() | {"x-workspace": str(t)})).json()["workspace"]["name"]
        for t in (a.tenant_id, b.tenant_id)
    }
    assert names == {"A", "B"}


async def test_people_see_their_own_conversations_and_not_each_others(world: World):
    owner = await world.workspace()
    agent, max_ = await world.agent(owner), await world.add_member(owner)
    thread = await world.chat(max_, agent, "private question")
    assert (await world.api.get(f"/v1/threads/{thread}/messages", headers=owner.everyday())).status_code == 404
    [s] = (await world.api.get("/v1/sessions", headers=max_.everyday())).json()
    assert (await world.api.get(f"/v1/sessions/{s['id']}", headers=owner.everyday())).status_code == 404


async def test_private_agents_and_roles(world: World):
    owner = await world.workspace()
    max_, vera = await world.add_member(owner), await world.add_member(owner, "viewer", name="Vera")
    r = await world.api.post("/v1/agents", json={"name": "Mine", "instructions": "x"}, headers=max_.everyday())
    other = await world.add_member(owner, name="Mia")
    assert (await world.api.get("/v1/agents", headers=other.everyday())).json() == []
    url = f"/v1/agents/{r.json()['id']}"
    await world.api.put(
        url + "/access", json={"member_id": str(other.id), "role": "collaborator"}, headers=max_.everyday()
    )
    assert (await world.api.get(url, headers=other.everyday())).status_code == 200
    assert (await world.api.put(url, json={"name": "Taken"}, headers=other.everyday())).status_code == 403
    assert (await world.api.post("/v1/agents", json={"name": "No"}, headers=vera.everyday())).status_code == 403
    for path in ("/v1/usage", "/v1/audit", "/v1/alerts"):
        assert (await world.api.get(path, headers=max_.everyday())).status_code == 403


async def test_a_removed_member_is_out_at_once(world: World):
    owner = await world.workspace()
    max_ = await world.add_member(owner)
    key = (await world.api.post("/v1/api-keys", json={"name": "script"}, headers=max_.everyday())).json()["key"]
    assert (await world.guard.delete(f"/guard/members/{max_.id}", headers=owner.approvals())).status_code == 200
    assert (await world.api.get("/v1/me", headers=max_.everyday())).status_code == 403
    assert (await world.api.get("/v1/me", headers={"authorization": f"Bearer {key}"})).status_code == 401
    assert (await world.guard.get("/guard/approvals", headers=max_.approvals())).status_code == 403


async def test_the_last_owner_and_the_last_approver_stay(world: World):
    owner = await world.workspace()
    assert (await world.guard.delete(f"/guard/members/{owner.id}", headers=owner.approvals())).status_code == 409
    assert (
        await world.guard.patch(f"/guard/members/{owner.id}", json={"approver": False}, headers=owner.approvals())
    ).status_code == 409


async def test_an_admin_cannot_make_themselves_an_approver(world: World):
    owner = await world.workspace()
    admin = await world.add_member(owner, "admin")
    r = await world.guard.patch(f"/guard/members/{admin.id}", json={"approver": True}, headers=admin.approvals())
    assert r.status_code == 403
    assert (
        await world.guard.patch(f"/guard/members/{admin.id}", json={"approver": True}, headers=owner.approvals())
    ).status_code == 200


async def test_an_invitation_works_once(world: World):
    owner = await world.workspace()
    code = (
        (await world.guard.post("/guard/members", json={"display_name": "Bo"}, headers=owner.approvals()))
        .json()["join_link"]
        .split("#")[1]
    )
    tries = await asyncio.gather(
        *(
            world.guard.post(
                "/guard/join",
                json={"code": code},
                headers={"authorization": f"Bearer {signer.token(f'u{i}-{code}', 'approvals')}"},
            )
            for i in range(4)
        )
    )
    assert sorted(t.status_code for t in tries)[0] == 200 and [t.status_code for t in tries].count(200) == 1


# ------------------------------------------------------------------ retries and limits


async def test_a_retried_request_does_its_work_once(world: World):
    owner = await world.workspace()
    agent = await world.agent(owner)
    body, headers = (
        {"agent_id": agent["id"], "title": "T", "goal": "G"},
        owner.everyday() | {"idempotency-key": uuid4().hex},
    )
    answers = await asyncio.gather(*(world.api.post("/v1/tasks", json=body, headers=headers) for _ in range(5)))
    assert {a.status_code for a in answers} == {201} and len({a.json()["id"] for a in answers}) == 1
    assert sum("idempotent-replayed" in a.headers for a in answers) == 4
    assert (await world.api.post("/v1/tasks", json=body | {"title": "Other"}, headers=headers)).status_code == 422
    assert len((await world.api.get("/v1/sessions", headers=owner.everyday())).json()) == 1


async def test_a_person_who_asks_too_fast_is_slowed_down(world: World):
    owner, other = await world.workspace(), await world.workspace()
    app = create_app(
        settings("api", rate_limit_member_per_minute=30),
        db=world.api_db,
        verifier=TokenVerifier(ISSUER, "console", keys=LocalKeys()),
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://desk.test") as api:
        got = [await api.get("/v1/me", headers=owner.everyday()) for _ in range(8)]
        assert [r.status_code for r in got].count(200) == 5 and got[-1].status_code == 429
        assert int(got[-1].headers["retry-after"]) >= 1 and "a=0" in got[-1].headers["ratelimit"]
        assert (await api.get("/v1/me", headers=other.everyday())).status_code == 200


async def test_large_requests_and_errors(world: World):
    owner = await world.workspace()
    r = await world.api.post("/v1/tasks", content=b"x" * 1_100_000, headers=owner.everyday())
    assert r.status_code == 413
    r = await world.api.post("/v1/tasks", json={"title": "x"}, headers=owner.everyday())
    assert (
        r.status_code == 422
        and r.headers["content-type"] == "application/problem+json"
        and "x-request-id" in r.headers
    )


async def test_cancelling(world: World):
    owner = await world.workspace()
    agent = await world.agent(owner)
    s = (
        await world.api.post(
            "/v1/tasks", json={"agent_id": agent["id"], "title": "T", "goal": "G"}, headers=owner.everyday()
        )
    ).json()
    assert (await world.api.post(f"/v1/sessions/{s['id']}/cancel", headers=owner.everyday())).status_code == 200
    await world.work()
    assert world.models.asked() == []


async def test_history_cannot_be_rewritten(world: World):
    owner = await world.workspace()
    await world.agent(owner)
    assert (await world.api.get("/v1/audit", headers=owner.everyday())).json()[0]["action"] == "agent.created"
    for db in (world.api_db, world.worker_db, world.guard_db):
        for sql in ("DELETE FROM audit_log", "UPDATE audit_log SET action = 'x'", "DELETE FROM events"):
            with pytest.raises(Exception, match="permission denied|append-only"):
                async with db.member(owner.tenant_id, owner.id) as tx:
                    await tx.run(sql)
    with pytest.raises(Exception, match="append-only"):  # not even by the owner of the tables
        await world.run_sql("UPDATE audit_log SET action = 'x' WHERE tenant_id = :t", t=owner.tenant_id)


async def test_costs_add_up_and_unknown_prices_are_marked(world: World):
    owner = await world.workspace()
    agent = await world.agent(owner)
    world.models.script = [says("a", cost=0.25), says("b", cost=0.5)]
    t = await world.chat(owner, agent, "1")
    await world.chat(owner, agent, "2", t)
    u = (await world.api.get("/v1/usage", headers=owner.everyday())).json()
    assert (
        u["today_usd"] == pytest.approx(0.75)
        and u["by_agent"][0]["calls"] == 2
        and u["by_model"][0]["price_known"]
    )


# ------------------------------------------------------------------ Slack


def slack_event(
    text: str, user: str = "U1", team: str = "T00001", secret: str = "slack-secret", at: int | None = None, **kw
) -> dict:
    body = json.dumps(
        {
            "type": "event_callback",
            "event_id": kw.pop("event_id", uuid4().hex),
            "team_id": team,
            "event": {
                "type": "message",
                "channel_type": "im",
                "channel": "D1",
                "user": user,
                "text": text,
                "ts": "1.1",
                **kw,
            },
        }
    ).encode()
    ts = str(at or int(time.time()))
    sig = "v0=" + hmac.new(secret.encode(), f"v0:{ts}:".encode() + body, hashlib.sha256).hexdigest()
    return {"content": body, "headers": {"x-slack-request-timestamp": ts, "x-slack-signature": sig}}


async def test_slack(world: World):
    owner = await world.workspace()
    agent = await world.agent(owner)
    team = "T" + uuid4().hex[:9].upper()
    sent: list[tuple[str, str]] = []

    async def fake_slack(tenant, to, text):
        sent.append((to, text))

    world.worker.guard.slack = fake_slack  # type: ignore[method-assign]
    r = await world.guard.put(
        "/guard/slack",
        json={"team_id": team, "bot_token": "xoxb-1", "default_agent_id": agent["id"]},
        headers=owner.approvals(),
    )
    assert r.status_code == 200, r.text

    async def post(text: str, **kw) -> int:
        code = (await world.api.post("/v1/webhooks/slack", **slack_event(text, team=team, **kw))).status_code
        await world.work()
        return code

    assert await post("hello", secret="wrong") == 401
    assert await post("hello", at=int(time.time()) - 1000) == 401  # an old message sent again
    assert await post("hello") == 200
    assert "I do not know who you are" in sent[-1][1] and world.models.asked() == []
    code = (await world.api.post("/v1/slack-code", headers=owner.everyday())).json()["send_this_to_the_bot"]
    await post(code)
    assert sent[-1] == ("D1", "Linked. You can talk to me here now.")
    await post(code, user="U2")
    assert "not valid" in sent[-1][1]  # a code works once
    world.models.script = [says("Hi from the agent")]
    await post("hello agent", event_id=team + "e1")
    await post("hello agent", event_id=team + "e1")  # Slack repeats itself
    assert [s for s in sent if s[1] == "Hi from the agent"] == [("D1", "Hi from the agent")]
    assert len(world.models.asked()) == 1
    await post("I am a bot", bot_id="B1")
    assert len(world.models.asked()) == 1


async def test_in_a_shared_channel_each_person_has_their_own_session(world: World):
    owner = await world.workspace()
    agent, max_ = await world.agent(owner), await world.add_member(owner)
    team = "T" + uuid4().hex[:9].upper()
    await world.guard.put(
        "/guard/slack",
        json={"team_id": team, "bot_token": "xoxb-1", "default_agent_id": agent["id"]},
        headers=owner.approvals(),
    )
    async with world.owner_db.system() as tx:
        for u, m in (("U1", owner.id), ("U2", max_.id)):
            await tx.run(
                "INSERT INTO member_identities (tenant_id, slack_user_id, member_id) VALUES (:t, :u, :m)",
                t=owner.tenant_id,
                u=u,
                m=m,
            )

    async def quiet(*a):
        return None

    world.worker.guard.slack = quiet  # type: ignore[method-assign]
    for u in ("U1", "U2"):
        await world.api.post(
            "/v1/webhooks/slack",
            **slack_event(
                "<@B> hi",
                user=u,
                team=team,
                type="app_mention",
                channel_type="channel",
                channel="C9",
                thread_ts="5.5",
            ),
        )
    await world.work()
    rows = await world.rows(
        "SELECT requested_by, surface, thread_id FROM sessions WHERE tenant_id = :t", t=owner.tenant_id
    )
    assert (
        {r["requested_by"] for r in rows} == {owner.id, max_.id}
        and {r["surface"] for r in rows} == {"shared"}
        and len({r["thread_id"] for r in rows}) == 1
    )


# ------------------------------------------------------------------ MCP


async def test_other_tools_can_use_the_agents_over_mcp(world: World):
    owner = await world.workspace()
    await world.agent(owner, "Scout")
    key = (await world.api.post("/v1/api-keys", json={"name": "laptop"}, headers=owner.everyday())).json()["key"]
    app = create_app(settings("api"), db=world.api_db, verifier=TokenVerifier(ISSUER, "console", keys=LocalKeys()))

    async def call(client, method: str, params: dict | None = None, token: str = key) -> httpx.Response:
        return await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
            headers={"authorization": f"Bearer {token}", "accept": "application/json, text/event-stream"},
        )

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://desk.test") as c:
            assert (await call(c, "tools/list", token="ak_nope_nope")).status_code == 401
            init = await call(
                c,
                "initialize",
                {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
            )
            assert init.status_code == 200, init.text
            tools = [t["name"] for t in (await call(c, "tools/list")).json()["result"]["tools"]]
            assert tools == ["list_agents", "start_task", "get_task"]  # and nothing that approves

            async def use(name: str, **args) -> dict:
                r = (await call(c, "tools/call", {"name": name, "arguments": args})).json()["result"]
                return (
                    json.loads(r["content"][0]["text"])
                    if not r.get("isError")
                    else {"error": r["content"][0]["text"]}
                )

            assert [a["name"] for a in await use("list_agents")] == ["Scout"]
            task = await use("start_task", agent="scout", title="Look", goal="look it up")
            world.models.script = [says("found it")]
            await world.work()
            assert await use("get_task", task_id=task["task_id"]) == {
                "status": "done",
                "answer": "found it",
                "waiting_for_approval": [],
            }
            assert "error" in await use("start_task", agent="nobody", title="x", goal="y")


async def test_an_api_key_cannot_reach_the_guard(world: World):
    owner = await world.workspace()
    key = (await world.api.post("/v1/api-keys", json={"name": "k"}, headers=owner.everyday())).json()["key"]
    assert (
        await world.guard.get("/guard/approvals", headers={"authorization": f"Bearer {key}"})
    ).status_code == 401
    [row] = await world.rows("SELECT key_hash FROM api_keys WHERE tenant_id = :t", t=owner.tenant_id)
    assert key not in row["key_hash"]


async def test_when_hundreds_look_at_once_some_come_back_and_nobody_who_sends_is_refused(
    world: World, monkeypatch
):
    import asyncio

    from app.web import http

    monkeypatch.setattr(http, "LOOKING_AT_ONCE", 5)
    owner = await world.workspace()
    looks = [world.api.get("/v1/me", headers=owner.everyday()) for _ in range(30)]
    sends = [
        world.api.post("/v1/memories", json={"content": f"fact {n}"}, headers=owner.everyday()) for n in range(8)
    ]
    got = await asyncio.gather(*looks, *sends)
    codes = [r.status_code for r in got[:30]]
    assert set(codes) == {200, 503} and [r.status_code for r in got[30:]] == [201] * 8
    refused = next(r for r in got if r.status_code == 503)
    assert refused.headers["retry-after"] == "2" and "again" in refused.json()["detail"]
    assert (
        await world.api.get("/v1/me", headers=owner.everyday())
    ).status_code == 200  # and then all is as before


async def test_a_database_that_is_gone_is_said_in_one_sentence(world: World, monkeypatch):
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.exc import TimeoutError as NoFreeConnection

    owner = await world.workspace()
    for gone in (OperationalError("SELECT secret", {}, Exception("host 10.0.0.5")), NoFreeConnection("QueuePool")):

        def fail(*a, gone=gone):
            raise gone

        with monkeypatch.context() as m:
            m.setattr(type(world.api_db), "_tx", fail)
            r = await world.api.get("/v1/me", headers=owner.everyday())
        assert r.status_code == 503 and "10.0.0.5" not in r.text and "secret" not in r.text
