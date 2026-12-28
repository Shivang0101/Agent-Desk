"""The sign-in page of a small server: a name and a password.

    uvicorn app.signin:main --factory --port 8080
    python -m app.signin add NAME         a new password for someone, printed once
    python -m app.signin remove NAME
    python -m app.signin people

Nobody can sign up here. The person who runs the server adds people, and this program makes every password,
so there is no weak one to guess. It keeps a scrypt hash, never the password itself. Who may do what is not
decided here either: someone who signs in without an invitation to a workspace sees an empty console.
"""

from __future__ import annotations

import asyncio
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
from pathlib import Path
from typing import Any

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


def _hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)


def _key(name: str) -> str:
    return " ".join(name.split()).lower()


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

    def add(self, name: str) -> str:
        """Returns the password. For someone who is there already, it replaces the old one."""
        if not re.fullmatch(r"[^\W_][\w.@+' -]{1,99}", name := " ".join(name.split())):
            raise ValueError("use 2 to 100 letters, digits, spaces or . @ + ' - _")
        people = self.all()
        groups = ["".join(secrets.choice(_LETTERS) for _ in range(4)) for _ in range(5)]  # about 98 bits
        password, salt = "-".join(groups), secrets.token_bytes(16)
        people[_key(name)] = {
            "id": people.get(_key(name), {}).get("id") or f"p-{uuid.uuid4().hex}",
            "name": name,
            "salt": salt.hex(),
            "hash": _hash(password, salt).hex(),
        }
        self._save("people.json", json.dumps(people, ensure_ascii=False, indent=1))
        return password

    def remove(self, name: str) -> bool:
        people = self.all()
        found = people.pop(_key(name), None)
        self._save("people.json", json.dumps(people, ensure_ascii=False, indent=1))
        return found is not None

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
    def __init__(self, people: People, signer: Signer, app_name: str, hops: int) -> None:
        self.people, self.signer, self.app_name, self.hops = people, signer, app_name, hops
        self.limiter, self.tries = Limiter(), Policy("signin", 12)  # two at once, then one every five seconds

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
        ok, _, wait = await self.limiter.take(self.tries, caller_address(request, self.hops))
        if not ok:
            return None, f"Too many tries. Wait {math.ceil(wait)} seconds."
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

    def page(self, hidden: str, problem: str, why: str = "") -> str:
        name = html.escape(self.app_name)
        if not self.people.all():
            problem = problem or "Nobody can sign in yet. On the server, run: desk person NAME"
        return f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<meta name="robots" content="noindex"><title>Sign in - {name}</title>
<style>:root{{color-scheme:light dark}}body{{font:16px system-ui;max-width:22rem;margin:12vh auto;padding:0 1rem}}
input,button{{font:inherit;padding:.6rem;width:100%;box-sizing:border-box;margin:.3rem 0 1rem}}.bad{{color:#c22}}</style>
<h1>{name}</h1>{f"<p>{html.escape(why)}</p>" if why else ""}<form method="post">{hidden}
<label>Name<input name="username" required autofocus autocomplete="username" autocapitalize="none" maxlength="100"></label>
<label>Password<input name="password" type="password" required autocomplete="current-password" maxlength="100"></label>
{f'<p class="bad" role="alert">{html.escape(problem)}</p>' if problem else ""}<button>Sign in</button></form>
<p>There is no sign-up. The person who runs this site adds people.</p>"""


def main() -> FastAPI:
    issuer, console = os.environ.get("OIDC_ISSUER", ""), os.environ.get("CONSOLE_URL", "")
    if not issuer.startswith("https://") or not console.startswith("https://"):
        raise SystemExit("passwords may only travel over https: check OIDC_ISSUER and CONSOLE_URL")
    configure_logging("sign-in", os.environ.get("LOG_LEVEL", "INFO"))
    people = People(Path(os.environ.get("SIGN_IN_FOLDER", "/state")))
    signer = Signer(issuer, people.signing_key())
    hops = int(os.environ.get("TRUSTED_PROXY_HOPS", "1"))
    door = Password(people, signer, os.environ.get("APP_NAME", "Agent Desk"), hops)
    approvals = os.environ.get("OIDC_APPROVALS_CLIENT_ID", "approvals")
    app = create_app(signer, {os.environ.get("OIDC_CLIENT_ID", "console"), approvals}, console, door, approvals)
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
