"""The guest tour is a recording. It has to fit the program that shows it."""

import json
import os
import re
from pathlib import Path

import pytest
import tour
from conftest import World

FILE = Path(__file__).parents[2] / "console/lib/tour.json"


@pytest.fixture
async def now(world: World):
    who = await tour.play(world)
    await tour.spread(who)
    return await tour.write_down(world, who)


async def test_the_recording_fits_the_program(now):
    if os.environ.get("RECORD_TOUR"):
        FILE.write_text(json.dumps(now, ensure_ascii=False, separators=(",", ":")) + "\n", "utf-8")
    kept = json.loads(FILE.read_text("utf-8"))["answers"]
    assert tour.paths(kept) == tour.paths(now["answers"])
    # Everything the pages read by a fixed address has the same fields as today. A changed answer means: record it again.
    for path, got in now["answers"].items():
        if path in kept:
            assert _fields(kept[path]) == _fields(got), (
                f"{path} changed; run RECORD_TOUR=1 pytest tests/test_tour.py"
            )


def _fields(x):
    x = x[0] if isinstance(x, list) and x else x
    return sorted(x) if isinstance(x, dict) else type(x).__name__


def test_the_recording_holds_nothing_private():
    text = FILE.read_text("utf-8")
    assert not re.search(r"@(?!s\b)[a-z0-9-]+\.(com|in|org)\b", text)  # no real mail address
    assert "desk.test" not in text and "Bearer" not in text and "key_hash" not in text
    hosts = {h.rstrip(".") for h in re.findall(r"https?://([a-z0-9.-]+)", text)}
    real = {h for h in hosts if not h.endswith("example") and not h.endswith("example.com")}
    assert (
        real
        <= {"himalayas.app", "weworkremotely.com", "community.n8n.io", "api.githubcopilot.com"} | real_catalog()
    )
    assert len(text) < 400_000  # it is loaded by a visitor's phone


def real_catalog() -> set[str]:
    """The apps that anyone can connect; their addresses are in the program itself."""
    from app.guard.connectors import CATALOG

    return set(re.findall(r"https?://([a-z0-9.-]+)", json.dumps(CATALOG)))
