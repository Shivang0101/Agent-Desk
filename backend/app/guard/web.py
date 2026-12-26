"""Fetch a public web page for an agent. Every hop goes through the guarded client (safety/netguard.py)."""

from __future__ import annotations

import html
import re

import httpx

from app.safety.injection import wrap_untrusted
from app.safety.netguard import BlockedDestination, check_url, host_of

MAX_BYTES = 2_000_000


_TAG = re.compile(r"</?([a-zA-Z][a-zA-Z0-9]*)")
_HIDDEN = {t: re.compile(f"</{t}", re.IGNORECASE) for t in ("script", "style", "noscript", "svg", "template")}
_BREAKS = {"br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}


def html_to_text(raw: str) -> str:
    """The readable text of a page. Goes through it once from start to end: patterns that look ahead for
    a closing tag can be made to take hours by a page that never closes any."""
    out: list[str] = []
    at = 0
    while (tag := raw.find("<", at)) >= 0:
        out.append(raw[at:tag])
        if raw.startswith("<!--", tag):
            end = raw.find("-->", tag + 4)
            at = end + 3 if end >= 0 else len(raw)
            continue
        if not (m := _TAG.match(raw, tag)):
            out.append("<")
            at = tag + 1
            continue
        name, end = m[1].lower(), raw.find(">", m.end())
        if end >= 0 and name in _HIDDEN and raw[tag + 1] != "/":
            closing = _HIDDEN[name].search(raw, end)
            end = raw.find(">", closing.end()) if closing else -1
        if end < 0:  # it never ends, so the rest is not text
            at = len(raw)
            break
        out.append("\n" if name in _BREAKS else " ")
        at = end + 1
    out.append(raw[at:])
    text = html.unescape("".join(out))
    return re.sub(r"\n\s*\n+", "\n\n", re.sub(r"[ \t\u00a0]+", " ", text)).strip()


async def fetch(
    http: httpx.AsyncClient, url: str, *, allow_private: bool = False, stay: bool = False
) -> tuple[str, bool]:
    """(text, whether it is an error). With `stay`, a redirect to another host is not followed: the
    agent has read private data, and permission was given for this host only."""
    start = host_of(url)
    try:
        for _ in range(5):
            check_url(url, allow_http=True, allow_private=allow_private)
            async with http.stream(
                "GET", url, headers={"User-Agent": "Mozilla/5.0 (compatible; agent-fetch/1.0)"}
            ) as r:
                if r.is_redirect and r.headers.get("location"):
                    url = str(r.url.join(r.headers["location"]))
                    if stay and host_of(url) != start:
                        return (
                            f"The page redirects to {host_of(url)}. Fetch that address instead if you need it.",
                            True,
                        )
                    continue
                body = b""
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        break
                if r.status_code >= 400:
                    return f"The page answered with an error ({r.status_code}).", True
                kind = r.headers.get("content-type", "")
                if not any(k in kind for k in ("text", "json", "xml", "html")) and kind:
                    return f"That address is not a page I can read ({kind.split(';')[0]}).", True
                text = body[:MAX_BYTES].decode(r.encoding or "utf-8", "replace")
                return wrap_untrusted(url, (html_to_text(text) if "html" in kind else text)[:60_000]), False
        return "The page kept redirecting.", True
    except BlockedDestination as e:
        return f"Not fetched: {e}.", True
    except httpx.HTTPError as e:
        return f"The page could not be fetched ({type(e).__name__}).", True
