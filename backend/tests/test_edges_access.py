"""Every address, with the wrong workspace and with input nobody expected; and schedules around the world."""

import re
import time
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from conftest import World
from fakes import says
from fastapi.routing import APIRoute

from app import documents, schedules
from app.guard.web import html_to_text
from app.text import timezone

PUBLIC = {
    "/healthz",
    "/readyz",
    "/v1/webhooks/slack",
    "/mcp",
    "/guard/invitations/look",
    "/guard/invitations/spend",
}
# The two under invitations need no sign-in: the long code in the link is the secret (test_company.py has their rules).


def app_of(client):
    return client._transport.app


def routes(app):
    """Every address people can call: (method, path)."""
    found = []

    def walk(rs, prefix=""):
        for r in rs:
            if isinstance(r, APIRoute):
                found.extend((m, r.path) for m in sorted(r.methods - {"HEAD"}))
            elif hasattr(r, "original_router"):
                walk(r.original_router.routes)

    walk(app.routes)
    return [(m, p) for m, p in dict.fromkeys(found) if p not in PUBLIC]


async def furnished(w: World) -> tuple:
    """A workspace with one of everything. Returns its owner and the id behind every kind of path parameter."""
    owner = await w.workspace()
    money = await w.money(owner)
    agent = await w.agent(owner)
    friend = await w.add_member(owner, "member")
    w.models.script = [says("", ("pay_vendor", {"payee": "Paper Co", "amount": 5, "purpose": "x"}))]
    thread = await w.chat(owner, agent, "secret plans")
    [a] = await w.waiting(owner)
    h, ev = owner.approvals(), owner.everyday()
    req = await w.guard.post(
        "/guard/payments/requests", headers=h, json={"customer": "Asha", "amount": 10, "description": "Logo"}
    )
    rule = await w.guard.post("/guard/rules", headers=h, json={"effect": "deny", "tool_pattern": "zzz"})
    con = await w.guard.post(
        "/guard/connectors",
        headers=h,
        json={"connector_key": "crm", "label": "CRM", "mcp_url": "https://crm.example/mcp", "auth_kind": "none"},
    )
    sched = await w.api.post(
        "/v1/schedules",
        headers=ev,
        json={"agent_id": agent["id"], "name": "s", "cron": "0 9 * * *", "prompt": "p"},
    )
    await w.api.put("/v1/skills/secret-skill", headers=ev, json={"description": "d", "body": "b1b2b3"})
    await w.api.post("/v1/api-keys", headers=ev, json={"name": "k"})
    key = (await w.api.get("/v1/api-keys", headers=ev)).json()[0]["id"]
    t = {"t": owner.tenant_id, "a": agent["id"], "m": owner.id}
    [mem] = await w.rows(
        "INSERT INTO memories (tenant_id, agent_id, member_id, content) VALUES (:t, CAST(:a AS uuid), :m, 'x') RETURNING id",
        **t,
    )
    [alert] = await w.rows(
        "INSERT INTO alerts (tenant_id, kind, detail) VALUES (:t, 'x', 'y') RETURNING id", t=t["t"]
    )
    [grant] = await w.rows(
        "INSERT INTO grants (tenant_id, agent_id, member_id, tool_name, destination, scope) "
        "VALUES (:t, CAST(:a AS uuid), :m, 'x', '*', 'always') RETURNING id",
        **t,
    )
    [proposal] = await w.rows(
        "INSERT INTO memory_proposals (id, tenant_id, member_id, content) VALUES (gen_random_uuid(), :t, :m, 'y') RETURNING id",
        t=t["t"],
        m=t["m"],
    )
    team = await w.guard.post("/guard/teams", headers=h, json={"name": "Sales", "manager_id": str(friend.id)})
    c = await w.api.post("/v1/customers", headers=ev, json={"name": "Asha", "email": "asha@example.com"})
    ticket = {"customer_id": c.json()["id"], "subject": "secret plans", "text": "b1b2b3"}
    await w.api.post("/v1/tickets", headers=ev, json=ticket)
    reply = await w.rows(
        "INSERT INTO ticket_messages (tenant_id, ticket_id, kind, text) SELECT tenant_id, id, 'reply', 'x' FROM tickets WHERE tenant_id = :t RETURNING id",
        t=t["t"],
    )
    todo = await w.api.post("/v1/todos", headers=ev, json={"title": "secret plans"})
    first = str(date.today() + timedelta(weeks=3))
    leave = await w.api.post(
        "/v1/leave",
        headers=ev,
        json={"first_day": first, "last_day": str(date.today() + timedelta(weeks=3, days=4))},
    )
    doc = await w.api.post(
        "/v1/documents",
        headers=ev,
        params={"title": "secret plans", "file_name": "a.md"},
        content=b"# b1b2b3\n\nsecret plans",
    )
    assert await documents.read_new(w.worker_db)
    room = await w.api.post(
        "/v1/rooms", headers=ev, json={"name": "secret plans", "people": [str(friend.id)], "agents": [agent["id"]]}
    )
    await w.api.post(f"/v1/rooms/{room.json()['id']}/messages", headers=ev, json={"text": "secret plans"})
    steps = [{"title": "secret plans", "who": "me"}, {"title": "b1b2b3", "who": "Max", "after": [1]}]
    job = await w.api.post("/v1/jobs", headers=ev, json={"title": "secret plans", "steps": steps})
    await w.work()
    check = await w.api.post(
        "/v1/checks",
        headers=ev,
        json={"agent_id": agent["id"], "question": "secret plans", "must_say": ["b1b2b3"]},
    )
    w.models.script = [lambda req: says("Asha")]
    await w.work()
    body = {"name": agent["name"], "instructions": "secret plans", "visibility": "workspace"}
    draft = (await w.api.put(f"/v1/agents/{agent['id']}", headers=ev, json=body)).json()["draft"]
    await w.work()
    [run] = await w.rows("SELECT id FROM check_runs WHERE draft_id = CAST(:d AS uuid)", d=draft)
    [result] = await w.rows("SELECT id FROM check_results WHERE run_id = :r", r=run["id"])
    [payee] = [str(r["id"]) for r in await w.rows("SELECT id FROM payees WHERE tenant_id = :t", **t)]
    [limit] = [str(r["id"]) for r in await w.rows("SELECT id FROM payment_limits WHERE tenant_id = :t", **t)]
    return owner, {
        "agent_id": agent["id"], "member_id": str(friend.id), "thread_id": thread, "session_id": a["session_id"],
        "approval_id": a["id"], "request_id": req.json()["id"], "rule_id": rule.json()["id"], "install_id": con.json()["id"],
        "schedule_id": sched.json()["id"], "key_id": key, "memory_id": str(mem["id"]), "alert_id": str(alert["id"]),
        "grant_id": str(grant["id"]), "payee_id": payee, "limit_id": limit, "account_id": money["razorpay"], "payout_id": str(uuid4()),
        "name": "secret-skill", "key": "crm", "state": "off", "list_name": "leads", "row_id": str(uuid4()),
        "token": "x" * 32, "team_id": team.json()["id"], "answer": "yes", "proposal": str(proposal["id"]),
        "customer_id": c.json()["id"], "number": 1, "message_id": str(reply[0]["id"]), "todo_id": todo.json()["id"],
        "leave_id": leave.json()["id"], "document_id": doc.json()["id"], "assignee_id": str(friend.id), "owner_id": str(friend.id),
        "room_id": room.json()["id"], "job_id": job.json()["id"], "place": room.json()["id"], "kind": "rooms", "do": "pause",
        "check_id": check.json()["id"], "draft_id": draft, "run_id": str(run["id"]), "result_id": str(result["id"]),
    }  # fmt: skip


def example(schema: dict, defs: dict, ids: dict, name: str = ""):
    """A value that fits a JSON schema, using the other workspace's ids where a field asks for one."""
    if "$ref" in schema:
        return example(defs[schema["$ref"].rsplit("/", 1)[1]], defs, ids, name)
    for k in ("anyOf", "oneOf"):
        if k in schema:
            return example(schema[k][0], defs, ids, name)
    if "enum" in schema:
        return schema["enum"][0]
    match schema.get("type"):
        case "object":
            return {k: example(v, defs, ids, k) for k, v in schema.get("properties", {}).items()}
        case "array":
            return [example(schema["items"], defs, ids, name)]
        case "integer" | "number":
            return 5
        case "boolean":
            return True
        case "null":
            return None
    if schema.get("format") == "date":
        return "2027-03-01"
    if schema.get("format") == "uuid":
        return ids.get(name) or str(uuid4())
    known = {
        "cron": "0 9 * * *", "timezone": "UTC", "currency": "INR", "mcp_url": "https://x.example/mcp",
        "connector_key": "crm", "team_id": "T123456", "fund_account_id": "fa_1234", "digest": "0" * 64,
        "decision": "deny", "hosts": "a.example", "main": "openai:gpt-6.2-sol", "key_id": "rzp_test_abcdefgh123456",
    }  # fmt: skip
    return known.get(name, "Example words"[: schema.get("maxLength", 50)])


async def bodies(client) -> dict:
    """(method, path) -> the schema of its body, from the service's own description."""
    spec = app_of(client).openapi()
    defs = spec.get("components", {}).get("schemas", {})
    out = {}
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            if content := op.get("requestBody"):
                out[method.upper(), path] = content["content"]["application/json"]["schema"]
    return {"defs": defs, **out}


async def test_no_address_shows_or_changes_another_workspace(world: World):
    owner, ids = await furnished(world)
    stranger = await world.workspace("Elsewhere")
    await world.agent(stranger, "Mine")
    tables = "agents members threads messages schedules skills api_keys memories alerts grants policy_rules approvals payouts payment_requests payment_accounts payment_limits payees connector_installs agent_connectors slack_links refunds list_rows drills teams memory_proposals documents document_files document_pieces customers tickets ticket_messages discounts todos leave_requests rooms room_people room_agents jobs job_steps job_log checks agent_drafts check_runs check_results check_settings events sessions invites".split()

    async def snapshot():
        return {
            t: await world.rows(
                f"SELECT md5(string_agg(x::text, '|' ORDER BY x::text)) AS h FROM {t} x WHERE tenant_id = :t",
                t=owner.tenant_id,
            )
            for t in tables
        }

    before, checked = await snapshot(), 0
    for client, headers in ((world.api, stranger.everyday()), (world.guard, stranger.approvals())):
        spec = await bodies(client)
        for method, path in routes(app_of(client)):
            if path.startswith(("/internal", "/guard/pay/", "/guard/webhooks")):
                continue
            url = re.sub(r"\{(\w+)\}", lambda m: str(ids[m[1]]), path)
            body = example(spec[method, path], spec["defs"], ids) if (method, path) in spec else None
            r = await client.request(method, url, json=body, headers=headers)
            checked += 1
            assert r.status_code < 500 or r.status_code == 502, f"{method} {path}: {r.text}"
            if "{" in path and "{name}" not in path and "{list_name" not in path:
                assert r.status_code in (400, 403, 404, 409, 422), (
                    f"{method} {path}: {r.status_code} {r.text[:200]}"
                )
            for secret in (
                "secret plans",
                "b1b2b3",
                "Asha",
                ids["thread_id"],
                ids["request_id"],
                str(owner.id),
            ):
                assert secret not in r.text or secret in url or secret in str(body), (
                    f"{method} {path} shows {secret}"
                )
        # and asking for the other workspace by name does not help either
        r = await client.get(
            "/v1/me" if client is world.api else "/guard/me",
            headers=headers | {"x-workspace": str(owner.tenant_id)},
        )
        assert r.status_code == 403
    assert checked > 60 and await snapshot() == before
    for table in ("policy_rules", "payment_limits", "schedules", "threads", "sessions"):  # nor point at it
        assert not await world.rows(
            f"SELECT 1 FROM {table} WHERE tenant_id = :t AND agent_id = CAST(:a AS uuid)",
            t=stranger.tenant_id,
            a=ids["agent_id"],
        ), table


async def test_every_address_needs_a_sign_in(world: World):
    for client in (world.api, world.guard):
        for method, path in routes(app_of(client)):
            if path.startswith(("/guard/pay/", "/guard/webhooks")):
                continue
            url = re.sub(r"\{\w+\}", str(uuid4()), path)
            r = await client.request(method, url, json={})
            if path in ("/v1/practice", "/v1/practice/robberies", "/v1/practice/{session_id}"):
                assert r.status_code in (200, 404, 422), (
                    path
                )  # the game for visitors; test_practice.py has its rules
                continue
            if path == "/v1/practice/answers":
                assert r.status_code == 200, path  # the published score, about a made-up company
                continue
            assert r.status_code == 401, f"{method} {path}: {r.status_code}"


ODD = [
    "\u0000",
    "a\ud800b",
    "",
    " ",
    "x" * 60_000,
    "'; DROP TABLE agents; --",
    "💸" * 50,
    -1,
    0,
    10**30,
    1e308,
    None,
    [],
    {},
    True,
    ["\u0000"],
    str(uuid4()),
]


async def test_odd_input_is_refused_and_never_crashes(world: World):
    """Each field of each body in turn gets each odd value. Anything is fine except a 5xx."""
    owner, ids = await furnished(world)
    bad, checked = [], 0
    for client, headers in ((world.api, owner.everyday()), (world.guard, owner.approvals())):
        spec = await bodies(client)
        for (method, path), schema in [(k, v) for k, v in spec.items() if k != "defs"]:
            if path.startswith("/internal"):
                continue
            url = re.sub(r"\{(\w+)\}", lambda m: str(ids[m[1]]), path)
            good = example(schema, spec["defs"], ids)
            tries = [*ODD, *({**good, field: odd} for field in good for odd in ODD)]
            for body in tries:
                raw = __import__("json").dumps(body).encode()
                r = await client.request(
                    method, url, content=raw, headers=headers | {"content-type": "application/json"}
                )
                checked += 1
                if r.status_code >= 500 and r.status_code not in (502, 503):
                    bad.append(f"{method} {path} {raw[:120]}")
    assert not bad, "\n".join(sorted(set(bad))[:40]) + f"\n({len(bad)} of {checked})"


async def test_odd_addresses_and_headers(world: World):
    owner = await world.workspace()
    for path in (
        "/v1/agents/not-an-id",
        "/v1/audit?before=99999999999999999999999",
        "/v1/sessions?kind=%00",
        "/v1/threads?agent_id=x",
        "/v1/threads/%00/messages",
    ):
        assert (await world.api.get(path, headers=owner.everyday())).status_code in (404, 422), path
    for extra in (
        {"x-workspace": "nonsense"},
        {"x-workspace": "é".encode()},
        {"authorization": "Bearer é".encode()},
        {"authorization": "Bearer a.b.c"},
        {"authorization": "Bearer ak_"},
        {"authorization": b"Bearer ak_\x00"},
    ):
        for client, path in ((world.api, "/v1/me"), (world.guard, "/guard/me")):
            h = owner.everyday() if client is world.api else owner.approvals()
            assert (await client.get(path, headers=h | extra)).status_code in (401, 403), extra
    r = await world.api.post(
        "/v1/tasks", content=b"\xff\xfe{", headers=owner.everyday() | {"idempotency-key": "12345678"}
    )
    assert r.status_code in (400, 422)


async def test_a_sign_in_service_that_is_down_is_not_a_wrong_password(world: World, monkeypatch):
    import jwt

    owner = await world.workspace()
    verifier = app_of(world.api).state.verifier

    class Down:
        def get_signing_key_from_jwt(self, token):
            raise jwt.PyJWKClientConnectionError("cannot reach it")

    monkeypatch.setattr(verifier, "keys", Down())
    assert (
        await world.api.get("/v1/me", headers=owner.everyday())
    ).status_code == 503  # 401 would sign people out


async def test_an_archived_agent_gives_its_name_back(world: World):
    owner = await world.workspace()
    old = await world.agent(owner, "Ledger")
    r = await world.guard.put(
        f"/guard/agents/{old['id']}/status", json={"status": "archived"}, headers=owner.approvals()
    )
    assert r.status_code == 200
    new = await world.agent(owner, "Ledger")
    assert new["id"] != old["id"]
    r = await world.api.post("/v1/agents", json={"name": "ledger"}, headers=owner.everyday())
    assert r.status_code == 409  # names are the way people and agents call each other


def test_a_hostile_page_cannot_keep_the_guard_busy():
    for piece in (
        "<!--",
        "<script",
        "<style>",
        "<",
        "<br",
        "&",
        "</p",
        "\n \n",
        '<a "',
        "<a '\">",
        "<a \">'",
        "<p x='>",
    ):
        started = time.perf_counter()
        html_to_text(piece * (2_000_000 // len(piece)))
        assert time.perf_counter() - started < 3, piece
    page = "<html><head><title>T</title><style>p{}</style><script>evil('<b>')</script></head><body><p>One &amp; two</p><!-- no --><div>Three<br>four</div><svg><text>no</text></svg></body>"
    assert html_to_text(page).split() == ["T", "One", "&", "two", "Three", "four"]


# ------------------------------------------------------------------ schedules


@pytest.mark.parametrize(
    "cron, ok",
    [
        ("0 9 * * *", True),
        ("0 9 29 2 *", True),
        ("0 9 31 2 *", False),  # there is no 31 February
        ("*/15 * * * *", True),
        ("*/14 * * * *", False),
        ("0,5 9 * * *", False),
        ("55 23,0 * * *", True),
        ("50,0 23,0 * * *", False),
        ("@daily", False),
        ("0 9 * * * *", False),
        ("H 9 * * *", False),
        ("0 9 * * fri#5", True),
        ("99 9 * * *", False),
        ("", False),
    ],
)
@pytest.mark.parametrize("now", ["2026-12-25T09:02:00", "2026-12-25T08:59:00", "2026-12-25T23:55:30"])
def test_which_schedules_are_accepted_does_not_depend_on_the_time_of_day(monkeypatch, cron, ok, now):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(now).replace(tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr(schedules, "datetime", Clock)
    assert (schedules.check(cron, "UTC") is None) == ok


def test_nine_in_the_morning_stays_nine_when_the_clocks_change():
    from zoneinfo import ZoneInfo

    for zone, first in (
        ("America/New_York", (2027, 3, 12)),
        ("Europe/London", (2027, 3, 26)),
        ("Europe/London", (2027, 10, 29)),
        ("Asia/Kolkata", (2027, 3, 12)),
        ("Australia/Lord_Howe", (2027, 4, 2)),
    ):
        at = datetime(*first, tzinfo=UTC)
        days = []
        for _ in range(5):
            at = schedules.next_run("0 9 * * *", zone, at)
            days.append(at.astimezone(ZoneInfo(zone)))
        assert [d.hour for d in days] == [9] * 5, zone
        assert [(b.date() - a.date()).days for a, b in zip(days, days[1:], strict=False)] == [1] * 4, zone


def test_a_time_that_does_not_exist_or_exists_twice():
    # New York, 14 March 2027: 02:30 is skipped. 7 November 2027: 01:30 happens twice.
    at, runs = datetime(2027, 3, 13, 0, tzinfo=UTC), []
    for _ in range(3):
        at = schedules.next_run("30 2 * * *", "America/New_York", at)
        runs.append(at)
    assert timedelta(hours=20) < runs[1] - runs[0] < timedelta(hours=26) and runs[2] - runs[1] < timedelta(
        hours=26
    )
    at, runs = datetime(2027, 11, 6, 12, tzinfo=UTC), []
    for _ in range(2):
        at = schedules.next_run("30 1 * * *", "America/New_York", at)
        runs.append(at)
    assert runs[1] - runs[0] > timedelta(hours=20)  # once that night, not twice


def test_old_time_zone_names_from_browsers():
    assert timezone("Asia/Calcutta") == "Asia/Kolkata" and timezone("Europe/Kiev") == "Europe/Kyiv"
    for bad in ("Nowhere/City", "", "../../etc/passwd", "Asia"):
        with pytest.raises(ValueError):
            timezone(bad)


async def test_the_browsers_time_zone_is_accepted_everywhere(world: World):
    owner = await world.workspace()
    agent = await world.agent(owner)
    r = await world.api.post(
        "/v1/schedules",
        headers=owner.everyday(),
        json={
            "agent_id": agent["id"],
            "name": "s",
            "cron": "0 9 * * *",
            "prompt": "p",
            "timezone": "Asia/Calcutta",
        },
    )
    assert r.status_code == 201 and r.json()["timezone"] == "Asia/Kolkata"
    r = await world.api.patch(
        "/v1/me", headers=owner.everyday(), json={"display_name": "O", "timezone": "Asia/Calcutta"}
    )
    assert r.status_code == 200


async def test_one_broken_schedule_does_not_stop_the_others(world: World):
    owner = await world.workspace()
    agent = await world.agent(owner)
    for name in ("broken", "fine"):
        r = await world.api.post(
            "/v1/schedules",
            headers=owner.everyday(),
            json={"agent_id": agent["id"], "name": name, "cron": "0 9 * * *", "prompt": name},
        )
        assert r.status_code == 201
    await world.run_sql(
        "UPDATE schedules SET next_run_at = now() - interval '1 minute', cron = CASE WHEN name = 'broken' THEN '0 9 31 2 *' ELSE cron END "
        "WHERE tenant_id = :t",
        t=owner.tenant_id,
    )
    await schedules.fire_due(world.worker_db)
    await world.work()
    rows = await world.rows(
        "SELECT name, enabled, last_run_at IS NOT NULL AS ran FROM schedules WHERE tenant_id = :t ORDER BY name",
        t=owner.tenant_id,
    )
    assert [(r["name"], r["enabled"], r["ran"]) for r in rows] == [("broken", False, False), ("fine", True, True)]
