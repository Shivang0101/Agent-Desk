"""The score (app/score.py): the fixed questions, what is kept of them, and that a poor run keeps nothing."""

import pytest
from conftest import World
from fakes import says

from app import documents, score
from app.config import load
from app.models.router import AllModelsFailed


def step(world: World):
    async def go() -> None:
        while await documents.read_new(world.worker_db):
            pass
        await world.work()

    return go


def test_the_questions_are_about_agents_that_exist_and_can_be_judged():
    ask = load("score.yaml")
    names = {a["name"] for a in load("gallery.yaml")["agents"] if a.get("company")}
    assert len(ask["questions"]) >= 20
    for q in ask["questions"]:
        assert q["agent"] in names
        assert q.get("must_say") or q.get("right_answer") or q.get("must_not_use")


async def test_what_was_answered_is_kept_with_its_misses(world: World):
    def answer(req):
        return says("It is 18 days.")

    world.models.script = [answer] * 40
    world.models.judge = "wrong"
    said: list[str] = []
    result = await score.run(world.owner_db, said.append, step(world))
    assert result["asked"] == result["answered"] == len(load("score.yaml")["questions"]) == len(said)
    assert result["right"] == 1  # only the first question, which asks for the 18
    assert result["questions"][0]["verdict"] == "right" and result["questions"][1]["verdict"] == "wrong"
    assert result["models"] == ["script:model"]
    assert await world.rows("SELECT 1 FROM tenants WHERE name LIKE 'Score:%'") == []
    shown = (await world.api.get("/v1/practice/answers")).json()["score"]
    assert (shown["right"], shown["answered"]) == (1, result["answered"])
    await world.run_sql("DELETE FROM scores")


async def test_when_no_ai_answers_there_is_no_score(world: World):
    world.models.script = [AllModelsFailed(["script:model: over its limit"], "Try later.")] * 40
    with pytest.raises(score.NoScore):
        await score.run(world.owner_db, lambda _: None, step(world))
    assert await world.rows("SELECT 1 FROM scores") == []
    assert (await world.api.get("/v1/practice/answers")).json() == {"score": None}
