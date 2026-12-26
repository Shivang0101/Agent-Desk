"""Every address the console calls exists in the api or the guard, with that method."""

import re
from pathlib import Path

import pytest
from conftest import World

CONSOLE = Path(__file__).parents[2] / "console"


@pytest.mark.skipif(not CONSOLE.exists(), reason="the console is not next to the backend")
async def test_console_calls_exist(world: World):
    known = {
        (m, re.sub(r"\{[^}]+\}", "*", path))
        for client in (world.api, world.guard)
        for path, item in client._transport.app.openapi()["paths"].items()
        for m in item
    }  # type: ignore[attr-defined]
    text = "\n".join(p.read_text() for d in ("app", "components", "lib") for p in (CONSOLE / d).rglob("*.ts*"))
    text = text.replace("${base}", "/guard/pay/${token}").replace("(base)", "(`/guard/pay/${token}`)")
    text = re.sub(r"\$\{(?:[^{}]|\{[^}]*\})+\}", "*", text)  # ${anything} stands for one part of the address
    path = r'(?:"([^"]+)"|`([^`]+)`)'
    calls = [(m, a or b) for m, a, b in re.findall(rf'api(?:<[^(]*>)?\(\s*"([A-Z]+)",\s*{path}', text)]
    calls += [("GET", a or b) for a, b in re.findall(rf"useGet(?:<[^(]*>)?\(\s*(?:thread \? )?{path}", text)]
    calls += [
        ("POST" if '"POST"' in rest else "GET", a or b)
        for a, b, rest in re.findall(rf"[ =]call\({path}([^)]*)", text)
    ]
    calls += [(m or "POST", a or b) for a, b, m in re.findall(rf'save\({path}(?:, "([A-Z]+)")?', text)]
    assert len(calls) > 60
    missing = {(m, p) for m, p in calls if (m.lower(), p.split("?")[0]) not in known}
    assert not missing
