"""The sign-in protocol: OpenID Connect's authorization code with PKCE, and the kind of token Cognito issues.

Two sign-in pages use it. `app/devissuer.py` lets anyone in under any name and stays on your laptop.
`app/signin.py` asks for a password and serves the version on one small server. On AWS, Cognito does all of this.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import secrets
import time
import uuid
from dataclasses import dataclass
from typing import Annotated, Any, Protocol
from urllib.parse import urlencode

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse, Response

TOKEN_S = 3600


def new_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


class Signer:
    """Issues access tokens that look like Cognito's. Tests use it directly."""

    def __init__(self, issuer: str, key: rsa.RSAPrivateKey | None = None) -> None:
        self.issuer, self._key = issuer, key or new_key()
        public = jwt.algorithms.RSAAlgorithm.to_jwk(self._key.public_key(), as_dict=True)
        # Named after the key itself: another key must have another name, or servers go on trusting the old one.
        self.kid = hashlib.sha256(public["n"].encode()).hexdigest()[:16]
        self.jwks = {"keys": [{**public, "kid": self.kid, "use": "sig", "alg": "RS256"}]}

    def sign(self, body: dict[str, Any]) -> str:
        return jwt.encode(body, self._key, algorithm="RS256", headers={"kid": self.kid})

    def read(self, token: str) -> dict[str, Any]:
        """The contents of something this signer signed. Raises jwt.PyJWTError for anything else."""
        needs = {"require": ["exp"], "verify_aud": False}
        return jwt.decode(token, self._key.public_key(), algorithms=["RS256"], issuer=self.issuer, options=needs)

    def token(self, subject: str, client_id: str, *, age_s: int = 0, **claims: Any) -> str:
        now = int(time.time())
        body = {
            "iss": self.issuer,
            "sub": subject,
            "client_id": client_id,
            "token_use": "access",
            "iat": now,
            "exp": now + TOKEN_S,
            "auth_time": now - age_s,
            "jti": uuid.uuid4().hex,
        } | claims
        return self.sign(body)


@dataclass(frozen=True)
class Person:
    subject: str
    name: str
    since: int  # when they last proved who they are


class Door(Protocol):
    """What differs between the two sign-in pages."""

    def known(self, request: Request) -> Person | None:
        """Someone who is still signed in, from their cookie."""

    def page(self, hidden: str, problem: str, why: str = "") -> str:
        """The form. `hidden` must be inside it. `why` says what this sign-in is for."""

    async def enter(self, request: Request, username: str, password: str) -> tuple[Person | None, str]:
        """The person, or None and what to tell them."""

    def remember(self, response: Response, person: Person) -> None: ...
    def forget(self, response: Response) -> None: ...


APPROVALS = (
    "Money, approvals and people's access have a sign-in of their own. It asks again when your last one is more than "
    "15 minutes old, so that nobody can use a computer you left open."
)


def create_app(signer: Signer, clients: set[str], console_url: str, door: Door, approvals: str = "") -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    console = console_url.rstrip("/")
    app.add_middleware(CORSMiddleware, allow_origins=[console], allow_methods=["*"], allow_headers=["*"])
    codes: dict[str, dict[str, Any]] = {}

    def check(client_id: str, redirect_uri: str) -> None:
        if client_id not in clients or redirect_uri != f"{console}/signin":  # a code may go nowhere else
            raise HTTPException(400, "unknown client or address")

    def form(q: dict[str, str], problem: str = "", status: int = 200) -> Response:
        hidden = "".join(f'<input type="hidden" name="{k}" value="{html.escape(v)}">' for k, v in q.items())
        return HTMLResponse(
            door.page(hidden, problem, APPROVALS if approvals and q["client_id"] == approvals else ""),
            status,
            {
                "content-security-policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self' "
                f"{console}; frame-ancestors 'none'; base-uri 'none'",
                "referrer-policy": "no-referrer",
                "cache-control": "no-store",
            },
        )

    def back(person: Person, q: dict[str, str]) -> Response:
        now = time.time()
        for old in [c for c, v in codes.items() if v["until"] < now]:
            del codes[old]
        code = secrets.token_urlsafe(24)
        codes[code] = {**q, "person": person, "until": now + 60}
        return RedirectResponse(f"{q['redirect_uri']}?{urlencode({'code': code, 'state': q['state']})}", 303)

    @app.get("/.well-known/jwks.json")
    async def jwks() -> dict[str, Any]:
        return signer.jwks

    @app.get("/oauth2/authorize")
    async def ask(
        client_id: str,
        redirect_uri: str,
        state: str,
        code_challenge: str,
        request: Request,
        max_age: int | None = None,
        prompt: str = "",
    ) -> Response:
        check(client_id, redirect_uri)
        q = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "state": state,
            "code_challenge": code_challenge,
        }
        person = door.known(request)
        if person and prompt != "login" and (max_age is None or time.time() - person.since <= max_age):
            return back(person, q)
        return form(q)

    @app.post("/oauth2/authorize")
    async def answer(
        client_id: Annotated[str, Form()],
        redirect_uri: Annotated[str, Form()],
        state: Annotated[str, Form()],
        code_challenge: Annotated[str, Form()],
        request: Request,
        username: Annotated[str, Form()] = "",
        password: Annotated[str, Form()] = "",
    ) -> Response:
        check(client_id, redirect_uri)
        q = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "state": state,
            "code_challenge": code_challenge,
        }
        person, problem = await door.enter(request, username, password)
        if person is None:
            return form(q, problem, 401 if problem else 200)
        response = back(person, q)
        door.remember(response, person)
        return response

    @app.post("/oauth2/token")
    async def token(
        grant_type: Annotated[str, Form()],
        code: Annotated[str, Form()],
        client_id: Annotated[str, Form()],
        redirect_uri: Annotated[str, Form()],
        code_verifier: Annotated[str, Form()],
    ) -> dict[str, Any]:
        c = codes.pop(code, None)  # works once, whatever comes of it
        proof = base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode()).digest()).rstrip(b"=").decode()
        if (
            grant_type != "authorization_code"
            or not c
            or c["until"] < time.time()
            or (c["client_id"], c["redirect_uri"]) != (client_id, redirect_uri)
            or not hmac.compare_digest(c["code_challenge"].encode(), proof.encode())
        ):
            raise HTTPException(400, "invalid_grant")
        person: Person = c["person"]
        return {
            "access_token": signer.token(person.subject, client_id, age_s=int(time.time()) - person.since),
            "token_type": "Bearer",
            "expires_in": TOKEN_S,
        }

    @app.get("/logout")
    async def logout(logout_uri: str = "") -> Response:
        response = RedirectResponse(f"{console}/", 303)
        door.forget(response)
        return response

    return app
