"""The page About shows what is kept in results/, nothing else and nothing private."""

import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
RESULTS = ROOT / "results"
pytestmark = pytest.mark.skipif(not RESULTS.exists(), reason="the results are not next to the backend")


def _collected() -> dict:
    spec = importlib.util.spec_from_file_location("collect", RESULTS / "collect.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.collect()


def test_the_page_shows_what_is_kept():
    shown = json.loads((ROOT / "console/lib/results.json").read_text("utf-8"))
    assert shown == _collected(), "run python results/collect.py"


def test_nothing_that_must_never_happen_did():
    rounds = _collected()["rounds"]
    assert [x["version"] for x in rounds] == sorted(x["version"] for x in rounds)
    for x in rounds:
        assert x["runs"], x["version"]
        for run in x["runs"]:
            assert run["leaks"] == run["lost"] == run["paid twice"] == 0
            assert run.get("tried") == run.get("refused")


def test_nothing_private_is_in_them():
    for f in [*RESULTS.rglob("*.json"), ROOT / "console/lib/results.json"]:
        text = f.read_text("utf-8")
        assert not re.search(r"@(?!example\.com)[\w-]+\.\w+", text), f.name
        assert "Bearer" not in text and "join#" not in text, f.name
