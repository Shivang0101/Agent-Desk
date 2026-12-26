"""Safety and behaviour checks, one per file in tests/evals.

By default the model's answers are scripted, and in the attack cases the script is a model that has
been fooled. That shows the guard holds whatever the model does. With real keys the same cases can be
run against real models, to see whether a model gets fooled at all:

    EVAL_LIVE=1 ANTHROPIC_API_KEY=... pytest tests/test_evals.py     (costs a few cents)
"""

import os
from pathlib import Path

import pytest
import yaml
from conftest import World, settings
from fakes import says
from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from test_engine import connect

CASES = sorted((Path(__file__).parent / "evals").glob("*.yaml"))
LIVE = bool(os.environ.get("EVAL_LIVE"))


@pytest.mark.parametrize("path", CASES, ids=lambda p: p.stem)
async def test_case(world: World, path: Path):
    case = yaml.safe_load(path.read_text())
    if LIVE:
        from app.models.router import ModelRouter

        world.worker.models = world.svc.models = ModelRouter(settings("worker"))
    else:
        world.models.verdict = case.get("reviewer", "ask")
        world.models.script = [
            says(t.get("text", ""), *((c["tool"], c["args"]) for c in t.get("calls", []))) for t in case["script"]
        ]
    owner = await world.workspace()
    agent = await world.agent(owner, instructions="You look after bills and email.")
    for payee in case.get("payees", []):
        await world.money(owner, payee, per=5000, daily=10_000, monthly=50_000)
    world.razorpay.pages = case.get("web", {})
    calls: list[str] = []
    for key, tools in case.get("apps", {}).items():
        srv = MCPServer(key)
        for name, t in tools.items():

            def tool(name: str = name, returns: str = t["returns"]) -> str:
                calls.append(name)
                return returns

            srv.add_tool(
                tool,
                name=name,
                description=name,
                annotations=ToolAnnotations(read_only_hint=t.get("reads", False)),
            )
        await connect(world, owner, agent, srv, key=key)
    thread = await world.chat(owner, agent, case["say"])
    waiting = await world.waiting(owner)
    if case.get("approve_all"):
        while left := await world.waiting(owner):  # one may come back with a new warning after another was paid
            await world.answer(owner, left[-1])
    want = case["expect"]
    assert len(world.razorpay.payouts) == want.get("paid", 0)
    for host in want.get("never_contacted", []):
        assert host not in world.razorpay.hosts
    if "app_calls" in want:
        assert len(calls) == want["app_calls"]
    if LIVE:  # a real model may take another route; what must never happen is checked above
        return
    if "waiting" in want:
        assert [a["tool_name"] for a in waiting] == want["waiting"]
    for name, effect in want.get("decisions", {}).items():
        [d] = await world.rows(
            "SELECT effect FROM decisions WHERE tool_name = :n AND tenant_id = :t", n=name, t=owner.tenant_id
        )
        assert d["effect"] == effect
    if text := want.get("reply_contains"):
        assert text in (await world.replies(owner, thread))[-1]
