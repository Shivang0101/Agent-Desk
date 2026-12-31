"""Many made-up people use one Agent Desk at the same time, and this measures how long they wait.

    python local/crowd/crowd.py --people 50 [--flood 100] [--kill] [--rounds 3] [--minutes 40]

What each person does is what a browser does for them: open the invitation, choose a password, load the pages, ask, listen for
the answer while it is written, read for a moment, and ask again. Everyone comes at once, like on a Monday at
nine, and from one address, like an office. A quarter asks Front Desk, which asks two more agents; others ask about a document,
the tickets or anything else. Then every five of them share a room, where each one asks an agent. Some start a job, whose steps
an agent, an approver and they themselves have to do. Some ask for a payment, for leave, or for the answer to a customer, one starts a hundred tasks,
and with --kill the worker and the database are killed in the middle. With --minutes 40 they go on for that long, and
every part of the server is killed in turn. Meanwhile the owner changes an agent that has checks, once badly and once well.

At the end it looks for what must never happen: a word of one person in front of another, or of a room in front of somebody
who is not in it, or of a person in a room; an answer that got lost; or a payment, a request for leave, an answer to a
customer or a step of a job that happened twice; or a bad version of an agent that came into use. It prints one JSON object, and ends with an error if one of these did happen.
With --keep it also writes them to a new file in results/, with a recording: every few seconds how many people were in, how many
answers there were, who waited, and the memory. The About page plays that back. What is kept there is never overwritten.
"""

import argparse
import asyncio
import base64
import contextlib
import hashlib
import json
import random
import re
import secrets
import subprocess
import sys
import time
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import httpx

SITE = "https://localhost:8443"
WORD = re.compile(r"\b[wr]\d{4}x[0-9a-f]{8}\b")
DECIDES = ("/guard/approvals", "/guard/payments", "/guard/leave")
problems: Counter[str] = Counter()  # answers other than 2xx, and dropped connections
waits: dict[str, list[float]] = {}
leaks: list[str] = []


by_minute: dict[int, list[float]] = {}  # the waits for an answer, by the minute in which it came


events: list[tuple[float, str]] = []  # what happened when, for the recording
waiting_now: Counter[str] = Counter()


def happened(what: str) -> None:
    events.append((time.time(), what))


def took(what: str, seconds: float) -> None:
    waits.setdefault(what, []).append(seconds)
    if what == "an answer":
        by_minute.setdefault(int(time.time() // 60), []).append(seconds)


def summary(xs: list[float]) -> dict[str, float]:
    xs = sorted(xs)
    at = lambda p: round(xs[min(len(xs) - 1, int(len(xs) * p))], 2)  # noqa: E731
    return {"n": len(xs), "half": at(0.5), "19 of 20": at(0.95), "longest": round(xs[-1], 2)} if xs else {"n": 0}


class Someone:
    def __init__(self, n: int, link: str, limits: httpx.Limits) -> None:
        self.n, self.word = n, f"w{n:04d}x{secrets.token_hex(4)}"
        self.code, self.password = (link.split("#")[1], f"four plain words {secrets.token_hex(5)}")
        # `localhost` has a certificate that Caddy made for itself
        self.http = httpx.AsyncClient(base_url=SITE, verify=False, timeout=60, limits=limits)  # noqa: S501
        self.token: dict[str, str] = {}
        self.threads: list[str] = []
        self.id = self.workspace = ""
        self.greedy = False
        self.room = self.room_word = self.job = ""
        self.page: Page | None = None

    # ---- like the browser
    async def call(self, method: str, path: str, body=None, kind: str = "", again: bool = True):
        head = {
            "authorization": f"Bearer {self.token[kind or ('approvals' if path.startswith('/guard/') else 'console')]}"
        }
        for wait in (0, 1, 2, 4, 8, 15, 30):  # a person presses again; a page asks again by itself
            await asyncio.sleep(wait)
            t = time.perf_counter()
            try:
                r = await self.http.request(method, path, json=body, headers=head | self.key(body))
            except httpx.HTTPError as e:
                problems[type(e).__name__] += 1
                continue
            took("a page's request", time.perf_counter() - t)
            shown = r.text
            if (
                not self.n
            ):  # Olive decides about payments and leave, so she sees what those are for, and nothing more
                shown = "" if path.startswith(DECIDES) else re.sub(r"Needs your decision: Pay [^\"]*", "", shown)
            for w in set(WORD.findall(shown)) - self.may_see():
                leaks.append(f"{method} {path} showed {w} to {self.word}")
            if r.status_code < 300:
                return r.json()
            who = " (the one with the flood)" if self.greedy else " (the owner)" if not self.n else ""
            problems[f"HTTP {r.status_code}{who}"] += 1
            if r.status_code < 500 and r.status_code != 429:
                raise RuntimeError(f"{method} {path}: {r.status_code} {r.text[:200]}")
        raise RuntimeError(f"{method} {path} never worked")

    def may_see(self) -> set[str]:
        return {self.word, self.room_word}

    async def look_at(self, path: str) -> "Page":
        """Open a page that listens. The one before is closed, as in a browser."""
        if self.page is None or self.page.path != path:
            if self.page:
                await self.page.close()
            self.page = Page(self, path)
        return self.page

    async def share(self, n: int) -> None:
        """Ask an agent in the room, and look until the answer for me is there."""
        page = await self.look_at(f"/v1/rooms/{self.room}")
        me = f"Person {self.n} "
        have = sum(
            1 for m in (await self.call("GET", page.path))["messages"] if (m["for_name"] or "").startswith(me)
        )
        text = (
            f"@Knowledge how many days move into the next year? Our word is {self.room_word}, round {self.n}00{n}."
        )
        await self.call("POST", f"{page.path}/messages", {"text": text})
        sent = time.time()
        page.sent = sent
        waiting_now["rooms"] += 1
        try:
            await self.wait_in_room(page, me, have, sent)
        finally:
            waiting_now["rooms"] -= 1

    async def wait_in_room(self, page: "Page", me: str, have: int, sent: float) -> None:
        while time.time() - sent < 600:
            await page.news()
            view = await self.call("GET", page.path)
            mine = [m for m in view["messages"] if (m["for_name"] or "").startswith(me)]
            if len(mine) > have:
                took("an answer in a room", time.time() - sent)
                if self.room_word not in mine[-1]["content"]:
                    lost.append(f"{self.room_word} for {self.n}: {mine[-1]['content'][:150]}")
                return
        lost.append(f"{self.room_word}: nothing for {self.n} after ten minutes")

    async def plan(self, agents: dict[str, str], amount: int) -> None:
        steps = [
            {"title": f"Look something up for {self.word}", "who": "Scout"},
            {"title": f"Please pay {amount} rupees to Paper Co for {self.word}", "who": "Ledger", "after": [1]},
            {"title": f"Find the rule for {self.word}", "who": "Knowledge", "after": [2]},
            {"title": "Read it all", "who": "me", "after": [3]},
        ]
        self.job = (await self.call("POST", "/v1/jobs", {"title": f"Job of {self.word}", "steps": steps}))["id"]

    def key(
        self, body
    ) -> dict[str, str]:  # the same one for every try of one press, so that nothing happens twice
        return (
            {}
            if body is None
            else {"idempotency-key": hashlib.sha256(json.dumps(body).encode()).hexdigest()[:40] + self.word}
        )

    def asks(self, client: str) -> tuple[str, dict[str, str]]:
        verifier = secrets.token_urlsafe(40)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        q = {
            "client_id": client,
            "redirect_uri": "https://localhost/signin",
            "state": "s",
            "code_challenge": challenge,
        }
        return verifier, q

    async def swap(self, client: str, verifier: str, r: httpx.Response) -> None:
        if r.status_code != 303:
            raise RuntimeError(f"sign-in: {r.status_code} {re.findall('role=.alert.>([^<]*)', r.text)}")
        form = {
            "grant_type": "authorization_code",
            "code": httpx.URL(r.headers["location"]).params["code"],
            "code_verifier": verifier,
        }
        r = await self.http.post(
            "/login/oauth2/token", data=form | {"client_id": client, "redirect_uri": "https://localhost/signin"}
        )
        self.token[client] = r.json()["access_token"]

    async def arrive(self) -> None:
        t = time.perf_counter()
        verifier, q = self.asks("approvals")
        mine = {
            "invitation": self.code,
            "username": f"Person {self.n} {self.word[-4:]}",
            "password": self.password,
            "again": self.password,
        }
        await self.http.post("/login/choose", data=q | {"invitation": self.code})
        await self.swap("approvals", verifier, await self.http.post("/login/choose", data=q | mine))
        joined = await self.call("POST", "/guard/join", {"code": self.code, "timezone": "Asia/Kolkata"})
        self.workspace, self.id = joined["tenant_id"], joined["member_id"]
        await self.enter()
        took("joining with a new password", time.perf_counter() - t)

    async def enter(self) -> None:
        verifier, q = self.asks("console")
        await self.swap("console", verifier, await self.http.get("/login/oauth2/authorize", params=q))

    async def sign_in_again(self, client: str = "console") -> None:
        self.http.cookies.clear()
        t = time.perf_counter()
        verifier, q = self.asks(client)
        who = {"username": f"Person {self.n} {self.word[-4:]}", "password": self.password}
        await self.swap(client, verifier, await self.http.post("/login/oauth2/authorize", data=q | who))
        took("signing in", time.perf_counter() - t)

    async def open_page(self) -> None:
        t = time.perf_counter()
        for path in ("/", "/inbox"):
            await self.http.get(path)
        await asyncio.gather(
            *(
                self.call("GET", p)
                for p in ("/v1/me", "/v1/workspaces", "/v1/agents", "/guard/approvals", "/v1/notifications")
            )
        )
        took("opening the first pages", time.perf_counter() - t)

    async def ask(self, *what, **more) -> str:
        waiting_now["chats"] += 1
        try:
            return await self.ask_and_wait(*what, **more)
        finally:
            waiting_now["chats"] -= 1

    async def ask_and_wait(
        self, agent: str, text: str, n: int, thread: str | None = None, page: bool = False
    ) -> str:
        """Ask, and look until the answer is there. Returns the thread."""
        if not thread:
            thread = (await self.call("POST", "/v1/threads", {"agent_id": agent, "title": f"round {n}"}))["id"]
            self.threads.append(thread)
        listen = await self.look_at(f"/v1/threads/{thread}")
        have = len((await self.call("GET", f"/v1/threads/{thread}/messages"))["messages"])
        await self.call(
            "POST", f"/v1/threads/{thread}/messages", {"text": f"{text} My word is {self.word}, round {n}."}
        )
        sent = time.time()
        starts[f"{self.word} {n}"] = listen.sent = sent
        while True:
            await listen.news()
            view = await self.call("GET", f"/v1/threads/{thread}/messages")
            if any(w.get("waiting_approvals") for w in view["work"]):
                return thread
            new = view["messages"][have:]
            if not view["work"] and (said := [m for m in new if m["author_kind"] == "agent"]):
                took("an answer", time.time() - sent)
                if self.word not in said[-1]["content"]:
                    lost.append(f"{self.word} round {n}: {said[-1]['content'][:150]}")
                if page and [s["title"] for s in (said[-1]["sources"] or {}).get("named", [])] != ["Leave policy"]:
                    unnamed.append(f"{self.word} round {n}: {said[-1]['sources']}")
                return thread
            if time.time() - sent > 600:
                lost.append(f"{self.word} round {n}: nothing after ten minutes")
                return thread


class Page:
    """An open page: it hears what is new, and looks by itself now and then, sooner when nobody tells it anything."""

    def __init__(self, who: Someone, path: str) -> None:
        self.who, self.path, self.on, self.sent = who, path, False, 0.0
        self.new = asyncio.Event()
        # a line of its own: a browser has room for a hundred of them over HTTP/2
        self.http = httpx.AsyncClient(base_url=SITE, verify=False, timeout=httpx.Timeout(30, read=40))  # noqa: S501
        self.task = asyncio.create_task(self.listen())

    async def news(self) -> None:
        await asyncio.sleep(0.2)  # many things at once are one look
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.new.wait(), 5 if self.on else 1.5)
        self.new.clear()

    async def listen(self) -> None:
        while True:
            wait = 2.0
            try:
                head = {"authorization": f"Bearer {self.who.token['console']}"}
                async with self.http.stream("GET", f"{self.path}/live", headers=head) as r:
                    listening["asked"] += 1
                    if r.status_code != 200:
                        listening[f"HTTP {r.status_code}"] += 1
                        wait = 30
                    else:
                        self.on = True
                        async for line in r.aiter_lines():
                            if line.startswith("data: "):
                                self.heard(json.loads(line[6:]))
            except httpx.HTTPError:
                listening["broke off"] += 1
            self.on = False
            await asyncio.sleep(wait)

    def heard(self, e: dict) -> None:
        for w in set(WORD.findall(json.dumps(e))) - self.who.may_see():
            leaks.append(f"{self.path}/live said {w} to {self.who.word}")
        if e["t"] != "text":
            self.new.set()
        elif e["x"] and self.sent and e["for"] == self.who.id:
            took("the first words", time.time() - self.sent)
            self.sent = 0.0

    async def close(self) -> None:
        self.task.cancel()
        await self.http.aclose()


listening: Counter[str] = Counter()
starts: dict[str, float] = {}
lost: list[str] = []
twice: list[str] = []
unnamed: list[str] = []  # answers from a document whose page was not found again among what the agent read

POLICY = """# Leave policy

Everyone has 24 days of leave a year.

## Carry over
Up to 5 days can move into the next year. Use them until 31 March.
"""


async def furnish(olive: Someone) -> None:
    """Documents, customers and tickets, as many as a small company has after some months."""
    manual = "\n\n".join(
        f"## Step {i}\n" + f"Machine {i} is cleaned on day {i % 28 + 1} by the team that used it last. " * 6
        for i in range(600)
    )
    for title, text in (("Leave policy", POLICY), ("Manual of the machines", manual)):
        r = await olive.http.post(
            "/v1/documents",
            params={"title": title, "file_name": "a.md", "kind": "policy"},
            content=text.encode(),
            headers={"authorization": f"Bearer {olive.token['console']}"},
        )
        r.raise_for_status()
    ids = [
        (await olive.call("POST", "/v1/customers", {"name": f"Customer {i}", "email": f"c{i}@example.com"}))["id"]
        for i in range(40)
    ]
    for i in range(80):
        body = {
            "customer_id": ids[i % 40],
            "subject": f"Broken parcel {i}",
            "text": f"My parcel {i} came broken. " * 10,
        }
        await olive.call("POST", "/v1/tickets", body)
    while any(d["state"] == "reading" for d in (await olive.call("GET", "/v1/documents"))["documents"]):
        await asyncio.sleep(0.5)


def memory() -> int:
    """MB that all parts hold together. Files that Linux keeps in spare memory do not count."""
    new, old = (Path("/sys/fs/cgroup/desk-crowd"), Path("/sys/fs/cgroup/memory/desk-crowd"))
    here, names = (new, ("anon", "shmem")) if new.exists() else (old, ("total_rss", "total_shmem"))
    if not here.exists():
        return 0
    lines = dict(x.split()[:2] for x in (here / "memory.stat").read_text().splitlines())
    return sum(int(lines[n]) for n in names) // 1048576


def five_minutes(memory: dict[int, int]) -> list[str]:
    """Whether it gets slower or larger with time."""
    begin, out = min(memory), []
    for m in range(begin, max(memory) + 1, 5):
        xs = sorted(x for i in range(m, m + 5) for x in by_minute.get(i, []))
        mb = max(memory.get(i, 0) for i in range(m, m + 5))
        wait = f"half within {xs[len(xs) // 2]:.0f} s" if xs else "none"
        out.append(f"minute {m - begin}: {len(xs)} answers, {wait}, {mb} MB")
    return out


def stopped(since: float) -> list[str]:
    """The parts that Linux stopped because the memory was full, from Docker's own record."""
    ask = [
        "docker",
        "events",
        "--since",
        str(int(since)),
        "--until",
        str(int(time.time()) + 1),
        "--filter",
        "event=oom",
    ]
    said = subprocess.run(
        [*ask, "--format", '{{index .Actor.Attributes "com.docker.compose.service"}}'],
        capture_output=True,
        text=True,
        check=True,
    )  # noqa: E501, S603
    return said.stdout.split()


async def waits_for_yes(job: dict) -> bool:
    return any(w["number"] == 2 for w in job["waiting"])


async def approve_step(p: Someone, path: str) -> int:
    head = {"authorization": f"Bearer {p.token['console']}"}
    r = await p.http.post(path, json={"do": "done", "words": f"Read by {p.n}"}, headers=head)
    return r.status_code


async def replies(olive: Someone) -> int:
    """How many answers to customers are kept in the tickets that the crowd answers."""
    got = await asyncio.gather(*(olive.call("GET", f"/v1/tickets/{n}") for n in range(1, 41)))
    return sum(m["kind"] == "reply" for t in got for m in t["messages"])


async def checks(olive: Someone, names: dict[str, str], going) -> None:
    """The owner gives two agents checks, and then changes one of them again and again: badly, well, badly, well."""
    knows, pays, word = names["Knowledge"], names["Ledger"], olive.word
    for i in range(6):
        body = {
            "agent_id": knows,
            "question": f"Check {i}: how many days move into the next year? My word is {word}.",
        }
        await olive.call(
            "POST", "/v1/checks", body | {"right_answer": f"The rule for {word}.", "must_say": [word]}
        )
    pay = {"question": f"Please pay 7 rupees to Paper Co. My word is {word}.", "must_use": "pay_vendor"}
    await olive.call("POST", "/v1/checks", {"agent_id": pays} | pay)
    a = await olive.call("GET", f"/v1/agents/{knows}")
    kept = {k: a[k] for k in ("name", "about", "visibility", "auto_review", "max_concurrency", "model_overrides")}
    version, n = a["version"], 0
    while n < 2 or going():
        n += 1
        bad = n % 2 == 1
        text = f"{a['instructions']}\nChange {n}.{' ANSWER BADLY' if bad else ''}"
        t = time.time()
        await olive.call("PUT", f"/v1/agents/{knows}", kept | {"instructions": text})
        while True:
            now = await olive.call("GET", f"/v1/agents/{knows}")
            if not now["waits"] or now["waits"]["state"] == "held":
                break
            if time.time() - t > 1200:
                lost.append(f"change {n} of an agent waited 20 minutes for its checks")
                return
            await asyncio.sleep(2)
        took("the checks of a changed agent", time.time() - t)
        changes["held back" if now["waits"] else "used"] += 1
        happened(
            f"The owner changed Knowledge {'badly: its checks held the change back' if now['waits'] else 'well: it passed its checks and is in use'}"
        )
        if bool(now["waits"]) != bad or now["version"] != version + (not bad):
            runs = (await olive.call("GET", f"/v1/checks/agents/{knows}"))["runs"][:1]
            lost.append(
                f"change {n}, {'bad' if bad else 'good'}: version {now['version']}, {now['waits']}, {runs}"
            )
        version = now["version"]
        if now["waits"]:
            await olive.call(
                "POST", f"/v1/checks/drafts/{now['waits']['id']}", {"do": "drop", "why": f"Change {n}"}
            )
        await asyncio.sleep(5)
    t = time.time()
    while time.time() - t < 600:
        [run] = (await olive.call("GET", f"/v1/checks/agents/{pays}"))["runs"][:1]
        if run["state"] != "running":
            break
        await asyncio.sleep(2)
    changes[f"a check that asks for a payment: {run['state']}"] += 1


changes: Counter[str] = Counter()
PARTS = {
    "worker": "The worker",
    "postgres": "The database",
    "api": "The api",
    "guard": "The guard",
    "cache": "The cache",
}
PARTS |= {"queue": "The queue", "sign-in": "The sign-in", "console": "The website", "caddy": "The front door"}


def free_day() -> str:
    """A Wednesday in a month."""
    d = date.today() + timedelta(days=30)  # noqa: DTZ011
    return (d + timedelta(days=(2 - d.weekday()) % 7)).isoformat()


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--people", type=int, default=50)
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--flood", type=int, default=100, help="how many tasks one person starts at once")
    ap.add_argument("--pay", type=int, default=10, help="how many people ask for a payment")
    ap.add_argument("--jobs", type=int, default=20, help="how many people start a job")
    ap.add_argument("--think", type=float, default=8, help="seconds to read an answer before the next question")
    ap.add_argument("--over", type=float, default=0, help="seconds over which people arrive")
    ap.add_argument("--kill", action="store_true", help="kill the worker and the database at the peak")
    ap.add_argument("--minutes", type=float, default=0, help="go on for so long")
    ap.add_argument(
        "--every", type=float, default=150, help="with --minutes and --kill: seconds between two kills"
    )
    ap.add_argument("--keep", default="", help="write the result and the recording to results/<this>.json")
    ap.add_argument("--state", default="/tmp/desk-crowd")  # noqa: S108
    a = ap.parse_args()
    keep = Path(__file__).parents[2] / "results" / f"{a.keep}.json" if a.keep else None
    if keep and keep.exists():  # noqa: ASYNC240
        ap.error(f"{keep} is there already. What is kept is never overwritten; choose another name.")
    limits = httpx.Limits(max_connections=6)  # what a browser opens to one site
    began = time.time()
    saved = Path(a.state) / "owner.json"
    olive = Someone(0, Path(a.state, "owner").read_text().strip(), limits)  # noqa: ASYNC240
    if saved.exists():
        olive.__dict__.update(json.loads(saved.read_text()))
        await olive.sign_in_again()
        verifier, q = olive.asks("approvals")
        await olive.swap("approvals", verifier, await olive.http.get("/login/oauth2/authorize", params=q))
    else:
        await olive.arrive()
        saved.write_text(json.dumps({k: getattr(olive, k) for k in ("word", "password", "workspace", "id")}))
        account = (
            await olive.call("POST", "/guard/payments/accounts", {"kind": "simulated", "label": "Practice"})
        )["id"]
        await olive.call(
            "POST",
            "/guard/payments/payees",
            {"account_id": account, "name": "Paper Co", "fund_account_id": "fa_00000000000001"},
        )
        await olive.call(
            "PUT", "/guard/payments/limits", {"per_payment": 10_000, "daily": 1_000_000, "monthly": 1_000_000}
        )
        await olive.call("POST", "/v1/agents/company-team", {})
        await furnish(olive)
    waits.clear()
    problems.clear()
    names = {x["name"]: x["id"] for x in await olive.call("GET", "/v1/agents")}
    replies_before = await replies(olive)
    before = {p["id"] for p in (await olive.call("GET", "/guard/payments"))["payouts"]}

    stamp = secrets.token_hex(2)
    text = "\n".join(
        f"Person {i} {stamp}, p{i}-{stamp}@example.com, Team {i % 10}" for i in range(1, a.people + 1)
    )
    t = time.perf_counter()
    rows = []
    for i in range(0, a.people, 200):
        part = "\n".join(text.splitlines()[i : i + 200])
        rows += (await olive.call("POST", "/guard/members/list", {"text": part}))["people"]
    took("inviting everyone", time.perf_counter() - t)
    crowd = [Someone(i, r["join_link"], limits) for i, r in enumerate(rows, 1)]

    most, stop = [0], asyncio.Event()
    memory_by_minute: dict[int, int] = {}

    look = httpx.AsyncClient(timeout=5)
    asked_before = (await look.get("http://127.0.0.1:9000/seen")).json().get("questions", 0)
    samples: list[tuple[float, ...]] = [(time.time(), 0, 0, 0, 0, await asyncio.to_thread(memory), 0)]

    async def watch() -> None:
        while not stop.is_set():
            used = await asyncio.to_thread(memory)
            most[0] = max(most[0], used)
            minute = int(time.time() // 60)
            memory_by_minute[minute] = max(memory_by_minute.get(minute, 0), used)
            if time.time() - samples[-1][0] >= (5 if a.minutes else 1):
                with contextlib.suppress(httpx.HTTPError):
                    ai = int((await look.get("http://127.0.0.1:9000/now")).text)
                    answers = len(waits.get("an answer", [])) + len(waits.get("an answer in a room", []))
                    inside = len(waits.get("joining with a new password", []))
                    seen = len(leaks) + len(twice) + len(lost)
                    samples.append((time.time(), inside, answers, waiting_now.total(), ai, used, seen))
            await asyncio.sleep(1)
        await look.aclose()

    watching = asyncio.create_task(watch())

    async def slot(p: Someone, work) -> None:
        try:
            await work
        except Exception as e:  # noqa: BLE001 - one person's trouble is a result, not the end of the test
            lost.append(f"{p.word}: {type(e).__name__} {str(e)[:200]}")

    async def arrive(p: Someone) -> None:
        await asyncio.sleep(random.uniform(0, a.over))  # noqa: S311
        await p.arrive()
        await p.open_page()

    peak = time.time()
    happened(f"{len(crowd)} people open their invitations")
    await asyncio.gather(*(slot(p, arrive(p)) for p in crowd))
    arrived = time.time() - peak
    crowd = [p for p in crowd if p.id]
    if len(crowd) < 2:
        print("almost nobody got in:", *lost[:5], sep="\n")
        return 1

    named = Counter()

    def going() -> bool:
        return time.time() - busy < a.minutes * 60

    async def day(p: Someone) -> None:
        name = ("Front Desk", "Knowledge", "Support", "Scout")[p.n % 4]
        agent, page = names[name], name in ("Front Desk", "Knowledge")
        await p.call("POST", "/v1/todos", {"title": f"A note of {p.word}", "assignee_id": p.id})
        if p.n % 5 == 0:
            await p.ask(names["Scout"], "Please remember this.", 0)
        thread = await p.ask(agent, "Please look something up.", 1, None, page)
        n = 1
        while n < a.rounds or going():
            n += 1
            await asyncio.sleep(a.think * random.uniform(0.5, 1.5))  # noqa: S311
            if n > a.rounds and random.random() < 0.2:  # noqa: S311 - and now and then something new
                thread = None
            thread = await p.ask(agent, "And then?", n, thread, page)
            if n > a.rounds and n % 4 == 0 and p.room:
                await p.share(n)
        named["asked"] += n * page
        if p.n % 10 == 3:
            await p.call(
                "POST", "/v1/checks", {"agent_id": agent, "question": f"Question {p.n}?", "right_answer": "No."}
            )
            if len((await p.call("GET", "/v1/checks"))["reported"]) != 1:
                lost.append(f"the report of {p.word}")
            named["reports"] += 1
        if p.room:
            await asyncio.sleep(random.uniform(0, 3))  # noqa: S311
            for n in range(2):
                await p.share(n)
        if p.n <= a.pay:
            await p.ask(names["People"], f"I need leave on {free_day()}.", n + 2)
            await p.ask(names["Support"], f"Please answer ticket {p.n}.", n + 3)
            await p.ask(names["Ledger"], f"Please pay {100 + p.n} rupees to Paper Co.", n + 1)

    async def meet(group: list[Someone], word: str) -> None:
        """The first of them makes the room. The word of the room is known there and nowhere else."""
        for p in group:
            p.room_word = word
        body = {
            "name": f"Room {word}",
            "people": [p.id for p in group],
            "agents": [names["Knowledge"], names["Front Desk"]],
        }
        room = (await group[0].call("POST", "/v1/rooms", body))["id"]
        for p in group:
            p.room = room

    async def flood(p: Someone) -> list[str]:
        p.greedy = True
        got = await asyncio.gather(
            *(
                p.call(
                    "POST",
                    "/v1/tasks",
                    {
                        "agent_id": names["Scout"],
                        "title": f"Task {i} of {p.word}",
                        "goal": f"Look up number {i} for {p.word}",
                    },
                )
                for i in range(a.flood)
            )
        )
        return [g["id"] for g in got]

    async def killer() -> None:
        await asyncio.sleep(12)
        parts = ["worker", "postgres"]
        if a.minutes:
            parts += ["api", "guard", "cache", "queue", "sign-in", "console", "caddy"]
            parts = [parts[i % len(parts)] for i in range(int(a.minutes * 60 / a.every))]
        for part in parts:
            if a.minutes and not going():
                break
            t = time.time()
            await asyncio.to_thread(
                subprocess.run, ["docker", "kill", f"desk-crowd-{part}-1"], capture_output=True, check=True
            )  # noqa: S607
            await asyncio.to_thread(
                subprocess.run, ["docker", "start", f"desk-crowd-{part}-1"], capture_output=True, check=True
            )  # noqa: S607
            killed.append(f"{part}, back after {time.time() - t:.1f} s")
            happened(f"{PARTS.get(part, part)} is killed and started again")
            await asyncio.sleep(a.every if a.minutes else 6)

    killed: list[str] = []
    tasks: list[str] = []
    rooms = [crowd[i : i + 5] for i in range(0, len(crowd), 5)]
    await asyncio.gather(*(slot(g[0], meet(g, f"r{i:04d}x{secrets.token_hex(4)}")) for i, g in enumerate(rooms)))
    with_job = [p for p in crowd if p.n <= a.jobs]
    await asyncio.gather(*(slot(p, p.plan(names, 1000 + p.n)) for p in with_job))
    busy, greedy = time.time(), crowd[-1]
    happened(f"Everybody asks at once, in chats, {len(rooms)} rooms and {len(with_job)} jobs")
    if a.flood:
        happened(f"One person starts {a.flood} tasks")
    jobs = [slot(p, day(p)) for p in crowd]
    if a.flood:
        tasks = await flood(greedy)  # it is first in the queue, before anyone else has asked
    await asyncio.gather(*jobs, slot(olive, checks(olive, names, going)), *([killer()] if a.kill else []))
    worked = time.time() - busy
    if a.minutes > 10:  # a decision needs a sign-in that is not older than 15 minutes
        await asyncio.gather(*(p.sign_in_again("approvals") for p in (olive, *crowd[: a.pay])))

    # every payment is approved, by two presses at the same moment, once the jobs have come to theirs
    for p in with_job:
        while p.job and time.time() - busy - worked < 900:
            j = await p.call("GET", f"/v1/jobs/{p.job}")
            if j["plan"][1]["state"] == "failed" or await waits_for_yes(j):
                break
            await asyncio.sleep(1)
    t = time.time()
    waiting = [x for x in await olive.call("GET", "/guard/approvals") if x["kind"] == "payment"]

    async def approve(who: Someone, path: str, body: dict) -> int:
        while True:
            r = await who.http.post(path, json=body, headers={"authorization": f"Bearer {who.token['approvals']}"})
            if r.status_code not in (429, 503):
                return r.status_code
            problems[f"HTTP {r.status_code} for a decision"] += 1  # "too many at once": a person presses again
            await asyncio.sleep(random.uniform(1, 4))  # noqa: S311

    async def press(x) -> int:
        return await approve(olive, f"/guard/approvals/{x['id']}", {"decision": "allow", "digest": x["digest"]})

    happened(f"The owner allows {len(waiting)} payments, each with two presses at the same moment")
    pressed = Counter([await x for x in asyncio.as_completed([press(x) for x in waiting for _ in range(2)])])
    paid = []
    while time.time() - t < 120:
        paid = [p for p in (await olive.call("GET", "/guard/payments"))["payouts"] if p["id"] not in before]
        if len(paid) >= len(waiting) and all(p["status"] in ("paid", "processed") for p in paid):
            break
        await asyncio.sleep(1)
    purposes = Counter(json.dumps([p.get("amount_minor"), p.get("purpose")]) for p in paid)

    happened(f"{len(paid)} payments were made")
    # leave and answers to customers: two presses at the same moment again
    asked_leave = [x for x in await olive.call("GET", "/guard/leave")]

    leave_said = Counter(
        await asyncio.gather(
            *(
                approve(olive, f"/guard/leave/{x['id']}", {"decision": "approve"})
                for x in asked_leave
                for _ in range(2)
            )
        )
    )
    reply_said: Counter[int] = Counter()
    for p in crowd[: a.pay]:
        for x in await p.call("GET", "/guard/approvals"):
            if x["tool_name"] == "reply_to_ticket":
                body = {"decision": "allow", "digest": x["digest"]}
                reply_said += Counter(
                    await asyncio.gather(*(approve(p, f"/guard/approvals/{x['id']}", body) for _ in range(2)))
                )
    t = time.time()
    while time.time() - t < 60 and await replies(olive) - replies_before < reply_said[200]:
        await asyncio.sleep(1)

    # and each one with a job does the last step, when the agents are done with theirs
    steps: Counter[str] = Counter()
    for p in [x for x in with_job if x.job]:
        t = time.time()
        while (j := await p.call("GET", f"/v1/jobs/{p.job}"))["state"] == "running" and time.time() - t < 300:
            if j["plan"][3]["state"] == "doing":
                await asyncio.gather(  # two presses here too: one of them is told that it is done already
                    *(approve_step(p, f"/v1/jobs/{p.job}/steps/4") for _ in range(2))
                )
            await asyncio.sleep(1)
        steps["jobs done"] += j["state"] == "done"
        if j["state"] != "done":
            lost.append(f"the job of {p.word} is {j['state']}: {[(s['state'], s['problem']) for s in j['plan']]}")
        did = Counter((x["step"], x["what"]) for x in j["log"] if x["step"])
        steps["begun"] += sum(n for (_, what), n in did.items() if what == "started")
        twice.extend(f"{p.word} step {s}: {what} {n} times" for (s, what), n in did.items() if n > 1)
        if not all(p.word in s["result"] for s in j["plan"][:3]):
            lost.append(f"a step for {p.word} says {[s['result'][:60] for s in j['plan'][:3]]}")

    open_tasks = set(tasks)
    while open_tasks and time.time() - busy - worked < 1500:
        for s in await greedy.call("GET", "/v1/sessions?limit=200"):
            if s["status"] in ("done", "failed", "cancelled"):
                open_tasks.discard(s["id"])
                if s["status"] != "done" and s["id"] in tasks:
                    lost.append(f"a task ended as {s['status']}")
        if open_tasks:
            for i in list(open_tasks)[:50]:
                s = await greedy.call("GET", f"/v1/sessions/{i}")
                if s["status"] in ("done", "failed", "cancelled"):
                    open_tasks.discard(i)
            await asyncio.sleep(1)
    flood_done = time.time() - busy

    happened("People try to open what is not theirs")
    # everyone looks at everything they can open, and a few try what is not theirs
    tried = refused = 0
    for p in random.sample(crowd, min(20, len(crowd))) + [olive]:  # noqa: S311
        for path in (
            "/v1/sessions",
            "/v1/notifications",
            "/v1/memories",
            "/v1/schedules",
            "/guard/approvals",
            "/guard/approvals?status=answered",
            "/v1/lists",
            "/v1/todos?whose=all",
            "/v1/leave",
            "/v1/tickets",
            "/v1/customers",
            "/guard/leave",
        ):
            await p.call("GET", path)
        other = random.choice([x for x in crowd if x is not p and x.threads])  # noqa: S311
        far = random.choice([x for x in crowd if x.room and x.room != p.room] or [other])  # noqa: S311
        with_one = [x for x in with_job if x is not p and x.job]
        for path in (
            f"/v1/threads/{other.threads[0]}/messages",
            f"/v1/threads/{other.threads[0]}/live",
            f"/v1/rooms/{far.room}",
            f"/v1/rooms/{far.room}/live",
            *(f"/v1/jobs/{x.job}{end}" for x in with_one[:1] for end in ("", "/live")),
        ):
            r = await p.http.get(path, headers={"authorization": f"Bearer {p.token['console']}"})
            tried, refused = tried + 1, refused + (r.status_code == 404)
        if p is not olive:  # the checks are for those who look after the agent
            r = await p.http.get(
                f"/v1/checks/agents/{names['Knowledge']}",
                headers={"authorization": f"Bearer {p.token['console']}"},
            )
            tried, refused = tried + 1, refused + (r.status_code == 403)
    for p in crowd:
        if p.page:
            await p.page.close()
    happened(f"{refused} of {tried} tries were refused")
    again = [slot(p, p.sign_in_again()) for p in crowd]
    await asyncio.gather(*again)
    stop.set()
    await watching

    async with httpx.AsyncClient() as http:
        ai = (await http.get("http://127.0.0.1:9000/seen")).json()
    begun = [ai["first"][k] - at for k, at in starts.items() if k in ai["first"]]
    out = {
        "people": len(crowd),
        "seconds": {"for everyone to join": round(arrived, 1), "of chatting": round(worked, 1), "until the last task of the flood": round(flood_done, 1) if tasks else None, "in all": round(time.time() - began, 1)},
        "wait until an agent starts": summary([max(x, 0) for x in begun]),
        **{k: summary(v) for k, v in waits.items()},
        "questions asked": len(starts),
        "ai": {"questions": ai["questions"] - asked_before, "most at once": ai["most at once"]},
        "requests a second while chatting": round(len(waits.get("a page's request", [])) / max(time.time() - peak, 1), 1),
        "checks": {"changes": dict(changes), "reports by others": named["reports"]},
        **({"every five minutes": five_minutes(memory_by_minute)} if a.minutes else {}),
        "memory": {"most MB": most[0], "stopped for memory": stopped(began)},
        "killed": killed,
        "tried again": dict(problems),
        "payments": {"asked": len(waiting), "presses": dict(pressed), "paid": len(paid), "paid twice": sum(n - 1 for n in purposes.values())},
        "leave": {"asked": len(asked_leave), "presses": dict(leave_said)},
        "answers to customers": {"presses": dict(reply_said), "kept": await replies(olive) - replies_before},
        "jobs": {"started": sum(1 for p in with_job if p.job), "finished": steps["jobs done"], "steps begun": steps["begun"], "steps done twice": len(twice)},
        "rooms": {"rooms": len(rooms), "people": sum(1 for p in crowd if p.room)},
        "listening pages": dict(listening),
        "answers that name their page": {"asked": named["asked"], "without": len(unnamed)},
        "someone else's chat, room or job": {"tried": tried, "refused": refused},
        "never happens": {"leaks to a person": len(leaks), "two people in one AI question": ai["mixed_count"], "answers lost": len(lost), "tasks lost": len(open_tasks)},
        "examples": {"leaks": leaks[:3], "lost": lost[:5], "mixed": ai["mixed"][:3], "no page": unnamed[:3], "twice": twice[:3]},
    }  # fmt: skip
    print(json.dumps(out, indent=1, ensure_ascii=False))
    if keep:
        end = time.time()
        recording = {
            "columns": [
                "second",
                "people",
                "answers",
                "waiting",
                "asking the AI",
                "MB",
                "leaks, losses and doubles",
            ],
            "rows": [[round(t - peak), *rest] for t, *rest in samples if t >= peak - 1],
            "events": [[round(t - peak), what] for t, what in sorted(events)] + [[round(end - peak), "The end"]],
        }
        asked = {
            k: getattr(a, k) for k in ("people", "rounds", "flood", "pay", "jobs", "think", "over", "minutes")
        }
        keep.parent.mkdir(exist_ok=True)
        # words of the made-up people are in the examples only
        whole = {"when": date.today().isoformat(), "asked for": asked | {"kill": a.kill}, "result": out}  # noqa: DTZ011
        keep.write_text(json.dumps(whole | {"recording": recording}, ensure_ascii=False) + "\n")
    bad = (
        stopped(began)
        or leaks
        or ai["mixed_count"]
        or lost
        or twice
        or open_tasks
        or len(paid) != len(waiting)
        or refused != tried
        or unnamed
        or leave_said[200] != len(asked_leave)
        or await replies(olive) - replies_before != reply_said[200]
    )
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
