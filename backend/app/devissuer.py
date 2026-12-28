"""A stand-in sign-in page for your laptop, so the real token checks run without an account anywhere.

    uvicorn app.devissuer:main --factory --port 8080

Anyone can sign in as anyone, so it refuses to start anywhere else. The protocol is in `app/web/issuer.py`.
"""

from __future__ import annotations

import hashlib
import os
import time
from urllib.parse import quote, unquote

from fastapi import FastAPI, Request
from fastapi.responses import Response

from app.web.issuer import Person, Signer
from app.web.issuer import create_app as protocol


class AnyName:
    @staticmethod
    def _person(name: str, since: int) -> Person:
        return Person("dev-" + hashlib.sha256(name.lower().encode()).hexdigest()[:24], name, since)

    def known(self, request: Request) -> Person | None:
        name, _, when = request.cookies.get("dev_login", "").rpartition("|")
        return self._person(unquote(name), int(when)) if name and when.isdigit() else None

    def page(self, hidden: str, problem: str, why: str = "") -> str:
        return (
            '<!doctype html><title>Local sign-in</title><body style="font:16px system-ui;max-width:22rem;margin:15vh auto">'
            "<h1>Local sign-in</h1><p>This page stands in for a real one on your laptop. Type any name; the same name is the same person.</p>"
            f'<form method="post">{hidden}<input name="username" required autofocus placeholder="Name" style="font:inherit;padding:.5rem;width:100%">'
            '<p><button style="font:inherit;padding:.5rem 1rem">Sign in</button></form>'
        )

    async def enter(self, request: Request, username: str, password: str) -> tuple[Person | None, str]:
        name = " ".join(username.split())[:60]
        return (self._person(name, int(time.time())) if name else None), ""

    def remember(self, response: Response, person: Person) -> None:
        response.set_cookie("dev_login", f"{quote(person.name)}|{person.since}", httponly=True, samesite="lax")

    def forget(self, response: Response) -> None:
        response.delete_cookie("dev_login")


def create_app(issuer: str, clients: set[str], console_url: str) -> FastAPI:
    return protocol(Signer(issuer), clients, console_url, AnyName())


def main() -> FastAPI:
    if os.environ.get("APP_ENV", "local") not in ("local", "test"):
        raise SystemExit("the local sign-in page lets anyone in and must not run on a server")
    return create_app(
        os.environ.get("OIDC_ISSUER", "http://localhost:8080"),
        {os.environ.get("OIDC_CLIENT_ID", "console"), os.environ.get("OIDC_APPROVALS_CLIENT_ID", "approvals")},
        os.environ.get("CONSOLE_URL", "http://localhost:3000"),
    )
