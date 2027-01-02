"""What was never read is not passed on as read.

A model that cannot open a page will sometimes write what is "on" it, and save that too. So the program keeps, for the request
at hand, the addresses that it names or that could not be opened. While one of them is unopened:
  - nothing is saved that says more than the person wrote and the pages that did open say;
  - an answer that quotes words which are nowhere in those is not shown;
  - every other answer says under it which address was not opened.
No AI is asked about any of this.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from app.db import Row, Tx
from app.text import usual

# With http or www in front, or a site's name with something after it: "example.com/ravi". A mail address is neither.
_ADDRESS = re.compile(
    r"(?<![\w@.-])(?:(?:https?://|www\.)[^\s<>\"'`\[\](){}]+|(?:[a-z0-9-]+\.)+(?:com|org|net|in|io|co|ai|dev|app|example)/[^\s<>\"'`\[\](){}]*)",
    re.IGNORECASE,
)
_QUOTED = re.compile(r"\"([^\"\n]{12,600})\"|“([^“”\n]{12,600})”")
# An app that is connected reads its own addresses.
_APPS = {"github.com": "github", "notion.so": "notion", "linear.app": "linear"}
LONG = 4  # a saved text of this many words is something that somebody "said" or a page "says"


def addresses(text: str) -> dict[str, str]:
    """The addresses in a text: a form to compare them by, and as they were written."""
    out: dict[str, str] = {}
    for found in _ADDRESS.findall(usual(text)):
        shown = found.rstrip(".,;:!?*_-")
        bare = re.sub(r"^(?:https?://)?(?:www\.)?", "", shown, flags=re.IGNORECASE).rstrip("/")
        host, slash, path = bare.partition("/")
        if "." in host:
            out.setdefault(host.lower() + slash + path, shown)
    return out


def _plain(text: str) -> str:
    return " ".join(re.sub(r"[*_`\"“”'‘’]", "", usual(text)).split()).casefold()


@dataclass
class Seen:
    unopened: list[str]  # as they were written
    read: (
        str  # everything that a person or another agent wrote in this work, and what tools gave that did not fail
    )

    def nowhere(self, text: str) -> bool:
        return _plain(text).strip(" .,;:!?") not in self.read

    def invented(self, text: str) -> bool:
        """Does it quote words that are nowhere in what was read?"""
        return any(self.nowhere(q) for a, b in _QUOTED.findall(usual(text)) if len((q := a or b).split()) >= LONG)

    def unfounded(self, values: Iterable[Any]) -> bool:
        return any(isinstance(v, str) and len(v.split()) >= LONG and self.nowhere(v) for v in values)

    def instead_of_an_answer(self) -> str:
        what = " and ".join(self.unopened)
        return (
            f"I could not open {what}, so I do not know what is there. My answer quoted words that I had not read, "
            "so it is not shown. Paste the text here and I will work from it."
        )

    def refusal(self) -> str:
        what = " and ".join(self.unopened)
        return (
            f"Not saved: {what} was not opened, and this says things that nobody wrote and that no page which did open says. "
            "Keep only what your human wrote or what you really read, and tell them that you could not open it."
        )


async def look(tx: Tx, sess: Row) -> Seen:
    # First only this request, which is small: almost all of them name no address and fail to open none.
    now = await tx.all(
        "SELECT type, payload FROM events WHERE session_id = :s AND seq > coalesce((SELECT max(seq) FROM events WHERE session_id = :s "
        "AND type IN ('delivered', 'stopped')), 0) AND (type IN ('user_message', 'agent_message') OR (type = 'tool_result' "
        "AND payload->>'name' = 'web_fetch' AND payload->>'is_error' = 'true') OR (type = 'tool_call' AND payload->>'name' = 'web_fetch')) ORDER BY seq",
        s=sess["id"],
    )
    asked: dict[str, str] = {}
    urls: dict[str, dict[str, str]] = {}
    failed: dict[str, str] = {}
    for e in now:
        p = e["payload"]
        if e["type"] == "tool_call":
            urls[p["call_id"]] = addresses(str(p["args"].get("url", "")))
        elif e["type"] == "tool_result":
            failed.update(urls.get(p["call_id"], {}))
        else:
            asked.update(addresses(str(p.get("text", ""))))
    if not asked and not failed:
        return Seen(unopened=[], read="")
    # Then everything that was read in this work, also by an agent that was asked for a part of it.
    events = await tx.all(
        "SELECT e.session_id, e.type, e.payload FROM events e JOIN sessions s ON s.id = e.session_id WHERE s.chain_id = :c "
        "AND e.type IN ('user_message', 'agent_message', 'note', 'tool_call', 'tool_result') ORDER BY e.created_at, e.seq",
        c=sess["chain_id"],
    )
    calls = {(e["session_id"], e["payload"]["call_id"]): e["payload"] for e in events if e["type"] == "tool_call"}
    opened: set[str] = set()
    apps: set[str] = set()
    read: list[str] = []
    for e in events:
        p = e["payload"]
        if e["type"] in ("user_message", "agent_message", "note"):
            read.append(str(p.get("text", "")))
        if e["type"] != "tool_result" or p.get("is_error"):
            continue
        read.append(str(p.get("content", "")))
        call = calls.get((e["session_id"], p.get("call_id")))
        name = str(p.get("name", ""))
        if call and name == "web_fetch":
            opened.update(addresses(str(call["args"].get("url", ""))))
        elif name.startswith("mcp_"):
            apps.add(name.split("_")[1])
    unopened = [
        shown
        for key, shown in (failed | asked).items()
        if key not in opened and _APPS.get(key.split("/")[0]) not in apps
    ]
    return Seen(unopened=unopened, read=_plain("\n".join(read)))
