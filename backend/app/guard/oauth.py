"""Signing in to a connected app (OAuth 2.1, as the MCP specification asks for it).

The person is sent to the app's own sign-in page and comes back with a one-time code. The resulting
tokens go straight into the vault: the browser, the api and the agent never see them. What we need to
remember between the two steps sits in a table only the guard can read, and is deleted on first use.

The app sends the browser back to the console, which hands the code to us with the person's own
sign-in. That way a link started by one person and finished by another is refused; otherwise someone
could trick a colleague into connecting the colleague's account to theirs.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode, urlparse
from uuid import UUID

import httpx

from app.db import Row, Tx
from app.guard import google
from app.guard.vault import Vault
from app.safety.netguard import check_url
from app.settings import Settings


class OAuthError(Exception):
    status = 502  # the other side did not play along


class BadLink(OAuthError):
    status = 400


class Ended(OAuthError):
    """The app does not renew our access any more; the person has to sign in there again."""


class OAuth:
    def __init__(self, st: Settings, vault: Vault, http: httpx.AsyncClient) -> None:
        self.st, self.vault, self.http = (
            st,
            vault,
            http,
        )  # http is the guarded client: these addresses are not ours

    @property
    def redirect_uri(self) -> str:
        return f"{self.st.console_url.rstrip('/')}/connectors"

    async def _json(self, method: str, url: str, **kw: Any) -> tuple[int, dict[str, Any]]:
        check_url(url, allow_private=self.st.allow_private_destinations)
        try:
            r = await self.http.request(method, url, **kw)
        except httpx.HTTPError as e:
            raise OAuthError(f"the app did not answer ({type(e).__name__})") from None
        try:
            data = r.json()
        except ValueError:
            data = {}
        return r.status_code, data if isinstance(data, dict) else {}

    def _google(self) -> tuple[str, str]:
        """The site's own app at Google, which the person who runs it makes once."""
        client, secret = self.st.google_client_id, self.st.google_client_secret
        if not client or not secret:
            raise BadLink(
                "Google is not set up on this site yet. On the server: desk key GOOGLE_CLIENT_ID, then desk key GOOGLE_CLIENT_SECRET"
            )
        return client, secret.get_secret_value()

    async def discover(self, mcp_url: str) -> dict[str, Any]:
        if app := google.of(
            mcp_url
        ):  # Google's addresses are fixed, and it is asked for no more than this app needs
            return {
                "authorization_endpoint": google.AUTHORIZE,
                "token_endpoint": google.EXCHANGE,
                "scopes": list(app.scopes),
            }
        u = urlparse(mcp_url)
        origin, path = f"{u.scheme}://{u.netloc}", u.path.rstrip("/")
        server, scopes = origin, None
        for candidate in dict.fromkeys(
            [
                f"{origin}/.well-known/oauth-protected-resource{path}",
                f"{origin}/.well-known/oauth-protected-resource",
            ]
        ):
            status, data = await self._json("GET", candidate)
            servers = data.get("authorization_servers")
            if status == 200 and isinstance(servers, list) and servers and isinstance(servers[0], str):
                server, scopes = servers[0].rstrip("/"), data.get("scopes_supported")
                break
        s = urlparse(server)
        host = f"{s.scheme}://{s.netloc}"
        for candidate in dict.fromkeys(  # the standard puts a server's own path at the end; not everyone does
            [
                f"{host}/.well-known/oauth-authorization-server{s.path}",
                f"{host}/.well-known/openid-configuration{s.path}",
                f"{server}/.well-known/oauth-authorization-server",
                f"{server}/.well-known/openid-configuration",
            ]
        ):
            status, data = await self._json("GET", candidate)
            ends = [data.get("authorization_endpoint"), data.get("token_endpoint")]
            if status == 200 and all(isinstance(e, str) for e in ends):
                check_url(data["authorization_endpoint"], allow_private=self.st.allow_private_destinations)
                # What this app needs, not everything its sign-in server could give.
                data["scopes"] = scopes if isinstance(scopes, list) else []
                return data
        raise OAuthError("this app does not say how to sign in to it")

    async def _client_id(self, tx: Tx, install: Row, meta: dict[str, Any]) -> str:
        # We are known there under one address to come back to, so a new address needs a new registration.
        name = f"client_id {self.redirect_uri}"
        known = await self.vault.get(tx, install["tenant_id"], "connector", install["id"], name)
        if known:
            return known
        if not meta.get("registration_endpoint"):
            raise OAuthError("this app needs a client registered by hand, which is not supported yet")
        status, data = await self._json(
            "POST",
            meta["registration_endpoint"],
            json={
                "client_name": self.st.app_name,
                "redirect_uris": [self.redirect_uri],
                "response_types": ["code"],
                "grant_types": ["authorization_code", "refresh_token"],
                "token_endpoint_auth_method": "none",
            },
        )
        if status >= 300 or not isinstance(data.get("client_id"), str):
            raise OAuthError(f"the app refused to register us ({status})")
        await self.vault.put(tx, install["tenant_id"], "connector", install["id"], name, data["client_id"])
        return data["client_id"]

    async def start(self, tx: Tx, install: Row, member_id: UUID) -> str:
        meta = await self.discover(install["mcp_url"])
        app = google.of(install["mcp_url"])
        client_id = self._google()[0] if app else await self._client_id(tx, install, meta)
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        await tx.run(
            "INSERT INTO oauth_states (state_hash, tenant_id, member_id, install_id, verifier, expires_at) "
            "VALUES (:h, :t, :m, :i, :v, now() + interval '10 minutes')",
            h=hashlib.sha256(state.encode()).hexdigest(),
            t=install["tenant_id"],
            m=member_id,
            i=install["id"],
            v=verifier,
        )
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        query = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": self.redirect_uri,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": install["mcp_url"],
        }
        if meta["scopes"]:
            query["scope"] = " ".join(str(x) for x in meta["scopes"])
        if app:  # without these Google gives a token for one hour and nothing to renew it with
            del query["resource"]
            query |= {"access_type": "offline", "prompt": "consent"}
        end = meta["authorization_endpoint"]
        return f"{end}{'&' if '?' in end else '?'}{urlencode(query)}"

    async def finish(self, tx: Tx, state: str, code: str, member_id: UUID) -> UUID:
        row = await tx.one(
            "DELETE FROM oauth_states WHERE state_hash = :h RETURNING *, expires_at > now() AS fresh",
            h=hashlib.sha256(state.encode()).hexdigest(),
        )
        if not row or not row["fresh"] or row["member_id"] != member_id:
            raise BadLink("this sign-in link is no longer valid; please start again")
        install = await tx.one("SELECT * FROM connector_installs WHERE id = :i", i=row["install_id"])
        assert install
        await self._token(
            tx,
            install,
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.redirect_uri,
                "code_verifier": row["verifier"],
            },
        )
        await tx.run("UPDATE connector_installs SET status = 'active' WHERE id = :i", i=install["id"])
        return install["id"]

    async def _token(self, tx: Tx, install: Row, form: dict[str, str]) -> str:
        meta = await self.discover(install["mcp_url"])
        if google.of(install["mcp_url"]):
            client, secret = self._google()
            form |= {"client_id": client, "client_secret": secret}
        else:
            form |= {"client_id": await self._client_id(tx, install, meta), "resource": install["mcp_url"]}
        status, tok = await self._json("POST", meta["token_endpoint"], data=form)
        if status in (400, 401) and form["grant_type"] == "refresh_token":
            raise Ended("this connection has expired; connect it again")
        if status >= 300 or not isinstance(tok.get("access_token"), str):
            raise OAuthError(f"the app refused the sign-in ({status})")
        try:
            seconds = min(max(int(tok.get("expires_in") or 3600), 0), 365 * 86400)
        except (TypeError, ValueError):
            seconds = 3600
        expires = datetime.now(UTC) + timedelta(seconds=seconds)
        await self.vault.put(
            tx, install["tenant_id"], "connector", install["id"], "access_token", tok["access_token"], expires
        )
        if isinstance(tok.get("refresh_token"), str):
            await self.vault.put(
                tx, install["tenant_id"], "connector", install["id"], "refresh_token", tok["refresh_token"]
            )
        return tok["access_token"]

    async def access_token(self, tx: Tx, install: Row) -> str | None:
        """The token to use right now, renewed if it is about to run out."""
        t, i = install["tenant_id"], install["id"]
        token, expires = await self.vault.get_with_expiry(tx, t, "connector", i, "access_token")
        if install["auth_kind"] != "oauth" or (
            token and (expires is None or expires > datetime.now(UTC) + timedelta(seconds=60))
        ):
            return token
        # One renewal at a time: many providers cancel a refresh token once it has been used.
        await tx.run("SELECT pg_advisory_xact_lock(hashtext('oauth'), hashtext(:i))", i=str(i))
        again, expires = await self.vault.get_with_expiry(tx, t, "connector", i, "access_token")
        if again and again != token:
            return again
        refresh = await self.vault.get(tx, t, "connector", i, "refresh_token")
        if not refresh:
            raise Ended("this connection has expired; connect it again")
        return await self._token(tx, install, {"grant_type": "refresh_token", "refresh_token": refresh})
