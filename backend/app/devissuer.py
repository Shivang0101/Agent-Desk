"""A stand-in sign-in page for your laptop, so the real token checks run without a Cognito account.

    uvicorn app.devissuer:main --factory --port 8080

It speaks the same protocol as Cognito (authorization code with PKCE) and issues the same kind of
token. Anyone can sign in as anyone, so it refuses to start in production.
"""

from __future__ import annotations

import base64
import hashlib
import html
import os
import secrets
import time
import uuid
from typing import Annotated, Any
from urllib.parse import quote, unquote, urlencode

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse, Response


class Signer:
    """Issues tokens that look like Cognito access tokens. Tests use it directly."""

    def __init__(self, issuer: str) -> None:
        self.issuer, self._key = issuer, rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = secrets.token_hex(4)  # a new key at every start needs a new name, or servers trust the old one
        self.jwks = {
            "keys": [
                {
                    **jwt.algorithms.RSAAlgorithm.to_jwk(self._key.public_key(), as_dict=True),
                    "kid": self.kid,
                    "use": "sig",
                    "alg": "RS256",
                }
            ]
        }

    def token(self, subject: str, client_id: str, *, age_s: int = 0, **claims: Any) -> str:
        now = int(time.time())
        body = {
            "iss": self.issuer,
            "sub": subject,
            "client_id": client_id,
            "token_use": "access",
            "iat": now,
            "exp": now + 3600,
            "auth_time": now - age_s,
            "jti": uuid.uuid4().hex,
        } | claims
        return jwt.encode(body, self._key, algorithm="RS256", headers={"kid": self.kid})


def create_app(issuer: str, clients: set[str], redirect_prefix: str) -> FastAPI:
    app, signer = FastAPI(docs_url=None, redoc_url=None, openapi_url=None), Signer(issuer)
    app.add_middleware(
        CORSMiddleware, allow_origins=[redirect_prefix.rstrip("/")], allow_methods=["*"], allow_headers=["*"]
    )
    codes: dict[str, dict[str, Any]] = {}

    @app.get("/.well-known/jwks.json")
    async def jwks() -> dict[str, Any]:
        return signer.jwks

    @app.get("/oauth2/authorize")
    async def page(
        client_id: str,
        redirect_uri: str,
        state: str,
        code_challenge: str,
        request: Request,
        max_age: int | None = None,
        prompt: str = "",
    ) -> Response:
        if client_id not in clients or not redirect_uri.startswith(redirect_prefix):
            raise HTTPException(400, "unknown client or address")
        name, _, when = request.cookies.get("dev_login", "").rpartition("|")
        recent = max_age is None or time.time() - int(when or 0) <= max_age
        if name and recent and prompt != "login":  # still signed in
            return _back(unquote(name), int(when), client_id, redirect_uri, state, code_challenge)
        hidden = "".join(
            f'<input type="hidden" name="{k}" value="{html.escape(v)}">'
            for k, v in {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "state": state,
                "code_challenge": code_challenge,
            }.items()
        )
        return HTMLResponse(
            '<!doctype html><title>Local sign-in</title><body style="font:16px system-ui;max-width:22rem;margin:15vh auto">'
            "<h1>Local sign-in</h1><p>This page stands in for Cognito on your laptop. Type any name; the same name is the same person.</p>"
            f'<form method="post">{hidden}<input name="username" required autofocus placeholder="Name" style="font:inherit;padding:.5rem;width:100%">'
            '<p><button style="font:inherit;padding:.5rem 1rem">Sign in</button></form>'
        )

    @app.post("/oauth2/authorize")
    async def signed_in(
        client_id: Annotated[str, Form()],
        redirect_uri: Annotated[str, Form()],
        state: Annotated[str, Form()],
        code_challenge: Annotated[str, Form()],
        request: Request,
        username: Annotated[str, Form()] = "",
    ) -> Response:
        if client_id not in clients or not redirect_uri.startswith(redirect_prefix):
            raise HTTPException(400, "unknown client or address")
        username = " ".join(username.split())[:60]
        if not username:
            return await page(client_id, redirect_uri, state, code_challenge, request, prompt="login")
        now = int(time.time())
        r = _back(username, now, client_id, redirect_uri, state, code_challenge)
        r.set_cookie("dev_login", f"{quote(username)}|{now}", httponly=True, samesite="lax")
        return r

    def _back(name: str, when: int, client_id: str, redirect_uri: str, state: str, challenge: str) -> Response:
        code = secrets.token_urlsafe(24)
        codes[code] = {
            "name": name,
            "when": when,
            "client": client_id,
            "redirect": redirect_uri,
            "challenge": challenge,
            "until": time.time() + 60,
        }
        return RedirectResponse(f"{redirect_uri}?{urlencode({'code': code, 'state': state})}", 303)

    @app.post("/oauth2/token")
    async def token(
        grant_type: Annotated[str, Form()],
        code: Annotated[str, Form()],
        client_id: Annotated[str, Form()],
        redirect_uri: Annotated[str, Form()],
        code_verifier: Annotated[str, Form()],
    ) -> dict[str, Any]:
        c = codes.pop(code, None)
        proof = base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode()).digest()).rstrip(b"=").decode()
        if (
            grant_type != "authorization_code"
            or not c
            or c["until"] < time.time()
            or (c["client"], c["redirect"], c["challenge"]) != (client_id, redirect_uri, proof)
        ):
            raise HTTPException(400, "invalid_grant")
        subject = "dev-" + hashlib.sha256(c["name"].lower().encode()).hexdigest()[:24]
        return {
            "access_token": signer.token(subject, client_id, age_s=int(time.time()) - c["when"]),
            "token_type": "Bearer",
            "expires_in": 3600,
        }

    @app.get("/logout")
    async def logout(logout_uri: str) -> Response:
        r = RedirectResponse(logout_uri if logout_uri.startswith(redirect_prefix) else redirect_prefix, 303)
        r.delete_cookie("dev_login")
        return r

    return app


def main() -> FastAPI:
    if os.environ.get("APP_ENV", "local") not in ("local", "test"):
        raise SystemExit("the local sign-in page is not for production")
    return create_app(
        os.environ.get("OIDC_ISSUER", "http://localhost:8080"),
        {os.environ.get("OIDC_CLIENT_ID", "console"), os.environ.get("OIDC_APPROVALS_CLIENT_ID", "approvals")},
        os.environ.get("CONSOLE_URL", "http://localhost:3000"),
    )
