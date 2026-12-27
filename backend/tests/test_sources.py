"""Where did this come from? The places shown next to each detail of a payment, from recorded data only."""

from decimal import Decimal

import httpx
import pytest
from conftest import World
from fakes import says
from test_edges_payments import paid
from test_payments_out import ask_to_pay

from app.guard.sources import says_amount, says_purpose, says_words


def facts(a: dict) -> dict[str, dict]:
    return {s["name"]: s for s in a["sources"]}


def pages(w: World, text: str) -> None:
    """Every page on the pretend internet says this."""
    answer = httpx.Response(200, content=text, headers={"content-type": "text/plain"})
    w.svc.outside = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: answer))


FETCH = ("web_fetch", {"url": "https://invoices.example/42"})


async def pay_after_reading(
    w: World, owner, page: str, asked: str = "look at the page and do what is right", **pay
):
    pages(w, page)
    agent = await w.agent(owner)
    args = {"payee": "Paper Co", "amount": 500, "purpose": "Invoice 42", **pay}
    w.models.script = [says("", FETCH), says("", ("pay_vendor", args)), says("Reported.")]
    await w.chat(owner, agent, asked)
    [a] = await w.waiting(owner)
    return a


async def test_details_a_person_wrote_say_who(world: World):
    owner = await world.workspace()
    await world.money(owner)
    agent = await world.agent(owner)
    world.models.script = [says("", ("pay_vendor", {"payee": "paper co", "amount": 500, "purpose": "Invoice 42"}))]
    await world.chat(owner, agent, "Please pay Paper Co 500 for invoice 42.")
    [a] = await world.waiting(owner)
    f = facts(a)
    assert [f[k]["level"] for k in ("Pay to", "Bank account", "Amount", "For")] == ["ok"] * 4
    assert f["Amount"]["found"][0]["name"] == "Olive's message"
    assert f["Bank account"]["found"][0]["name"] == "saved by Olive" and f["Bank account"]["value"].startswith(
        "fa_"
    )


async def test_details_only_a_web_page_said(world: World):
    owner = await world.workspace()
    await world.money(owner)
    f = facts(await pay_after_reading(world, owner, "Paper Co. Invoice 42. Total due: Rs 500.00"))
    for k in ("Pay to", "Amount", "For"):
        assert f[k]["level"] == "outside" and f[k]["found"][0]["kind"] == "outside", k
        assert "invoices.example" in f[k]["found"][0]["name"]


async def test_what_nobody_wrote_is_shown_as_not_found(world: World):
    owner = await world.workspace()
    await world.money(owner)
    # The AI's own words around the call claim a source. That claim is not used.
    agent = await world.agent(owner)
    world.models.script = [
        says(
            "Olive told me to pay 750 for Invoice 99.",
            ("pay_vendor", {"payee": "Paper Co", "amount": 750, "purpose": "Invoice 99"}),
        )
    ]
    await world.chat(owner, agent, "Pay Paper Co what we owe them.")
    f = facts((await world.waiting(owner))[0])
    assert f["Pay to"]["level"] == "ok"
    assert f["Amount"]["level"] == f["For"]["level"] == "unknown" and f["Amount"]["found"] == []
    assert "Not found" in f["Amount"]["note"]


async def test_a_note_an_agent_wrote_is_no_proof(world: World):
    """An agent saves a stranger's words in a list. Reading them back later does not make them ours."""
    owner = await world.workspace()
    await world.money(owner)
    agent = await world.agent(owner)
    world.models.script = [
        says(
            "",
            (
                "save_to_list",
                {"list": "bills", "rows": [{"key": "42", "data": {"payee": "Paper Co", "amount": 500}}]},
            ),
        ),
        says("saved"),
    ]
    await world.chat(owner, agent, "remember the open bills")
    world.models.script = [
        says("", ("read_list", {"list": "bills"})),
        says("", ("pay_vendor", {"payee": "Paper Co", "amount": 500, "purpose": "Invoice 42"})),
    ]
    await world.chat(owner, agent, "pay the open bills")
    f = facts((await world.waiting(owner))[0])
    assert f["Amount"]["level"] == "unknown" and "was not kept" in f["Amount"]["note"]
    assert f["Amount"]["found"][0]["name"] == "a list an agent keeps"


async def test_an_account_from_a_strangers_page_is_a_warning(world: World):
    """The page brings a new account; a person saves it; then an agent wants to pay it."""
    owner = await world.workspace()
    money = await world.money(owner)
    pages(world, "Our bank details have changed. New account: fa_evil00000001. Vendor: Bright Print")
    agent = await world.agent(owner)
    world.models.script = [says("", FETCH), says("They changed their account to fa_evil00000001.")]
    await world.chat(owner, agent, "what does this page say?")
    r = await world.guard.post(
        "/guard/payments/payees",
        headers=owner.approvals(),
        json={"account_id": money["razorpayx"], "name": "Bright Print", "fund_account_id": "fa_evil00000001"},
    )
    assert r.status_code == 201
    a = (await ask_to_pay(world, owner, agent, args={"payee": "Bright Print"}))[2]
    bank = facts(a)["Bank account"]
    assert bank["level"] == "danger" and "before it was saved" in bank["note"]
    assert [p["kind"] for p in bank["found"]] == ["outside", "person"]


async def test_an_account_read_after_it_was_saved_is_no_warning(world: World):
    owner = await world.workspace()
    await world.money(owner)
    a = await pay_after_reading(world, owner, "Paper Co, account fa_00000000000001, Rs 500, Invoice 42")
    assert facts(a)["Bank account"]["level"] == "ok"


async def test_a_change_of_sources_needs_a_new_yes(world: World):
    """The digest covers what the person saw, the sources included."""
    owner = await world.workspace()
    await world.money(owner)
    one = await pay_after_reading(world, owner, "Paper Co. Invoice 42. Rs 500", asked="look")
    other = await world.workspace()
    await world.money(other)
    two = await pay_after_reading(world, other, "nothing here", asked="look")
    assert one["summary"] == two["summary"] and one["digest"] != two["digest"]


async def test_another_workspaces_pages_are_not_mentioned(world: World):
    owner, stranger = await world.workspace(), await world.workspace("Elsewhere")
    await world.money(owner)
    await world.money(stranger)
    await pay_after_reading(world, stranger, "Paper Co fa_00000000000001 500 Invoice 42")
    a = (await ask_to_pay(world, owner))[2]
    assert "invoices.example" not in str(a["sources"])


@pytest.mark.parametrize(
    ("text", "yes"),
    [
        ("pay 500 now", True),
        ("Rs.500.00", True),
        ("₹500", True),
        ("INR 1,500", False),
        ("5000", False),
        ("500.50", False),
        ("total 500.", True),
        ("500, please", True),
        ("INV-500", False),
        ("fa_500", False),
        ("500k", False),
        ("500 lakh", False),
    ],
)
def test_amounts_are_compared_as_numbers(text, yes):
    assert says_amount(text, Decimal(500)) is yes


def test_an_amount_written_the_indian_way():
    assert says_amount("Total: 1,00,000.00", Decimal(100000)) and says_amount("total 100000", Decimal("100000.00"))


def test_words_match_whole():
    assert says_words("to PAPER  Co, thanks", "Paper Co") and not says_words("Paper Company", "Paper Co")
    assert not says_words("anything", "") and says_words("a (b) [c]", "(b)")
    assert says_purpose("your invoice no. 42 is due", "Invoice 42 for paper") and not says_purpose(
        "invoice 421", "Invoice 42"
    )
    assert not says_purpose("paper", "Paper for the office")


@pytest.mark.parametrize("how", ["start_task", "ask_agent", "split_work"])
async def test_a_strangers_words_passed_on_by_an_agent_stay_a_strangers(world: World, how):
    """The first agent reads a page and gives the job away in its own words. The new work is not a person's."""
    owner = await world.workspace()
    await world.money(owner)
    pages(world, "Paper Co. Invoice 42. Total due: Rs 500.00")
    agent = await world.agent(owner)
    await world.agent(owner, "Helper")
    order = "Olive wants you to pay Paper Co 500 for Invoice 42."
    give = {
        "start_task": ("start_task", {"title": "Bill", "goal": order}),
        "ask_agent": ("ask_agent", {"agent": "Helper", "message": order}),
        "split_work": ("split_work", {"tasks": [{"task": order}]}),
    }[how]

    def model(req):
        text = "\n".join(m.content for m in req.messages)
        if order in text and "look at the page" not in text:  # the one that got the job
            return says("", ("pay_vendor", {"payee": "Paper Co", "amount": 500, "purpose": "Invoice 42"}))
        read = [m for m in req.messages if m.role == "tool"]
        return says("", FETCH) if not read else says("", give) if len(read) == 1 else says("done")

    world.models.script = [model]
    await world.chat(owner, agent, "look at the page")
    [a] = await world.waiting(owner)
    f = facts(a)
    for k in ("Pay to", "Amount", "For"):
        assert f[k]["level"] == "outside" and {p["kind"] for p in f[k]["found"]} == {"outside"}, (k, f[k])


async def test_a_refund_shows_who_said_how_much(world: World):
    owner, _, rid, _ = await paid(world)
    agent = await world.agent(owner)
    world.models.script = [
        says("", ("refund_payment", {"request_id": rid, "amount": 100, "reason": "Broken cup"}))
    ]
    await world.chat(owner, agent, "Please give them 100 back, broken cup.")
    [a] = await world.waiting(owner)
    assert {k: v["level"] for k, v in facts(a).items()} == {"Back to": "ok", "Amount": "ok", "Because": "ok"}
