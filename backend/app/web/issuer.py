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
from typing import Annotated, Any, Protocol, runtime_checkable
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


class Newcomers(Protocol):
    """A door where people with an invitation choose a password of their own, and change it later."""

    async def invited(self, request: Request, code: str) -> tuple[dict[str, str] | None, str]:
        """{name, workspace} of an open invitation, or None and what to tell them."""

    async def choose(
        self, request: Request, code: str, username: str, password: str
    ) -> tuple[Person | None, str]: ...
    async def change(self, request: Request, old: str, new: str) -> tuple[Person | None, str]: ...
    async def reset(
        self, request: Request, code: str, who: dict[str, str], password: str, number: str
    ) -> tuple[Person | None, str]: ...
    def choose_page(self, hidden: str, problem: str, who: dict[str, str] | None, username: str) -> str: ...
    def change_page(self, person: Person | None, problem: str, done: bool) -> str: ...


@runtime_checkable
class TwoSteps(Protocol):
    """A door where a person can ask for a second step: a code after the password."""

    def waits_for(self, person: Person) -> str:
        """For someone with a second step: what the page that asks for the code has to send back. Else nothing."""

    async def second(self, request: Request, pending: str, number: str) -> tuple[Person | None, str]: ...
    def number_page(self, hidden: str, pending: str, problem: str) -> str: ...
    async def second_step(self, person: Person | None, form: dict[str, str], request: Request) -> tuple[str, bool]:
        """The page that turns the second step on and off, and whether the sign-in has to be remembered anew."""


APPROVALS = (
    "Money, approvals and people's access have a sign-in of their own. It asks again when your last one is more than "
    "15 minutes old, so that nobody can use a computer you left open."
)


def create_app(
    signer: Signer,
    clients: set[str],
    console_url: str,
    door: Door,
    approvals: str = "",
    newcomers: Newcomers | None = None,
) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    steps = door if isinstance(door, TwoSteps) else None
    console = console_url.rstrip("/")
    app.add_middleware(CORSMiddleware, allow_origins=[console], allow_methods=["*"], allow_headers=["*"])
    codes: dict[str, dict[str, Any]] = {}

    def check(client_id: str, redirect_uri: str) -> None:
        if client_id not in clients or redirect_uri != f"{console}/signin":  # a code may go nowhere else
            raise HTTPException(400, "unknown client or address")

    def hide(q: dict[str, str]) -> str:
        return "".join(f'<input type="hidden" name="{k}" value="{html.escape(v)}">' for k, v in q.items())

    def form(q: dict[str, str], problem: str = "", status: int = 200) -> Response:
        why = APPROVALS if approvals and q["client_id"] == approvals else ""
        return shown(door.page(hide(q), problem, why), status)

    def shown(page: str, status: int = 200) -> Response:
        return HTMLResponse(
            page,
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
        pending: Annotated[str, Form()] = "",  # the password was right, and a code is asked
        number: Annotated[str, Form()] = "",
    ) -> Response:
        check(client_id, redirect_uri)
        q = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "state": state,
            "code_challenge": code_challenge,
        }
        if pending and steps:
            person, problem = await steps.second(request, pending, number)
            if person is None:
                return shown(steps.number_page(hide(q), pending, problem), 401)
        else:
            person, problem = await door.enter(request, username, password)
            if person is None:
                return form(q, problem, 401 if problem else 200)
            if steps and (waiting := steps.waits_for(person)):
                return shown(steps.number_page(hide(q), waiting, ""))
        response = back(person, q)
        door.remember(response, person)
        return response

    if steps:

        async def two_step(request: Request) -> Response:
            person = door.known(request)  # the cookie is SameSite=lax, so another site cannot send this for them
            sent = dict(await request.form()) if request.method == "POST" else {}
            page, anew = await steps.second_step(person, {k: str(v) for k, v in sent.items()}, request)
            response = shown(page, 200 if person else 401)
            if anew and person:
                door.remember(response, person)
            return response

        app.add_api_route("/two-step", two_step, methods=["GET", "POST"])

    if newcomers:

        @app.post("/choose")
        async def choose(
            client_id: Annotated[str, Form()],
            redirect_uri: Annotated[str, Form()],
            state: Annotated[str, Form()],
            code_challenge: Annotated[str, Form()],
            invitation: Annotated[str, Form()],  # in the body: an address ends up in logs
            request: Request,
            username: Annotated[str, Form()] = "",
            password: Annotated[str, Form()] = "",
            again: Annotated[str, Form()] = "",
            number: Annotated[str, Form()] = "",
        ) -> Response:
            """From the invitation link: first the empty form, then the same with a name and a password."""
            check(client_id, redirect_uri)
            q = {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "state": state,
                "code_challenge": code_challenge,
            }
            hidden = hide(q | {"invitation": invitation})
            who, problem = await newcomers.invited(request, invitation)
            if who is None or not (username or password):
                page = newcomers.choose_page(hidden, problem, who, username or (who or {}).get("name", ""))
                return shown(page, 400 if problem else 200)
            person = None
            if password != again:
                problem = "The two passwords are not the same."
            elif who.get("resets"):
                person, problem = await newcomers.reset(request, invitation, who, password, number)
            else:
                person, problem = await newcomers.choose(request, invitation, username, password)
            if person is None:
                return shown(newcomers.choose_page(hidden, problem, who, username), 400)
            response = back(person, q)
            door.remember(response, person)
            return response

        @app.get("/password")
        async def password_page(request: Request) -> Response:
            return shown(newcomers.change_page(door.known(request), "", False))

        @app.post("/password")
        async def change_password(
            request: Request,
            old: Annotated[str, Form()] = "",
            password: Annotated[str, Form()] = "",
            again: Annotated[str, Form()] = "",
        ) -> Response:
            person = door.known(request)  # the cookie is SameSite=lax, so another site cannot send this for them
            if person is None:
                return shown(newcomers.change_page(None, "", False), 401)
            if password != again:
                return shown(newcomers.change_page(person, "The two new passwords are not the same.", False), 400)
            new, problem = await newcomers.change(request, old, password)
            if new is None:
                return shown(newcomers.change_page(person, problem, False), 400)
            response = shown(newcomers.change_page(new, "", True))
            door.remember(response, new)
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
