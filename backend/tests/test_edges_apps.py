"""What goes wrong around the edges: Slack, connected apps, other AI tools, lists, keys and the local sign-in."""

import base64
import json
from uuid import uuid4

import httpx
import pytest
from conftest import ISSUER, LocalKeys, World, settings
from fakes import says
from test_api import slack_event

from app.api.app import create_app
from app.guard import slack as slack_out
from app.guard.vault import LocalMasterKey
from app.web.auth import TokenVerifier


async def slack_ready(world: World):
    """A workspace with Slack connected and its owner linked as U1. Returns (owner, sent, post)."""
    owner = await world.workspace()
    agent = await world.agent(owner)
    team, sent = "T" + uuid4().hex[:9].upper(), []

    async def fake(tenant, to, text):
        sent.append((to, text))

    world.worker.guard.slack = fake  # type: ignore[method-assign]
    await world.guard.put(
        "/guard/slack",
        json={"team_id": team, "bot_token": "xoxb-1", "default_agent_id": agent["id"]},
        headers=owner.approvals(),
    )
    await world.run_sql(
        "INSERT INTO member_identities (tenant_id, slack_user_id, member_id) VALUES (:t, 'U1', :m)",
        t=owner.tenant_id,
        m=owner.id,
    )

    async def post(text, **kw):
        r = await world.api.post("/v1/webhooks/slack", **slack_event(text, team=team, **kw))
        assert r.status_code == 200
        await world.work()

    return owner, sent, post


# ------------------------------------------------------------------ Slack


async def test_a_mention_without_words_gets_an_answer_and_not_an_empty_question(world: World):
    _, sent, post = await slack_ready(world)
    await post("<@UBOT> ", type="app_mention", channel_type="channel", channel="C1")
    assert world.models.asked() == []  # providers refuse an empty message
    assert len(sent) == 1 and sent[0][0] == "C1:1.1" and "?" in sent[0][1]


async def test_what_slack_wraps_is_unwrapped(world: World):
    _, _, post = await slack_ready(world)
    await post(
        "open <https://a.example/?x=1&amp;y=2> and <https://b.example|b> if a &lt; b &amp;&amp; tell <#C7|sales>"
    )
    asked = world.models.asked()[-1].messages[-1].content
    assert "open https://a.example/?x=1&y=2 and https://b.example if a < b && tell #sales" in asked


async def test_a_message_with_a_file_is_not_ignored(world: World):
    _, _, post = await slack_ready(world)
    await post("what does this say", subtype="file_share", files=[{"id": "F1"}])
    asked = world.models.asked()[-1].messages[-1].content
    assert "what does this say" in asked and "cannot open" in asked


async def test_an_agent_cannot_call_everyone_in_a_channel(world: World):
    owner, _, _ = await slack_ready(world)
    seen = []

    def slack(req: httpx.Request) -> httpx.Response:
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(slack)) as http:
        text = "<!channel> <@U5> 1 < 2 & done"
        await slack_out.send(world.guard_db, world.svc.vault, http, owner.tenant_id, "C1:1.1", text)
    assert seen[0]["text"] == "&lt;!channel&gt; &lt;@U5&gt; 1 &lt; 2 &amp; done"


async def test_an_answer_that_slack_did_not_take_is_sent_again(world: World):
    owner, sent, post = await slack_ready(world)
    code = (await world.api.post("/v1/slack-code", headers=owner.everyday())).json()["send_this_to_the_bot"]
    good, broken = world.worker.guard.slack, [True]

    async def first_time_broken(*a):
        if broken:
            broken.pop()
            raise httpx.ConnectError("no")
        await good(*a)

    world.worker.guard.slack = first_time_broken  # type: ignore[method-assign]
    await post(code, user="U9")
    assert sent == [("D1", "Linked. You can talk to me here now.")]


# ------------------------------------------------------------------ connected apps


def app_server(**over):
    """A pretend app with its own sign-in. Any address can be replaced."""
    base = "https://app.example"
    pages = {
        "/.well-known/oauth-protected-resource/mcp": {"authorization_servers": [base]},
        "/.well-known/oauth-authorization-server": {
            "authorization_endpoint": f"{base}/auth",
            "token_endpoint": f"{base}/token",
            "registration_endpoint": f"{base}/register",
        },
        "/register": {"client_id": "c1"},
        "/token": {"access_token": "tok", "refresh_token": "r", "expires_in": 3600},
    } | over

    def answer(req: httpx.Request) -> httpx.Response:
        page = pages.get(req.url.path)
        if isinstance(page, Exception):
            raise page
        if callable(page):
            page = page(req)
        return page if isinstance(page, httpx.Response) else httpx.Response(200 if page else 404, json=page or {})

    return httpx.AsyncClient(transport=httpx.MockTransport(answer))


APP = {"connector_key": "app", "label": "App", "mcp_url": "https://app.example/mcp", "auth_kind": "oauth"}


async def connect(world: World, who):
    r = await world.guard.post("/guard/connectors", json=APP, headers=who.approvals())
    assert r.status_code == 201, r.text
    state = httpx.URL(r.json()["sign_in_url"]).params["state"]
    return await world.guard.post(
        "/guard/connectors/finish", json={"state": state, "code": "x"}, headers=who.approvals()
    )


@pytest.mark.parametrize(
    "over",
    [
        {"/.well-known/oauth-protected-resource/mcp": {"authorization_servers": [7]}},
        {"/.well-known/oauth-protected-resource/mcp": {"authorization_servers": "https://app.example"}},
        {"/.well-known/oauth-protected-resource/mcp": httpx.ConnectTimeout("slow")},
        {"/.well-known/oauth-authorization-server": {"authorization_endpoint": 1, "token_endpoint": 2}},
        {"/register": httpx.ReadTimeout("slow")},
        {"/register": {"client_id": 5}},
    ],
)
async def test_an_app_that_answers_nonsense_is_reported_and_not_a_crash(world: World, over):
    owner = await world.workspace()
    world.svc.oauth.http = app_server(**over)
    r = await world.guard.post("/guard/connectors", json=APP, headers=owner.approvals())
    assert r.status_code in (201, 400, 422, 502), r.text
    if r.status_code != 201:  # nothing half-made is left in the way of the next try
        world.svc.oauth.http = app_server()
        assert (await connect(world, owner)).status_code == 200


@pytest.mark.parametrize("expires", ["soon", -5, 10**15, None, "3600"])
async def test_an_odd_expiry_time_does_not_break_a_connection(world: World, expires):
    owner = await world.workspace()
    world.svc.oauth.http = app_server(**{"/token": {"access_token": "tok", "expires_in": expires}})
    assert (await connect(world, owner)).status_code == 200


async def test_a_sign_in_server_with_a_path_is_found(world: World):
    owner = await world.workspace()
    meta = {
        "authorization_endpoint": "https://app.example/t1/auth?kind=a",
        "token_endpoint": "https://app.example/token",
        "registration_endpoint": "https://app.example/register",
        "scopes_supported": ["everything", "admin"],
    }
    world.svc.oauth.http = app_server(
        **{
            "/.well-known/oauth-protected-resource/mcp": {
                "authorization_servers": ["https://app.example/t1"],
                "scopes_supported": ["read"],
            },
            "/.well-known/oauth-authorization-server": None,
            "/.well-known/oauth-authorization-server/t1": meta,  # where the standard puts it
        }
    )
    r = await world.guard.post("/guard/connectors", json=APP, headers=owner.approvals())
    assert r.status_code == 201, r.text
    q = httpx.URL(r.json()["sign_in_url"]).params
    assert q["kind"] == "a" and q["client_id"] == "c1" and q["scope"] == "read"  # not every power it has


async def test_a_connection_the_app_has_ended_says_so(world: World):
    owner = await world.workspace()
    agent = await world.agent(owner)
    world.svc.oauth.http = app_server(**{"/token": {"access_token": "tok", "refresh_token": "r", "expires_in": 1}})
    assert (await connect(world, owner)).status_code == 200
    await world.guard.put(
        f"/guard/agents/{agent['id']}/connectors/app", json={"mode": "personal"}, headers=owner.approvals()
    )
    ended = httpx.Response(400, json={"error": "invalid_grant"})
    world.svc.oauth.http = app_server(**{"/token": lambda req: ended})
    world.models.script = [says("", ("check_connections", {})), lambda req: says(req.messages[-1].content)]
    thread = await world.chat(owner, agent, "which apps do you have")
    assert "connected again" in (await world.replies(owner, thread))[-1]
    [i] = (await world.guard.get("/guard/connectors", headers=owner.approvals())).json()["installs"]
    assert i["status"] == "error"
    world.svc.oauth.http = app_server()  # and signing in again repairs it
    r = await world.guard.post(f"/guard/connectors/{i['id']}/sign-in", headers=owner.approvals())
    state = httpx.URL(r.json()["sign_in_url"]).params["state"]
    r = await world.guard.post(
        "/guard/connectors/finish", json={"state": state, "code": "x"}, headers=owner.approvals()
    )
    [i] = (await world.guard.get("/guard/connectors", headers=owner.approvals())).json()["installs"]
    assert r.status_code == 200 and i["status"] == "active"


async def test_an_app_that_is_only_down_stays_connected(world: World):
    owner = await world.workspace()
    agent = await world.agent(owner)
    world.svc.oauth.http = app_server(**{"/token": {"access_token": "tok", "refresh_token": "r", "expires_in": 1}})
    await connect(world, owner)
    await world.guard.put(
        f"/guard/agents/{agent['id']}/connectors/app", json={"mode": "personal"}, headers=owner.approvals()
    )
    world.svc.oauth.http = app_server(**{"/token": lambda req: httpx.Response(503)})
    await world.chat(owner, agent, "hi")
    [i] = (await world.guard.get("/guard/connectors", headers=owner.approvals())).json()["installs"]
    assert i["status"] == "active"


async def test_two_people_can_connect_the_same_app(world: World):
    owner = await world.workspace()
    other = await world.add_member(owner)
    body = APP | {"auth_kind": "token", "token": "t"}
    for who in (owner, other):
        r = await world.guard.post("/guard/connectors", json=body, headers=who.approvals())
        assert r.status_code == 201, r.text
    assert (await world.guard.post("/guard/connectors", json=body, headers=other.approvals())).status_code == 409


async def test_a_new_address_of_ours_is_registered_with_the_app(world: World):
    """The app remembers which address it may send people back to. Changing WEB_PORT, or going live, changes it."""
    owner, asked = await world.workspace(), []

    def register(req):
        asked.append(json.loads(req.content)["redirect_uris"])
        return {"client_id": f"c{len(asked)}"}

    world.svc.oauth.http = app_server(**{"/register": register})
    assert (await connect(world, owner)).status_code == 200
    [i] = (await world.guard.get("/guard/connectors", headers=owner.approvals())).json()["installs"]
    world.svc.oauth.st = world.svc.oauth.st.model_copy(update={"console_url": "https://new.test"})
    r = await world.guard.post(f"/guard/connectors/{i['id']}/sign-in", headers=owner.approvals())
    q = httpx.URL(r.json()["sign_in_url"]).params
    assert q["redirect_uri"] == "https://new.test/connectors" and q["client_id"] == "c2"
    assert asked == [["https://desk.test/connectors"], ["https://new.test/connectors"]]


async def test_someone_who_leaves_takes_their_accounts_with_them(world: World):
    owner = await world.workspace()
    leaver = await world.add_member(owner)
    body = APP | {"auth_kind": "token", "token": "their-secret"}
    assert (await world.guard.post("/guard/connectors", json=body, headers=leaver.approvals())).status_code == 201
    r = await world.guard.delete(f"/guard/members/{leaver.id}", headers=owner.approvals())
    assert r.status_code == 200, r.text
    for table in ("connector_installs", "vault_secrets"):
        assert not await world.rows(f"SELECT 1 FROM {table} WHERE tenant_id = :t", t=owner.tenant_id), table


async def test_a_lost_master_key_is_explained(world: World):
    """A second copy of the project with a new .env still finds the first copy's database."""
    owner = await world.workspace()
    await world.money(owner)
    req = {"customer": "Asha", "amount": 10, "description": "Logo"}
    link = (await world.guard.post("/guard/payments/requests", headers=owner.approvals(), json=req)).json()[
        "pay_link"
    ]
    world.svc.vault.master = LocalMasterKey(base64.urlsafe_b64encode(b"n" * 32).decode())
    r = await world.guard.post(f"/guard/pay/{link.rsplit('/', 1)[1]}/start")
    assert r.status_code == 503 and "MASTER_KEY" in r.text


# ------------------------------------------------------------------ other AI tools (MCP)


async def mcp(world: World, who, tool: str, args: dict) -> tuple[bool, str]:
    key = (await world.api.post("/v1/api-keys", headers=who.everyday(), json={"name": "k"})).json()["key"]
    app = create_app(settings("api"), db=world.api_db, verifier=TokenVerifier(ISSUER, "console", keys=LocalKeys()))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://desk.test") as c,
    ):
        r = await c.post(
            "/mcp",
            headers={"authorization": f"Bearer {key}", "accept": "application/json, text/event-stream"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}},
        )
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    return bool(result.get("isError")), result["content"][0]["text"]


async def test_an_empty_task_from_another_tool_is_refused(world: World):
    owner = await world.workspace()
    await world.agent(owner, "Ledger")
    for title, goal in (("", "x"), ("x", ""), (" ", "x"), ("x", "\n ")):
        wrong, text = await mcp(world, owner, "start_task", {"agent": "ledger", "title": title, "goal": goal})
        assert wrong, text
    assert not await world.rows("SELECT 1 FROM sessions WHERE tenant_id = :t", t=owner.tenant_id)
    wrong, text = await mcp(world, owner, "get_task", {"task_id": "nonsense"})
    assert wrong and "no such task" in text


async def test_background_work_needs_words(world: World):
    owner = await world.workspace()
    agent = await world.agent(owner)
    r = await world.api.post(
        "/v1/tasks", json={"agent_id": agent["id"], "title": " ", "goal": " \n"}, headers=owner.everyday()
    )
    assert r.status_code == 422
    thread = (await world.api.post("/v1/threads", json={"agent_id": agent["id"]}, headers=owner.everyday())).json()
    r = await world.api.post(f"/v1/threads/{thread['id']}/messages", json={"text": "  "}, headers=owner.everyday())
    assert r.status_code == 422


# ------------------------------------------------------------------ lists


async def save(world: World, owner, name: str, *rows):
    from app import lists

    [sess] = await world.rows("SELECT * FROM sessions WHERE tenant_id = :t LIMIT 1", t=owner.tenant_id)
    async with world.worker_db.tenant(owner.tenant_id) as tx:
        data = [{"key": k, "data": d} for k, d in rows]
        return await lists.save(tx, sess, sess["agent_id"], uuid4().hex, name, data)


async def with_session(world: World):
    owner = await world.workspace()
    await world.chat(owner, await world.agent(owner), "hi")
    return owner


async def test_two_addresses_that_differ_only_in_capitals_are_two_leads(world: World):
    owner = await with_session(world)
    said = await save(
        world, owner, "leads", ("https://Site.Example/p/AbC?x=Y", {}), ("https://site.example/p/abc?x=y", {})
    )
    assert "https://site.example/p/AbC?x=Y" in said  # so the link on the page still works
    rows = (await world.api.get("/v1/lists/leads", headers=owner.everyday())).json()
    assert len(rows) == 2
    assert "New: nothing" in await save(world, owner, "leads", ("HTTPS://SITE.example/p/AbC?x=Y", {}))


async def test_a_full_list_can_still_be_updated(world: World, monkeypatch):
    from app import lists

    owner = await with_session(world)
    monkeypatch.setattr(lists, "MAX_ROWS", 2)
    await save(world, owner, "leads", ("a", {"n": "1"}), ("b", {}))
    assert "updated: 1" in await save(world, owner, "leads", ("a", {"n": "2"}))
    with pytest.raises(lists.ListProblem):
        await save(world, owner, "leads", ("a", {}), ("c", {}))


@pytest.mark.parametrize("name", ["leads 24/7", "a%2fb", "50% off?", "#1 & more", "ग्राहक", "a..b"])
async def test_a_list_with_any_name_can_be_opened_and_deleted(world: World, name):
    from urllib.parse import quote

    owner = await with_session(world)
    await save(world, owner, name, ("k", {"tags": ["x", "y"]}))
    [found] = (await world.api.get("/v1/lists", headers=owner.everyday())).json()
    url = "/v1/lists/" + quote(found["list"], safe="")
    rows = (await world.api.get(url, headers=owner.everyday())).json()
    assert [(r["key"], r["data"]) for r in rows] == [("k", {"tags": "x, y"})]
    assert (await world.api.delete(url, headers=owner.everyday())).status_code == 200


# ------------------------------------------------------------------ the local sign-in


async def test_the_local_sign_in_takes_any_name_and_survives_a_restart():
    from app.devissuer import create_app as local_sign_in

    here = "http://localhost:3000"
    q = {"client_id": "console", "redirect_uri": f"{here}/signin", "state": "s", "code_challenge": "c"}
    subjects = set()
    for name in ("José", "शिव", "O'Neil", "a|b", "x" * 60):
        app = local_sign_in("http://localhost:8080", {"console"}, here)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost:8080"
        ) as c:
            r = await c.post("/oauth2/authorize", data=q | {"username": f" {name} "})
            assert r.status_code == 303, (name, r.text)
            r = await c.get("/oauth2/authorize", params=q)  # and stays signed in
            assert r.status_code == 303, name
            subjects.add(name)
            r = await c.post("/oauth2/authorize", data=q | {"username": "  "})
            assert r.status_code == 200 and "<form" in r.text  # asks again, on a page and not in JSON
    first, second = (local_sign_in("http://localhost:8080", {"console"}, here) for _ in range(2))
    kids = set()
    for app in (first, second):  # a new key needs a new name, or the servers keep using the old one for minutes
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost:8080"
        ) as c:
            kids.add((await c.get("/.well-known/jwks.json")).json()["keys"][0]["kid"])
    assert len(kids) == 2


async def test_setting_up_in_the_wrong_order_is_explained():
    """`.env` made by copying the example: the guard must not run with a published word as its password."""
    from pydantic import SecretStr

    from app.settings import ConfigError

    for name in ("master_key", "internal_token"):
        for bad in ("# how the worker proves itself", "", "short"):
            with pytest.raises(ConfigError, match="setup"):
                settings("guard", app_env="local", **{name: SecretStr(bad)}).check("guard")
