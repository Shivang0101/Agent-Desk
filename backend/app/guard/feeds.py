"""Feeds and long lists in JSON, cut down to what a model can read.

One job board's feed holds 120,000 characters. That is more than a free AI plan takes in a minute, and
most of it is the full text of adverts nobody asked for. An agent gets the newest entries, each field in
plain words and short, and opens the page of an entry it likes to read the rest.
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

ENTRIES, WORDS, LONG = 15, 200, 8_000


def shorten(raw: bytes, kind: str, plain: Callable[[str], str]) -> str | None:
    """The short version, or None when this is not a feed or a long list. `plain` turns HTML into words."""
    try:
        if "json" in kind:
            data = json.loads(raw) if len(raw) > LONG else None
            entries = _entries(data)
            text = json.dumps(_short(data, plain), ensure_ascii=False) if entries else ""
        else:
            entries = _feed(raw) if "xml" in kind or raw.lstrip()[:5] in (b"<?xml", b"<rss ", b"<feed") else []
            text = "\n".join(json.dumps(_short(e, plain), ensure_ascii=False) for e in entries[:ENTRIES])
    except (ValueError, ET.ParseError, RecursionError):
        return None  # broken: it is read as an ordinary page
    if not entries:
        return None
    return f"{min(len(entries), ENTRIES)} of {len(entries)} entries. Long texts are cut: open an entry's page to read it all.\n{text}"


def _entries(data: Any) -> list[Any]:
    """The longest list of things in the answer: most sources put it next to a few details about the page."""
    lists = [data] if isinstance(data, list) else list(data.values()) if isinstance(data, dict) else []
    return max((x for x in lists if isinstance(x, list) and x and isinstance(x[0], dict)), key=len, default=[])


def _feed(raw: bytes) -> list[dict[str, Any]]:
    """RSS and Atom. A feed that defines its own entities is not parsed: a few lines can grow to gigabytes."""
    if b"<!ENTITY" in raw or b"\0" in raw:
        return []
    out = []
    for e in ET.fromstring(raw).iter():  # noqa: S314 - entities are refused above
        if e.tag.rpartition("}")[2] in ("item", "entry"):
            entry: dict[str, Any] = {}
            for field in e:
                name, value = field.tag.rpartition("}")[2], "".join(field.itertext()).strip() or field.get("href")
                if value and value not in entry.values():  # the same address often comes as link and as guid
                    entry[name] = f"{entry[name]}, {value}" if name in entry else value
            out.append(entry)
    return out


def _short(v: Any, plain: Callable[[str], str], name: str = "") -> Any:
    if isinstance(v, dict):
        cells = {k: _short(x, plain, k) for k, x in v.items()}
        return {k: x for k, x in cells.items() if x not in (None, "", [], {})}
    if isinstance(v, list):
        keep = ENTRIES if v and isinstance(v[0], dict) else 5
        rest = [f"and {len(v) - keep} more"] if len(v) > keep else []
        return [_short(x, plain) for x in v[:keep]] + rest
    if isinstance(v, str) and not v.startswith(("http://", "https://")):  # half an address is no use
        words = " ".join(plain(v).split())
        return words if len(words) <= WORDS else words[:WORDS] + "..."
    if type(v) in (int, float) and "date" in name.lower() and 1e9 < v < 1e13:  # seconds, or milliseconds
        return datetime.fromtimestamp(v if v < 1e11 else v / 1000, UTC).date().isoformat()
    return v
