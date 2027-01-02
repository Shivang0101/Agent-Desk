"""The sign-in page of a small server: a name and a password.

    uvicorn app.signin:main --factory --port 8080
    python -m app.signin add NAME         a new password for someone, printed once
    python -m app.signin remove NAME
    python -m app.signin people
    python -m app.signin two-step-off NAME

Nobody can sign up here. There are two ways in: the person who runs the server adds someone, and this program makes
the password; or an admin invites them on the website, and they choose their own password with that invitation. The
guard is asked whether an invitation is open, because this program has no way into the database. It keeps a scrypt
hash, never the password itself. Who may do what is not decided here either: someone who signs in without an
invitation to a workspace sees an empty console.

Two-step sign-in is each person's own choice: a code from an app on their phone (RFC 6238), and ten spare codes for the
day the phone is gone. `desk two-step-off NAME` turns it off for somebody who lost both; nobody can on the website.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import fcntl
import hashlib
import hmac
import html
import json
import logging
import math
import os
import re
import secrets
import sys
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Request
from fastapi.responses import Response

from app.web.http import caller_address, setup
from app.web.issuer import Person, Signer, create_app, new_key
from app.web.logging import configure_logging
from app.web.ratelimit import Limiter, Policy

log = logging.getLogger(__name__)
STAY_S = 12 * 3600  # then the password is asked again; approving money asks after 15 minutes anyway
COOKIE = "__Secure-signin"
WRONG = "That name and password do not go together."
_LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"  # without the ones that look alike
_ONE_AT_A_TIME = asyncio.Semaphore(1)  # each check takes 16 MB for a moment, on a server that has little
LEAST = 12  # letters in a password that someone chooses
# The ones that everybody tries first, and that are long enough to be allowed otherwise.
_USUAL = (
    "password",
    "123456",
    "qwerty",
    "asdfgh",
    "letmein",
    "welcome",
    "iloveyou",
    "abcdef",
    "admin",
    "agentdesk",
)


def _hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)


def number_at(secret: str, at: int) -> str:
    """The six digits that an authenticator app shows in this half minute."""
    mac = hmac.new(base64.b32decode(secret), at.to_bytes(8, "big"), hashlib.sha1).digest()
    start = mac[-1] & 15
    return f"{(int.from_bytes(mac[start : start + 4], 'big') & 0x7FFFFFFF) % 1_000_000:06d}"


def _spare(code: str) -> str:
    return hashlib.sha256(re.sub(r"[^a-z0-9]", "", code.lower()).encode()).hexdigest()


def _fits(second: dict[str, Any], typed: str) -> bool:
    """Is it the code of now, or of the half minute before or after, and not one that was used already? Or a spare code,
    which is then gone. Changes `second`, so the caller has to save."""
    typed, now = typed.strip().replace(" ", ""), int(time.time()) // 30
    if re.fullmatch(r"\d{6}", typed):
        for at in (now - 1, now, now + 1):
            if at > second.get("last", 0) and hmac.compare_digest(number_at(second["secret"], at), typed):
                second["last"] = at
                return True
        return False
    if (mark := _spare(typed)) in second.get("spare", []):
        second["spare"].remove(mark)
        return True
    return False


def _mark(p: dict[str, Any]) -> str:
    """Changes with the password and with the second step, so that earlier sign-ins end."""
    return f"{p['salt']}.{p['second']['since']}" if p.get("second") else p["salt"]


def _key(name: str) -> str:
    return " ".join(name.split()).lower()


def weak(password: str, name: str) -> str | None:
    """What is wrong with a password that someone chose, or None. Length counts; there are no rules about signs and digits,
    because they lead to Password1! and nothing better."""
    plain = re.sub(r"[^a-z0-9]", "", password.lower())
    if len(password) < LEAST:
        return f"Use at least {LEAST} letters. Four words that do not belong together are easy to remember."
    if len(password) > 200:
        return "That is more than 200 letters."
    left = plain
    for known in sorted((*_USUAL, *re.findall(r"[a-z0-9]{3,}", name.lower())), key=len, reverse=True):
        left = left.replace(known, "")
    # 12345 and aaaaa count as one letter: each one just follows the one before
    left = "".join(c for i, c in enumerate(left) if not i or ord(c) - ord(left[i - 1]) not in (0, 1, -1))
    if len(set(password)) < 6 or (plain and len(left) < 5):
        return "That one is easy to guess. Four words that do not belong together are better."
    return None


class People:
    """A small file in a folder that only the sign-in service has."""

    def __init__(self, folder: Path) -> None:
        self.folder, self.file = folder, folder / "people.json"

    def all(self) -> dict[str, dict[str, Any]]:
        return json.loads(self.file.read_text("utf-8")) if self.file.exists() else {}

    def _save(self, name: str, text: str) -> None:
        new = self.folder / f".{name}.new"
        new.touch(0o600)
        new.write_text(text, "utf-8")
        new.replace(self.folder / name)  # all or nothing, also when the power goes

    @contextlib.contextmanager
    def changing(self) -> Iterator[dict[str, dict[str, Any]]]:
        """Read, change and save as one step, also when the `desk` command and the web page do it at the same moment."""
        with (self.folder / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            people = self.all()
            yield people
            self._save("people.json", json.dumps(people, ensure_ascii=False, indent=1))

    @staticmethod
    def tidy_name(name: str) -> str:
        if not re.fullmatch(r"[^\W_][\w.@+' -]{1,99}", name := " ".join(name.split())):
            raise ValueError("use 2 to 100 letters, digits, spaces or . @ + ' - _")
        return name

    def add(self, name: str) -> str:
        """Returns the password. For someone who is there already, it replaces the old one."""
        name = self.tidy_name(name)
        groups = ["".join(secrets.choice(_LETTERS) for _ in range(4)) for _ in range(5)]  # about 98 bits
        password, salt = "-".join(groups), secrets.token_bytes(16)
        got = _hash(password, salt)
        with self.changing() as people:
            old = people.get(_key(name), {})
            pid = old.get("id") or f"p-{uuid.uuid4().hex}"
            people[_key(name)] = {"id": pid, "name": name, "salt": salt.hex(), "hash": got.hex()}
            if "second" in old:  # a new password does not take the second step away
                people[_key(name)]["second"] = old["second"]
        return password

    def remove(self, name: str) -> bool:
        with self.changing() as people:
            return people.pop(_key(name), None) is not None

    def two_step_off(self, name: str) -> bool:
        with self.changing() as people:
            p = people.get(_key(name))
            return bool(p) and p.pop("second", None) is not None

    def signing_key(self) -> rsa.RSAPrivateKey:
        """Made at the first start and kept, so an update does not sign everyone out."""
        file = self.folder / "key.pem"
        if not file.exists():
            pem = new_key().private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
            self._save("key.pem", pem.decode())
        key = serialization.load_pem_private_key(file.read_bytes(), None)
        assert isinstance(key, rsa.RSAPrivateKey)
        return key


class Password:
    # Since people choose passwords, the name that is tried counts more than the address: a whole office comes in at nine from
    # one address, and someone who guesses can use many. One name from one address, one name from anywhere, one address.
    HERE, NAME, ADDRESS = Policy("here", 3, 8), Policy("name", 10, 30), Policy("address", 240, 240)
    NUMBER = Policy("number", 5, 8)  # six digits are a million: a guesser gets a few an hour, not all of them

    def __init__(self, people: People, signer: Signer, app_name: str, hops: int, guard: str = "") -> None:
        self.people, self.signer, self.app_name, self.hops = people, signer, app_name, hops
        self.limiter, self.guard = Limiter(), guard.rstrip("/")
        # One for everybody: two hundred people at once would otherwise mean two hundred of them, and no memory left.
        self.http = httpx.AsyncClient(timeout=20, limits=httpx.Limits(max_connections=8))

    async def _wait(self, request: Request, name: str) -> str:
        """Why this has to wait, or nothing."""
        address, key = (
            caller_address(request, self.hops),
            hashlib.sha256(_key(name[:200]).encode()).hexdigest()[:32],
        )
        for policy, who in ((self.ADDRESS, address), (self.HERE, f"{address} {key}"), (self.NAME, key)):
            ok, _, wait = await self.limiter.take(policy, who)
            if not ok:
                return f"Too many tries. Wait {math.ceil(wait)} seconds."
        return ""

    async def _make(self, password: str) -> dict[str, str]:
        salt = secrets.token_bytes(16)
        async with _ONE_AT_A_TIME:
            return {"salt": salt.hex(), "hash": (await asyncio.to_thread(_hash, password.strip(), salt)).hex()}

    # ---- newcomers
    async def invited(self, request: Request, code: str) -> tuple[dict[str, str] | None, str]:
        address = caller_address(request, self.hops)
        try:
            r = await self.http.post(  # the guard limits guesses by this address
                f"{self.guard}/guard/invitations/look", json={"code": code}, headers={"x-forwarded-for": address}
            )
            said = r.json()
        except (httpx.HTTPError, ValueError):
            return None, "The invitation cannot be checked right now. Try again in a minute."
        if r.status_code == 200:
            return said, ""
        if r.status_code == 429:
            return None, "Too many tries. Wait a minute."
        return None, "This invitation is not valid any more. Ask for a new one."

    async def choose(self, request: Request, code: str, username: str, password: str) -> tuple[Person | None, str]:
        try:
            name = self.people.tidy_name(username)
        except ValueError as e:
            return None, f"That name does not work: {e}."
        if why := weak(password.strip(), name):
            return None, why
        pid = "i-" + hashlib.sha256(f"person {code}".encode()).hexdigest()[:32]  # one invitation, one person
        made = await self._make(password)
        with self.people.changing() as people:
            if any(p["id"] == pid for p in people.values()):
                return (
                    None,
                    "Someone chose a password with this invitation already. If that was you, go back and sign in.",
                )
            if _key(name) in people:
                return None, "There is someone with that name already. Add a letter, or use your mail address."
            people[_key(name)] = {"id": pid, "name": name, **made}
        log.info("chose a password", extra={"person": pid})
        return Person(pid, name, int(time.time())), ""

    # ---- somebody who lost their password, with a link from an admin
    async def reset(
        self, request: Request, code: str, who: dict[str, str], password: str, number: str
    ) -> tuple[Person | None, str]:
        found = next((p for p in self.people.all().values() if p["id"] == who["resets"]), None)
        if not found:
            return None, "This person does not sign in with a password here."
        if why := weak(password.strip(), found["name"]):
            return None, why
        if found.get("second") and (why := await self._check_number(found["name"], number)):
            return None, why
        try:  # used up before anything changes, so that it works once
            r = await self.http.post(
                f"{self.guard}/guard/invitations/spend",
                json={"code": code},
                headers={"x-forwarded-for": caller_address(request, self.hops)},
            )
        except httpx.HTTPError:
            return None, "This cannot be done right now. Try again in a minute."
        if r.status_code != 200:
            return None, "This link is not valid any more. Ask for a new one."
        made = await self._make(password)
        with self.people.changing() as people:
            people[_key(found["name"])] |= made
        log.info("chose a new password with a link", extra={"person": found["id"]})
        return Person(found["id"], found["name"], int(time.time())), ""

    # ---- the second step
    async def _check_number(self, name: str, typed: str) -> str:
        """Why not, or nothing. A code that was right is used up."""
        ok, _, wait = await self.limiter.take(self.NUMBER, hashlib.sha256(_key(name).encode()).hexdigest()[:32])
        if not ok:
            return f"Too many tries. Wait {math.ceil(wait)} seconds."
        with self.people.changing() as people:
            p = people.get(_key(name))
            if p and p.get("second") and _fits(p["second"], typed):
                return ""
        log.warning("code refused")
        return "That code is not right. Take the newest one from your app, or a spare code."

    def waits_for(self, person: Person) -> str:
        p = self.people.all()[_key(person.name)]
        if not p.get("second"):
            return ""
        return self.signer.sign(
            {
                "iss": self.signer.issuer,
                "token_use": "second",  # the password was right; it is no sign-in yet
                "who": _key(person.name),
                "mark": _mark(p),
                "auth_time": person.since,
                "exp": int(time.time()) + 300,
            }
        )

    async def second(self, request: Request, pending: str, number: str) -> tuple[Person | None, str]:
        try:
            c = self.signer.read(pending)
        except jwt.PyJWTError:
            return None, "That took too long. Go back and sign in again."
        p = self.people.all().get(c.get("who", ""))
        if c.get("token_use") != "second" or not p or not hmac.compare_digest(c["mark"], _mark(p)):
            return None, "Go back and sign in again."
        if why := await self._check_number(p["name"], number):
            return None, why
        return Person(p["id"], p["name"], c["auth_time"]), ""

    def number_page(self, hidden: str, pending: str, problem: str) -> str:
        return self._page(
            "One more step",
            f"""<form method="post">{hidden}<input type="hidden" name="pending" value="{html.escape(pending)}">
<label>The 6 digits from your authenticator app, or a spare code<input name="number" required autofocus autocomplete="one-time-code" maxlength="20"></label>
<!--problem--><button>Sign in</button></form>""",
            problem,
        )

    async def second_step(self, person: Person | None, form: dict[str, str], request: Request) -> tuple[str, bool]:
        if person is None:
            return self._page("Two-step sign-in", '<p>Sign in first. <a href="/">Go to the site</a></p>'), False
        problem = ""
        if form:  # both ways need the password, so that an open computer is not enough
            again, problem = await self.enter(request, person.name, form.get("password", ""))
            if again is None:
                problem = "The password is not right." if problem == WRONG else problem
        p = self.people.all()[_key(person.name)]
        if form and not problem and p.get("second"):
            if not (problem := await self._check_number(person.name, form.get("number", ""))):
                self.people.two_step_off(person.name)
                log.info("turned two-step sign-in off", extra={"person": person.subject})
                done = '<p role="status">Two-step sign-in is off.</p><p><a href="/you">Back</a></p>'
                return self._page("Two-step sign-in", done), True
        elif form and not problem:
            spare = [
                "-".join("".join(secrets.choice(_LETTERS) for _ in range(5)) for _ in range(2)) for _ in range(10)
            ]
            with self.people.changing() as people:
                mine = people[_key(person.name)]
                new = {"secret": mine.get("second_new", ""), "spare": [_spare(c) for c in spare]}
                if new["secret"] and _fits(new, form.get("number", "")):
                    mine["second"] = new | {"since": int(time.time())}
                    del mine["second_new"]
                else:
                    problem = "That code is not right. Check that the app has the key, and take its newest code."
            if not problem:
                log.info("turned two-step sign-in on", extra={"person": person.subject})
                codes = "".join(f"<li><code>{c}</code></li>" for c in spare)
                return self._page(
                    "Two-step sign-in is on",
                    f"""<p role="status">From now on, signing in asks for a code. Everywhere else you are signed out.</p>
<p><b>Keep these spare codes</b> somewhere safe, such as a password manager. Each works once, for the day your phone is gone.
They are shown only now.</p><ul>{codes}</ul><p><a href="/you">I have kept them</a></p>""",
                ), True
        return self._second_form(person, problem), False

    def _second_form(self, person: Person, problem: str) -> str:
        fields = """<label>Your password<input name="password" type="password" required autocomplete="current-password" maxlength="200"></label>"""
        number = """<label>The 6 digits from your app<input name="number" required autocomplete="one-time-code" inputmode="numeric" maxlength="20"></label>"""
        p = self.people.all()[_key(person.name)]
        if p.get("second"):
            left = len(p["second"]["spare"])
            return self._page(
                "Two-step sign-in",
                f"""<p>It is <b>on</b> for {html.escape(person.name)}. Spare codes left: {left}.</p><p>To turn it off:</p>
<form method="post">{fields}{number.replace("from your app", "from your app, or a spare code").replace(' inputmode="numeric"', "")}
<!--problem--><button>Turn it off</button></form><p><a href="/you">Back</a></p>""",
                problem,
            )
        with self.people.changing() as people:  # the same key when the page is loaded again
            mine = people[_key(person.name)]
            secret = mine.setdefault("second_new", base64.b32encode(secrets.token_bytes(20)).decode())
        label = quote(f"{self.app_name}:{person.name}")
        link = f"otpauth://totp/{label}?secret={secret}&issuer={quote(self.app_name)}"
        return self._page(
            "Two-step sign-in",
            f"""<p>With it, a password alone is not enough to sign in as you.</p>
<ol><li>Open an authenticator app on your phone and choose to enter a setup key.</li>
<li>Type this key: <code style="overflow-wrap:anywhere">{" ".join(secret[i : i + 4] for i in range(0, len(secret), 4))}</code><br>
On the phone itself you can <a href="{html.escape(link)}">add it with one tap</a>.</li>
<li>Enter your password and the code that the app shows.</li></ol>
<form method="post">{fields}{number}<!--problem--><button>Turn it on</button></form><p><a href="/you">Back</a></p>""",
            problem,
        )

    async def change(self, request: Request, old: str, new: str) -> tuple[Person | None, str]:
        person = self.known(request)
        assert person
        if why := weak(new.strip(), person.name):
            return None, why
        again, problem = await self.enter(request, person.name, old)
        if again is None:
            return None, "The old password is not right." if problem == WRONG else problem
        made = await self._make(new)
        with self.people.changing() as people:
            people[_key(person.name)] |= made  # another salt, so every other sign-in with the old one ends
        log.info("changed a password", extra={"person": person.subject})
        return again, ""

    def known(self, request: Request) -> Person | None:
        try:
            c = self.signer.read(request.cookies.get(COOKIE, ""))
        except jwt.PyJWTError:
            return None
        p = self.people.all().get(c.get("who", ""))
        # `mark` changes with the password and the second step: a new one, or removing the person, ends every earlier sign-in.
        if c.get("token_use") != "cookie" or not p or not hmac.compare_digest(c["mark"], _mark(p)):
            return None
        return Person(p["id"], p["name"], c["auth_time"])

    async def enter(self, request: Request, username: str, password: str) -> tuple[Person | None, str]:
        if wait := await self._wait(request, username):
            return None, wait
        p = self.people.all().get(_key(username[:200]))
        async with _ONE_AT_A_TIME:  # the same work for a name that does not exist, so the time gives nothing away
            salt = bytes.fromhex(p["salt"]) if p else bytes(16)
            got = await asyncio.to_thread(_hash, password.strip()[:200], salt)
        if not p or not hmac.compare_digest(got, bytes.fromhex(p["hash"])):
            log.warning("sign-in refused")
            return None, WRONG
        log.info("signed in", extra={"person": p["id"]})
        return Person(p["id"], p["name"], int(time.time())), ""

    def remember(self, response: Response, person: Person) -> None:
        body = {
            "iss": self.signer.issuer,
            "token_use": "cookie",  # so that it is worth nothing as an access token
            "who": _key(person.name),
            "mark": _mark(self.people.all()[_key(person.name)]),
            "auth_time": person.since,
            "exp": person.since + STAY_S,
        }
        response.set_cookie(
            COOKIE, self.signer.sign(body), STAY_S, path="/login", secure=True, httponly=True, samesite="lax"
        )

    def forget(self, response: Response) -> None:
        response.delete_cookie(COOKIE, path="/login", secure=True, httponly=True, samesite="lax")

    def _page(self, title: str, body: str, problem: str = "") -> str:
        name = html.escape(self.app_name)
        bad = f'<p class="bad" role="alert">{html.escape(problem)}</p>' if problem else ""
        return f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<meta name="robots" content="noindex"><title>{title} - {name}</title>
<style>:root{{color-scheme:light dark}}body{{font:16px system-ui;max-width:22rem;margin:12vh auto;padding:0 1rem}}
input,button{{font:inherit;padding:.6rem;width:100%;box-sizing:border-box;margin:.3rem 0 1rem}}.bad{{color:#c22}}
@media (prefers-color-scheme:dark){{.bad{{color:#ff8a80}}}}</style>
<h1>{name}</h1>{body.replace("<!--problem-->", bad)}"""

    def page(self, hidden: str, problem: str, why: str = "") -> str:
        if not self.people.all():
            problem = (
                problem
                or "Nobody can sign in yet. Open the invitation link you were sent, or on the server, run: desk person NAME"
            )
        return self._page(
            "Sign in",
            f"""{f"<p>{html.escape(why)}</p>" if why else ""}<form method="post">{hidden}
<label>Name<input name="username" required autofocus autocomplete="username" autocapitalize="none" maxlength="100"></label>
<label>Password<input name="password" type="password" required autocomplete="current-password" maxlength="200"></label>
<!--problem--><button>Sign in</button></form>
<p>There is no sign-up. Someone who runs a workspace here can invite you.</p>""",
            problem,
        )

    def choose_page(self, hidden: str, problem: str, who: dict[str, str] | None, username: str) -> str:
        if who is None:
            return self._page("Invitation", "<!--problem-->", problem)
        if who.get("resets"):
            second = any(p["id"] == who["resets"] and p.get("second") for p in self.people.all().values())
            number = '<label>The 6 digits from your authenticator app, or a spare code<input name="number" required autocomplete="one-time-code" maxlength="20"></label>'
            return self._page(
                "Choose a new password",
                f"""<p>For {html.escape(who["name"])} in <b>{html.escape(who["workspace"])}</b>.</p>
<form method="post">{hidden}<input type="hidden" name="username" value="{html.escape(who["name"])}" autocomplete="username">
<label>A new password of your own<input name="password" type="password" required autofocus autocomplete="new-password" minlength="{LEAST}" maxlength="200"></label>
<label>Once more<input name="again" type="password" required autocomplete="new-password" maxlength="200"></label>
{number if second else ""}<!--problem--><button>Save it</button></form>
<p>At least {LEAST} letters. Nobody else sees it, not even an admin.</p>""",
                problem,
            )
        return self._page(
            "Choose a password",
            f"""<p>Welcome, {html.escape(who["name"])}. You are invited to <b>{html.escape(who["workspace"])}</b>.</p>
<form method="post">{hidden}
<label>Your name for signing in<input name="username" required value="{html.escape(username)}" autocomplete="username" autocapitalize="none" maxlength="100"></label>
<label>A password of your own<input name="password" type="password" required autofocus autocomplete="new-password" minlength="{LEAST}" maxlength="200"></label>
<label>Once more<input name="again" type="password" required autocomplete="new-password" maxlength="200"></label>
<!--problem--><button>Join</button></form>
<p>At least {LEAST} letters. Four words that do not belong together are easy to remember. Nobody else sees it, not even an admin.</p>""",
            problem,
        )

    def change_page(self, person: Person | None, problem: str, done: bool) -> str:
        if person is None:
            return self._page("Password", '<p>Sign in first. <a href="/">Go to the site</a></p>')
        if done:
            return self._page(
                "Password",
                '<p role="status">Your password is changed. Everywhere else you are signed out within the hour.</p><p><a href="/you">Back</a></p>',
            )
        return self._page(
            "Change your password",
            f"""<p>Signed in as {html.escape(person.name)}.</p><form method="post">
<input type="hidden" name="username" value="{html.escape(person.name)}" autocomplete="username">
<label>Your password now<input name="old" type="password" required autofocus autocomplete="current-password" maxlength="200"></label>
<label>The new one<input name="password" type="password" required autocomplete="new-password" minlength="{LEAST}" maxlength="200"></label>
<label>Once more<input name="again" type="password" required autocomplete="new-password" maxlength="200"></label>
<!--problem--><button>Change it</button></form><p><a href="/you">Back</a></p>""",
            problem,
        )


def main() -> FastAPI:
    issuer, console = os.environ.get("OIDC_ISSUER", ""), os.environ.get("CONSOLE_URL", "")
    if not issuer.startswith("https://") or not console.startswith("https://"):
        raise SystemExit("passwords may only travel over https: check OIDC_ISSUER and CONSOLE_URL")
    configure_logging("sign-in", os.environ.get("LOG_LEVEL", "INFO"))
    people = People(Path(os.environ.get("SIGN_IN_FOLDER", "/state")))
    signer = Signer(issuer, people.signing_key())
    hops = int(os.environ.get("TRUSTED_PROXY_HOPS", "1"))
    guard = os.environ.get("GUARD_INTERNAL_URL", "")
    door = Password(people, signer, os.environ.get("APP_NAME", "Agent Desk"), hops, guard)
    approvals = os.environ.get("OIDC_APPROVALS_CLIENT_ID", "approvals")
    app = create_app(
        signer,
        {os.environ.get("OIDC_CLIENT_ID", "console"), approvals},
        console,
        door,
        approvals,
        door if guard else None,
    )
    setup(app)
    return app


def command(args: list[str]) -> int:
    people = People(Path(os.environ.get("SIGN_IN_FOLDER", "/state")))
    match args:
        case ["add", name]:
            try:
                password = people.add(name)
            except ValueError as e:
                print(f"That name does not work: {e}")
                return 1
            print(f"\n  Name:      {' '.join(name.split())}\n  Password:  {password}\n")
            print("It is shown only now. Keep it in a password manager. Running this again makes a new one.")
        case ["remove", name]:
            if not people.remove(name):
                print("There is nobody with that name.")
                return 1
            print("Removed. Someone who is signed in now stays in for up to an hour.")
        case ["two-step-off", name]:
            if not people.two_step_off(name):
                print("There is nobody with that name who has two-step sign-in on.")
                return 1
            print("Off. They sign in with the password alone, and can turn it on again.")
        case ["people"]:
            names = (
                p["name"] + ("  (two-step sign-in)" if p.get("second") else "") for p in people.all().values()
            )
            print("\n".join(names) or "Nobody yet.")
        case _:
            print("Usage: add NAME, remove NAME, two-step-off NAME, or people")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(command(sys.argv[1:]))
