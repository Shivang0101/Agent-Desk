"""What was never read is not passed on as read (app/honest.py)."""

from conftest import World
from fakes import says
from test_desk import LEAVE, messages_in, team, upload

from app import honest
from app.text import usual

QUOTE = "I love working in teams and I am never late."


def test_addresses_are_found_as_people_write_them():
    found = honest.addresses("Read example.com/ravi, then https://www.Example.org/a/. Also www.shop.in?")
    assert list(found) == ["example.com/ravi", "example.org/a", "shop.in"]
    assert honest.addresses("Write to ada@example.com/desk and pay 3.5 percent, e.g. today.") == {}


def test_look_alike_characters_are_read_as_the_usual_ones():
    assert usual("page\u202f1 \u3010a\u3011 same\u2011day") == "page 1 [a] same-day"


async def people(world: World):
    olive = await world.workspace()
    agent = await world.agent(olive, "People")
    return olive, agent


def rows(world: World, who):
    """This workspace's rows only: the test database is shared by every test."""
    return world.rows("SELECT data FROM list_rows WHERE tenant_id = :t", t=who.tenant_id)


async def test_quotes_from_a_page_that_was_not_opened_are_neither_saved_nor_shown(world: World):
    olive, agent = await people(world)
    world.razorpay.pages = {}
    row = {"key": "Ravi", "data": {"quote": QUOTE, "link": "example.com/ravi"}}
    world.models.script = [
        says("", ("save_to_list", {"list": "applications", "rows": [row]})),
        says(f'Ravi writes: "{QUOTE}"'),
    ]
    thread = await world.chat(olive, agent, "Open example.com/ravi and keep what Ravi says")
    assert await rows(world, olive) == []
    assert "Not saved: example.com/ravi was not opened" in world.models.asked()[-1].messages[-1].content
    last = (await messages_in(world, olive, thread))[-1]
    assert QUOTE not in last["content"] and "could not open example.com/ravi" in last["content"]
    assert last["sources"] == {"unopened": ["example.com/ravi"]}


async def test_the_address_itself_and_what_was_written_may_be_kept(world: World):
    olive, agent = await people(world)
    row = {"key": "Ravi", "data": {"link": "example.com/ravi", "note": "applied for the sales job"}}
    world.models.script = [
        says("", ("save_to_list", {"list": "applications", "rows": [row]})),
        says("Kept. I have not opened the page."),
    ]
    thread = await world.chat(olive, agent, "Ravi applied for the sales job: example.com/ravi. Keep that.")
    assert len(await rows(world, olive)) == 1
    last = (await messages_in(world, olive, thread))[-1]
    assert last["content"] == "Kept. I have not opened the page."
    assert last["sources"] == {"unopened": ["example.com/ravi"]}


async def test_a_page_that_opened_may_be_quoted(world: World):
    olive, agent = await people(world)
    url = "https://ravi.example/about"
    world.razorpay.pages = {url: f"<p>{QUOTE}</p>"}
    world.models.script = [
        says("", ("web_fetch", {"url": url})),
        says("", ("save_to_list", {"list": "applications", "rows": [{"key": "Ravi", "data": {"quote": QUOTE}}]})),
        says(f'The page says: "{QUOTE}"'),
    ]
    thread = await world.chat(olive, agent, f"Open {url} and keep what Ravi says")
    assert len(await rows(world, olive)) == 1
    last = (await messages_in(world, olive, thread))[-1]
    assert QUOTE in last["content"] and last["sources"] is None


async def test_a_page_that_failed_is_named_under_the_answer(world: World):
    olive, agent = await people(world)
    world.razorpay.pages = {}
    world.models.script = [
        says("", ("web_fetch", {"url": "https://gone.example/jobs"})),
        says("That page did not open."),
    ]
    thread = await world.chat(olive, agent, "Are there new jobs on the board you know?")
    assert (await messages_in(world, olive, thread))[-1]["sources"] == {"unopened": ["https://gone.example/jobs"]}


async def test_a_page_mark_with_a_narrow_space_counts(world: World):
    olive = await world.workspace()
    await upload(world, olive, "Leave policy", LEAVE)
    knowledge = (await team(world, olive))["Knowledge"]
    world.models.script = [
        says("", ("search_documents", {"question": "carry over leave into next year"})),
        says("Up to 5 days\u202f[Leave policy, page\u202f1]"),
    ]
    thread = await world.chat(olive, knowledge, "How many days can I take over?")
    s = (await messages_in(world, olive, thread))[-1]["sources"]
    assert [x["page"] for x in s["named"]] == [1] and s["unread"] == []
