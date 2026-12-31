"""Puts what is kept here into one file that the About page shows: console/lib/results.json.

    python results/collect.py

The page has to show what the tests really gave, so a backend test compares the two.
"""

import json
from pathlib import Path

HERE = Path(__file__).parent
PAGE = HERE.parent / "console/lib/results.json"


def one(r: dict) -> dict:
    """A run of the crowd test, in the numbers that the page shows."""
    never, paid = r["never happens"], r["payments"]
    closed = r.get("someone else's chat, room or job") or r["someone else's chat"]
    checks = r.get("checks", {}).get("changes", {})
    return {
        "people": r["people"],
        "minutes": round(r["seconds"]["in all"] / 60),
        "killed": [k.split(",")[0] for k in r["killed"]],
        "half": round(r["an answer"]["half"]),
        "19 of 20": round(r["an answer"]["19 of 20"]),
        "MB": r["memory"]["most MB"],
        "questions to the AI": r["ai"]["questions"],
        "answers": r["an answer"]["n"] + r.get("an answer in a room", {"n": 0})["n"],
        "leaks": never["leaks to a person"] + never["two people in one AI question"],
        "lost": never["answers lost"] + never["tasks lost"],
        "paid": paid["paid"],
        "paid twice": paid["paid twice"],
        "tried": closed["tried"],
        "refused": closed["refused"],
        "held back": checks.get("held back", 0),
    }


def collect() -> dict:
    rounds = json.loads((HERE / "rounds.json").read_text("utf-8"))
    recording = None
    for x in rounds:
        x["runs"] = []
        for f in HERE.glob(f"{x['version']}-*.json"):
            kept = json.loads(f.read_text("utf-8"))
            x["runs"] += kept.get("runs") or [one(kept["result"]) | {"slow": "slow" in f.name}]
            if "recording" in kept and (
                recording is None or len(kept["recording"]["rows"]) > len(recording["rows"])
            ):
                recording = kept["recording"] | {
                    "version": x["version"],
                    "when": kept["when"],
                    "run": one(kept["result"]),
                }
        x["runs"].sort(key=lambda r: (r.get("slow", False), r["people"], r.get("minutes", 0)))
    return {"rounds": rounds, "recording": recording}


if __name__ == "__main__":
    PAGE.write_text(json.dumps(collect(), ensure_ascii=False, separators=(",", ":")) + "\n", "utf-8")
