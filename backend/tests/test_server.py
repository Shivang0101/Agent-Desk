"""The version for one small public server: its sign-in page and its settings."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import stat
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import settings
from pydantic import SecretStr

from app import signin
from app.settings import ConfigError
from app.web.auth import AuthError, TokenVerifier
from app.web.issuer import Signer

SITE = "https://desk.example"
VERIFIER = "v" * 50
Q = {
    "client_id": "approvals",
    "redirect_uri": f"{SITE}/signin",
    "state": "s1",
    "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode(),
}


class Site:
    def __init__(self, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        for name, value in {
            "OIDC_ISSUER": f"{SITE}/login",
            "CONSOLE_URL": SITE,
            "SIGN_IN_FOLDER": str(folder),
            "TRUSTED_PROXY_HOPS": "1",
        }.items():
            monkeypatch.setenv(name, value)
        monkeypatch.setattr(signin, "configure_logging", lambda *a: None)
        self.folder, self.people = folder, signin.People(folder)
        self.start()

    def start(self) -> None:
        """Caddy passes /login/... on without the /login, so the browser's cookie path and ours differ."""
        self.app, self.jar = signin.main(), ""

    async def ask(self, method: str, path: str, address: str = "203.0.113.1", **kw: Any) -> httpx.Response:
        headers = {"x-forwarded-for": f"198.51.100.9, {address}", "cookie": self.jar}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url=SITE) as c:
            r = await c.request(method, path, headers=headers, **kw)
        if cookie := r.headers.get("set-cookie"):
            self.cookie, self.jar = cookie, cookie.split(";")[0]
        return r

    async def enter(self, name: str, password: str, **kw: Any) -> httpx.Response:
        return await self.ask("POST", "/oauth2/authorize", data=Q | {"username": name, "password": password}, **kw)

    async def token(self, r: httpx.Response) -> str:
        code = httpx.URL(r.headers["location"]).params["code"]
        form = {"grant_type": "authorization_code", "code": code, "code_verifier": VERIFIER}
        r = await self.ask("POST", "/oauth2/token", data=form | {k: Q[k] for k in ("client_id", "redirect_uri")})
        assert r.status_code == 200, r.text
        return r.json()["access_token"]


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Site:
    return Site(tmp_path, monkeypatch)


def verifier(site: Site, client: str = "approvals") -> TokenVerifier:
    import jwt

    keys = jwt.PyJWKSet.from_dict(Signer(f"{SITE}/login", site.people.signing_key()).jwks).keys
    source = type("Keys", (), {"get_signing_key_from_jwt": lambda self, token: keys[0]})()
    return TokenVerifier(f"{SITE}/login", client, keys=source)


async def test_a_password_gives_a_token_that_the_guard_accepts(site: Site):
    password = site.people.add("Olive")
    login = verifier(site).verify(await site.token(await site.enter(" OLIVE ", f" {password} ")))
    assert login.subject == site.people.all()["olive"]["id"] and time.time() - login.auth_time < 5
    with pytest.raises(AuthError):  # and only the guard: this was the approvals sign-in
        verifier(site, "console").verify(await site.token(await site.enter("olive", password)))


async def test_wrong_names_and_passwords_look_the_same(site: Site):
    site.people.add("Olive")
    pages = [await site.enter(*who) for who in (("olive", "wrong"), ("nobody", "wrong"))]
    assert [r.status_code for r in pages] == [401, 401] and pages[0].text == pages[1].text
    assert signin.WRONG in pages[0].text and not site.jar


async def test_tries_are_limited_per_name_and_per_address_which_cannot_be_forged(site: Site):
    password = site.people.add("Olive")
    for _ in range(signin.Password.HERE.burst):
        await site.enter("olive", "wrong")
    r = await site.enter(" OLIVE ", password)  # even the right one has to wait now
    assert r.status_code == 401 and "Too many tries" in r.text
    assert (await site.enter("olive", password, address="203.0.113.2")).status_code == 303  # not for someone else


async def test_one_name_from_many_addresses_is_limited_too(site: Site):
    password = site.people.add("Olive")
    for n in range(signin.Password.NAME.burst):
        r = await site.enter("olive", "wrong", address=f"192.0.2.{n}")
        assert signin.WRONG in r.text
    assert "Too many tries" in (await site.enter("olive", password, address="192.0.2.250")).text


async def test_a_whole_office_can_come_in_at_nine(site: Site):
    people = {f"Person {n}": site.people.add(f"Person {n}") for n in range(50)}
    pages = [await site.enter(name, password) for name, password in people.items()]  # all from one address
    assert {r.status_code for r in pages} == {303}


@pytest.fixture
def door(site: Site, monkeypatch: pytest.MonkeyPatch) -> Site:
    """The same, next to a guard that knows one open invitation."""
    monkeypatch.setenv("GUARD_INTERNAL_URL", "http://guard:8000")
    site.open, site.seen = {"code-1": "Meera Nair", "code-2": "Meera Nair"}, []

    def guard(request: httpx.Request) -> httpx.Response:
        site.seen.append(request)
        name = site.open.get(json.loads(request.content)["code"])
        return (
            httpx.Response(200, json={"name": name, "workspace": "Banyan"})
            if name
            else httpx.Response(404, json={})
        )

    real = httpx.AsyncClient
    monkeypatch.setattr(
        signin.httpx, "AsyncClient", lambda **kw: real(**({"transport": httpx.MockTransport(guard)} | kw))
    )
    site.start()
    return site


GOOD_ONE = "copper lantern sings quietly"


async def choose(door: Site, code: str = "code-1", name: str = "Meera", password: str = GOOD_ONE, **kw: Any):
    form = Q | {
        "client_id": "console",
        "invitation": code,
        "username": name,
        "password": password,
        "again": password,
    }
    return await door.ask("POST", "/choose", data=form | kw)


async def test_an_invitation_lets_someone_choose_their_own_password(door: Site):
    first = await door.ask("POST", "/choose", data=Q | {"client_id": "console", "invitation": "code-1"})
    assert first.status_code == 200 and "Meera Nair" in first.text and "Banyan" in first.text
    assert door.people.all() == {}  # looking changes nothing
    assert door.seen[0].headers["x-forwarded-for"] == "203.0.113.1"  # so that the guard can slow a guesser down
    r = await choose(door)
    assert r.status_code == 303 and r.headers["location"].startswith(f"{SITE}/signin?")
    assert "code-1" not in r.headers["location"] and door.jar
    login = verifier(door, "console").verify(await _token(door, r, "console"))
    assert login.subject == door.people.all()["meera"]["id"]
    door.jar = ""
    assert (await door.enter("meera", GOOD_ONE)).status_code == 303
    assert GOOD_ONE not in (door.folder / "people.json").read_text()
    # the same invitation makes no second person, also when it is still open because they closed the page
    assert "already" in (await choose(door, name="Mallory")).text and len(door.people.all()) == 1


async def _token(site: Site, r: httpx.Response, client: str) -> str:
    form = {
        "grant_type": "authorization_code",
        "code": httpx.URL(r.headers["location"]).params["code"],
        "code_verifier": VERIFIER,
    }
    r = await site.ask(
        "POST", "/oauth2/token", data=form | {"client_id": client, "redirect_uri": Q["redirect_uri"]}
    )
    return r.json()["access_token"]


async def test_nobody_gets_in_without_an_open_invitation_or_takes_a_name(door: Site):
    door.people.add("Olive")
    kept = door.people.all()
    for r in (await choose(door, code="guess"), await choose(door, name="OLIVE"), await choose(door, name="<b>"),
              await choose(door, again="something else"), await choose(door, redirect_uri="https://evil.example/signin")):  # fmt: skip
        assert r.status_code == 400 and not door.jar
    assert door.people.all() == kept
    assert "<b>" not in (await choose(door, name="<b>x")).text.replace("<b>Banyan</b>", "")
    door.open.clear()
    assert "not valid any more" in (await choose(door)).text


@pytest.mark.parametrize("bad", ["short", "password1234", "Meera1234567", "aaaaaaaaaaaaaa", "123456789012", "Welcome12345!", "qwertyqwerty"])  # fmt: skip
async def test_easy_passwords_are_refused(door: Site, bad: str):
    r = await choose(door, password=bad)
    assert r.status_code == 400 and door.people.all() == {}


def test_what_counts_as_easy():
    for good in (GOOD_ONE, "Tr0ub4dor&3xyz", "नमस्ते दुनिया साथ", "meera likes green tea"):
        assert signin.weak(good, "Meera") is None, good


async def test_changing_a_password_ends_the_other_sign_ins(door: Site):
    await choose(door)
    other = door.jar
    assert "Change your password" in (await door.ask("GET", "/password")).text
    new = {"old": GOOD_ONE, "password": "another long sentence here", "again": "another long sentence here"}
    for bad in ({"old": "wrong"}, {"password": "short", "again": "short"}, {"again": "different one entirely"}):
        assert (await door.ask("POST", "/password", data=new | bad)).status_code == 400
    r = await door.ask("POST", "/password", data=new)
    assert r.status_code == 200 and "is changed" in r.text and door.jar != other
    assert (await door.ask("GET", "/oauth2/authorize", params=Q | {"client_id": "console"})).status_code == 303
    door.jar = other  # the other computer
    assert "<form" in (await door.ask("GET", "/oauth2/authorize", params=Q | {"client_id": "console"})).text
    assert (await door.ask("POST", "/password", data=new)).status_code == 401
    assert (await door.enter("meera", GOOD_ONE)).status_code == 401
    assert (await door.enter("meera", "another long sentence here")).status_code == 303


async def test_two_people_choosing_at_once_both_stay(door: Site):
    import asyncio

    got = await asyncio.gather(choose(door), choose(door, code="code-2", name="Meera N"))
    assert [r.status_code for r in got] == [303, 303] and len(door.people.all()) == 2


async def test_without_a_guard_there_is_no_such_page(site: Site):
    assert (await site.ask("POST", "/choose", data=Q)).status_code == 404


async def test_staying_signed_in_and_the_end_of_it(site: Site):
    password = site.people.add("Olive")
    first = await site.token(await site.enter("olive", password))
    for part in ("__Secure-signin", "HttpOnly", "Secure", "Path=/login", "SameSite=lax"):
        assert part in site.cookie
    site.app = signin.main()  # an update: a new process with the same folder
    r = await site.ask("GET", "/oauth2/authorize", params=Q)
    assert r.status_code == 303
    again = await site.token(r)
    when = [verifier(site).verify(t).auth_time for t in (first, again)]
    assert when[0] == when[1]  # passing through is not a fresh sign-in, so it cannot approve money later
    for asks_again in ({"prompt": "login"}, {"max_age": "0"}):
        time.sleep(1.1)
        assert "<form" in (await site.ask("GET", "/oauth2/authorize", params=Q | asks_again)).text
    with pytest.raises(AuthError):  # the cookie is signed with the same key, and is not a token
        verifier(site).verify(site.jar.partition("=")[2])

    kept = site.jar
    site.people.add("olive")  # a new password ends the sign-ins made with the old one
    assert "<form" in (await site.ask("GET", "/oauth2/authorize", params=Q)).text
    new = site.people.add("olive")
    await site.enter("olive", new, address="203.0.113.5")
    assert site.people.remove("Olive") and not site.people.remove("Olive")
    assert "<form" in (await site.ask("GET", "/oauth2/authorize", params=Q)).text
    site.jar = kept[:-4] + "AAAA"
    assert "<form" in (await site.ask("GET", "/oauth2/authorize", params=Q)).text


async def test_a_code_goes_only_to_our_own_page(site: Site):
    password = site.people.add("Olive")
    for bad in ({"redirect_uri": "https://evil.example/signin"}, {"redirect_uri": f"{SITE}.evil.example/signin"},
                {"redirect_uri": f"{SITE}/signin/../elsewhere"}, {"client_id": "other"}):  # fmt: skip
        r = await site.ask("POST", "/oauth2/authorize", data=Q | bad | {"username": "olive", "password": password})
        assert r.status_code == 400, bad
        assert (await site.ask("GET", "/oauth2/authorize", params=Q | bad)).status_code == 400, bad
    r = await site.ask("GET", "/logout", params={"logout_uri": "https://evil.example/"})
    assert r.headers["location"] == f"{SITE}/"
    r = await site.ask("GET", "/oauth2/authorize", params=Q | {"state": '"><script>alert(1)</script>'})
    assert "<script>" not in r.text and "script-src" not in r.headers["content-security-policy"]
    assert "default-src 'none'" in r.headers["content-security-policy"]


def test_the_folder_holds_no_password_and_is_private(site: Site, capsys: pytest.CaptureFixture[str]):
    assert signin.command(["add", "Olive  O'Neil"]) == 0
    out = capsys.readouterr().out
    password = re.search(r"Password:  (\S+)", out)[1]
    assert re.fullmatch(r"([a-z2-9]{4}-){4}[a-z2-9]{4}", password)
    saved = (site.folder / "people.json").read_text()
    assert password not in saved and json.loads(saved)["olive o'neil"]["name"] == "Olive O'Neil"
    before = site.people.all()["olive o'neil"]["id"]
    signin.command(["add", "olive o'neil"])
    assert site.people.all()["olive o'neil"]["id"] == before  # a new password, the same person in every workspace
    for file in ("people.json", "key.pem"):
        assert stat.S_IMODE((site.folder / file).stat().st_mode) == 0o600, file
    for bad in ("", "x", "<b>", "a\nb<", "y" * 101):
        assert signin.command(["add", bad]) == 1, bad
    assert (
        signin.command(["remove", "nobody"]) == 1 and signin.command([]) == 1 and signin.command(["people"]) == 0
    )


def test_passwords_travel_only_over_https(site: Site, monkeypatch: pytest.MonkeyPatch):
    for name in ("OIDC_ISSUER", "CONSOLE_URL"):
        with monkeypatch.context() as m:
            m.setenv(name, "http://desk.example")
            with pytest.raises(SystemExit, match="https"):
                signin.main()


def test_the_laptop_sign_in_refuses_a_server(monkeypatch: pytest.MonkeyPatch):
    from app import devissuer

    for env in ("server", "prod"):
        monkeypatch.setenv("APP_ENV", env)
        with pytest.raises(SystemExit):
            devissuer.main()


GOOD: dict[str, Any] = {
    "app_env": "server",
    "db_password": SecretStr("p" * 43),
    "console_url": SITE,
    "oidc_issuer": f"{SITE}/login",
    "trusted_proxy_hops": 1,
    "allow_private_destinations": False,
    "queue_url": "http://queue:9324/000000000000/jobs",
}


def test_a_public_server_refuses_unsafe_settings():
    for service in ("api", "guard", "worker"):
        settings(service, **GOOD).check(service)
    for service, bad, says in (
        ("api", {"db_password": SecretStr("local-api")}, "DB_PASSWORD"),
        ("guard", {"db_password": None}, "DB_PASSWORD"),
        ("api", {"oidc_issuer": "http://localhost:8080"}, "OIDC_ISSUER"),
        ("guard", {"oidc_issuer": "http://localhost:8080"}, "OIDC_ISSUER"),
        ("api", {"console_url": "http://desk.example"}, "CONSOLE_URL"),
        ("api", {"trusted_proxy_hops": 0}, "TRUSTED_PROXY_HOPS"),
        ("guard", {"allow_private_destinations": True}, "private destinations"),
        ("worker", {"queue_url": ""}, "QUEUE_URL"),
        ("api", {"crash_button": True}, "CRASH_BUTTON"),
        ("worker", {"crash_button": True}, "CRASH_BUTTON"),
        ("guard", {"master_key": None}, "MASTER_KEY"),
    ):
        with pytest.raises(ConfigError, match=says):
            settings(service, **(GOOD | bad)).check(service)


def test_the_server_files_agree_with_the_code():
    """compose, the setup script and the settings name the same variables, and only Caddy has a public port."""
    import yaml

    folder = Path(__file__).parents[2] / "server"
    text = (folder / "compose.yaml").read_text("utf-8")
    services = yaml.safe_load(text)["services"]
    assert [name for name, s in services.items() if "ports" in s] == ["caddy"]
    made = set(re.findall(r"^([A-Z_]+)=", (folder / "setup.sh").read_text("utf-8"), re.M))
    required = set(re.findall(r"\$\{([A-Z_]+):\?", text)) - {"VERSION"}
    assert required <= made, required - made
    assert "local-" not in re.sub(r"agent-desk-\S+", "", text)
    keys = {name: set(s.get("environment", {})) for name, s in services.items()}
    assert [n for n, k in keys.items() if "MASTER_KEY" in k] == ["guard"]
    assert [n for n, k in keys.items() if "INTERNAL_TOKEN" in k] == ["guard", "worker"]
    assert not [n for n in ("caddy", "console", "sign-in") if "back" in services[n]["networks"]]
