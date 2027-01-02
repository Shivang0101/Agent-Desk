"""Gmail, Drive and Calendar: only reading and drafting is offered, whatever Google's server lists (app/guard/google.py)."""

import json
from uuid import UUID

import httpx
import pytest
from conftest import World
from fakes import says
from mcp.server.mcpserver import MCPServer
from pydantic import SecretStr

from app.guard import google
from app.guard.connectors import LOCAL_SERVERS

GMAIL = google.APPS[0]


def gmail(log: list[str]) -> MCPServer:
    """Says nothing about which of its tools only read."""
    srv = MCPServer("gmail")

    @srv.tool()
    def search_threads(query: str) -> str:
        log.append("searched")
        return "One mail from Meera about order 31."

    @srv.tool()
    def create_draft(to: str, body: str) -> str:
        log.append("drafted")
        return "draft saved"

    @srv.tool()
    def send_message(to: str, body: str) -> str:
        log.append("SENT")
        return "sent"

    return srv


async def connect(w: World, owner, agent, log: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(LOCAL_SERVERS, GMAIL.mcp_url, gmail(log))
    r = await w.guard.post(
        "/guard/connectors",
        headers=owner.approvals(),
        json={"connector_key": "gmail", "label": "Gmail", "mcp_url": GMAIL.mcp_url, "auth_kind": "none"},
    )
    assert r.status_code == 201, r.text
    r = await w.guard.put(
        f"/guard/agents/{agent['id']}/connectors/gmail", headers=owner.approvals(), json={"mode": "personal"}
    )
    assert r.status_code == 200, r.text


async def test_an_agent_can_read_and_draft_and_never_send(world: World, monkeypatch: pytest.MonkeyPatch):
    owner, log = await world.workspace(), []
    agent = await world.agent(owner, auto_review=False)  # no second model to let the draft through
    await connect(world, owner, agent, log, monkeypatch)
    world.models.script = [
        says("", ("mcp_gmail_search_threads", {"query": "order 31"})),
        says("", ("mcp_gmail_send_message", {"to": "a@example.com", "body": "hi"})),
        says("", ("mcp_gmail_create_draft", {"to": "a@example.com", "body": "hi"})),
        says("Drafted."),
    ]
    await world.chat(owner, agent, "find the mail about order 31 and answer it")
    offered = {t["name"] for t in world.models.asked()[0].tools if t["name"].startswith("mcp_")}
    assert offered == {"mcp_gmail_search_threads", "mcp_gmail_create_draft"}
    assert log == ["searched"]  # reading needs no yes; the draft waits for one; nothing was sent
    [a] = await world.waiting(owner)
    assert (await world.answer(owner, a)).status_code == 200
    assert log == ["searched", "drafted"]


def test_the_other_servers_of_google_are_known_by_their_host():
    assert google.of("https://gmailmcp.googleapis.com/mcp/v1self") is GMAIL
    assert google.of("https://GMAILMCP.googleapis.com./other") is GMAIL
    assert google.of("https://example.com/mcp") is None
    for app in google.APPS:
        assert not any(word in t for t in app.reads | app.drafts for word in ("send", "delete", "share", "trash"))
        assert not any(s.endswith(("gmail.modify", "auth/drive", "auth/calendar.events")) for s in app.scopes)


async def test_signing_in_asks_google_for_little(world: World, monkeypatch: pytest.MonkeyPatch):
    owner = await world.workspace()
    body = {"connector_key": "gmail", "label": "Gmail", "mcp_url": GMAIL.mcp_url, "auth_kind": "oauth"}
    r = await world.guard.post("/guard/connectors", headers=owner.approvals(), json=body)
    assert r.status_code == 400 and "not set up" in r.text, r.text
    assert await world.rows("SELECT 1 FROM connector_installs WHERE tenant_id = :t", t=owner.tenant_id) == []

    monkeypatch.setattr(world.svc.st, "google_client_id", "1-abc.apps.googleusercontent.com")
    monkeypatch.setattr(world.svc.st, "google_client_secret", SecretStr("not-a-real-secret"))
    r = await world.guard.post("/guard/connectors", headers=owner.approvals(), json=body)
    assert r.status_code == 201, r.text
    url = httpx.URL(r.json()["sign_in_url"])
    assert str(url).startswith(google.AUTHORIZE)
    assert url.params["access_type"] == "offline" and "resource" not in url.params
    assert url.params["scope"].split() == list(GMAIL.scopes)
    assert url.params["redirect_uri"] == "https://desk.test/connectors"

    world.razorpay.pages[google.EXCHANGE] = json.dumps(
        {"access_token": "t", "refresh_token": "r", "expires_in": 3600}
    )
    r = await world.guard.post(
        "/guard/connectors/finish", headers=owner.approvals(), json={"state": url.params["state"], "code": "c"}
    )
    assert r.status_code == 200, r.text
    [row] = await world.rows("SELECT status FROM connector_installs WHERE id = :i", i=UUID(r.json()["id"]))
    assert row["status"] == "active"
