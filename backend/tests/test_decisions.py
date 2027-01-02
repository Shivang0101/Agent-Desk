"""The page Decisions shows what docs/decisions.md says."""

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).parents[2]


def _collected() -> dict:
    spec = importlib.util.spec_from_file_location("collect_decisions", ROOT / "docs/collect.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.collect()


def test_the_page_shows_what_the_file_says():
    shown = json.loads((ROOT / "console/lib/decisions.json").read_text("utf-8"))
    assert shown == _collected(), "run python docs/collect.py"


def test_every_decision_says_something():
    for part in _collected()["parts"]:
        assert part["text"] or part["entries"], part["title"]
        assert all(e["text"] for e in part["entries"]), part["title"]
