"""Turns decisions.md into the file that the page Decisions shows: console/lib/decisions.json.

    python docs/collect.py

One text, so that the page and the repository cannot say different things. A backend test compares the two.
"""

import json
import re
from pathlib import Path

HERE = Path(__file__).parent
PAGE = HERE.parent / "console/lib/decisions.json"


def paragraphs(text: str) -> list[str]:
    """Lines that belong together become one. Links to files of the repository keep their words only."""
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    return [" ".join(p.split()) for p in text.split("\n\n") if p.strip()]


def collect() -> dict:
    parts = []
    for section in re.split(r"^## ", (HERE / "decisions.md").read_text("utf-8"), flags=re.M)[1:]:
        title, _, body = section.partition("\n")
        first, *entries = re.split(r"^### ", body, flags=re.M)
        parts.append(
            {
                "title": title.strip(),
                "text": paragraphs(first),
                "entries": [
                    {"title": name.strip(), "text": paragraphs(rest)}
                    for name, _, rest in (e.partition("\n") for e in entries)
                ],
            }
        )
    return {"parts": parts}


if __name__ == "__main__":
    PAGE.write_text(json.dumps(collect(), ensure_ascii=False, separators=(",", ":")) + "\n", "utf-8")
