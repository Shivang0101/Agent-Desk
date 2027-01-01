"""The sign-in page of a small server: a name and a password.

    uvicorn app.signin:main --factory --port 8080
    python -m app.signin add NAME         a new password for someone, printed once
    python -m app.signin remove NAME
    python -m app.signin people

Nobody can sign up here. There are two ways in: the person who runs the server adds someone, and this program makes
the password; or an admin invites them on the website, and they choose their own password with that invitation. The
guard is asked whether an invitation is open, because this program has no way into the database. It keeps a scrypt
hash, never the password itself. Who may do what is not decided here either: someone who signs in without an
invitation to a workspace sees an empty console.
"""

from __future__ import annotations

import asyncio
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
            pid = people.get(_key(name), {}).get("id") or f"p-{uuid.uuid4().hex}"
            people[_key(name)] = {"id": pid, "name": name, "salt": salt.hex(), "hash": got.hex()}
        return password

    def remove(self, name: str) -> bool:
        with self.changing() as people:
            return people.pop(_key(name), None) is not None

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
        # `mark` changes with the password: a new one, or removing the person, ends every earlier sign-in here.
        if c.get("token_use") != "cookie" or not p or not hmac.compare_digest(c["mark"], p["salt"]):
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
            "mark": self.people.all()[_key(person.name)]["salt"],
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
        case ["people"]:
            print("\n".join(p["name"] for p in people.all().values()) or "Nobody yet.")
        case _:
            print("Usage: add NAME, remove NAME, or people")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(command(sys.argv[1:]))
