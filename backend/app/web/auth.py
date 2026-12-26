"""Checks sign-in tokens from any OpenID Connect provider (Cognito on AWS).

There are two sign-ins, and each service accepts exactly one:
  - the everyday sign-in, used by the api;
  - the approvals sign-in, used by the guard. The api never sees these tokens, so even a completely
    taken-over api cannot answer an approval.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Protocol

import jwt
from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool

log = logging.getLogger(__name__)

# Public-key algorithms only. Allowing HS256 would let anyone who can read the public key sign tokens.
ALGORITHMS = ["RS256", "RS384", "RS512", "PS256", "ES256", "ES384"]


class AuthError(Exception):
    """The token was refused. The message is safe to show."""


class KeySource(Protocol):
    def get_signing_key_from_jwt(self, token: str) -> Any: ...


@dataclass(frozen=True)
class Login:
    subject: str
    auth_time: int  # when the person last typed their password, in seconds since 1970


class TokenVerifier:
    def __init__(
        self, issuer: str, client_id: str, jwks_url: str | None = None, keys: KeySource | None = None
    ) -> None:
        self.issuer, self.client_id = issuer.rstrip("/"), client_id
        self.keys: KeySource = keys or jwt.PyJWKClient(
            jwks_url or f"{self.issuer}/.well-known/jwks.json", lifespan=300, timeout=5
        )

    def verify(self, token: str) -> Login:
        try:
            if jwt.get_unverified_header(token).get("alg") not in ALGORITHMS:
                raise AuthError("unsupported token")
            claims = jwt.decode(
                token,
                self.keys.get_signing_key_from_jwt(token).key,
                algorithms=ALGORITHMS,
                issuer=self.issuer,
                leeway=30,
                options={"require": ["exp", "iat", "iss", "sub"], "verify_aud": False},
            )
        except jwt.ExpiredSignatureError:
            raise AuthError("your sign-in has expired") from None
        except jwt.PyJWKClientConnectionError as e:  # not the person's fault; a 401 would sign them out
            log.error("cannot fetch the sign-in keys", extra={"error": str(e)[:300]})
            raise HTTPException(503, "sign-in cannot be checked right now; please try again in a minute") from None
        except jwt.PyJWTError:
            raise AuthError("invalid token") from None
        aud = claims.get("aud")
        if self.client_id not in ({aud} if isinstance(aud, str) else set(aud or [])) | {claims.get("client_id")}:
            raise AuthError("this token was issued for a different sign-in")
        if claims.get("token_use", "access") != "access":  # Cognito also issues id tokens; those are not for APIs
            raise AuthError("an access token is needed")
        return Login(subject=str(claims["sub"]), auth_time=int(claims.get("auth_time") or 0))


def unauthorized(detail: str) -> HTTPException:
    return HTTPException(401, detail, headers={"WWW-Authenticate": "Bearer"})


def bearer(request: Request) -> str:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise unauthorized("please sign in")
    return token.strip()


async def verify(verifier: TokenVerifier, token: str) -> Login:
    try:
        return await run_in_threadpool(verifier.verify, token)  # may fetch the provider's public keys
    except AuthError as e:
        raise unauthorized(str(e)) from None
