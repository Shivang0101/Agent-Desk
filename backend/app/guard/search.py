"""Search the web through Tavily (https://docs.tavily.com). Only with TAVILY_API_KEY, which nobody but the guard has."""

from __future__ import annotations

import httpx

from app.safety.injection import wrap_untrusted

URL = "https://api.tavily.com/search"
WRONG = {
    401: "the search key is not accepted",
    429: "too many searches at once; wait a little",
    432: "this month's searches are used up",
    433: "this month's searches are used up",
}


async def search(http: httpx.AsyncClient, key: str, query: str, sites: list[str] | None) -> tuple[str, bool]:
    """(results as text, whether it is an error). An agent that may open only some sites finds only pages on those."""
    body = {
        "query": query,
        "max_results": 6,
        "search_depth": "basic",
        **({"include_domains": sites} if sites else {}),
    }
    try:
        r = await http.post(URL, json=body, headers={"authorization": f"Bearer {key}"}, timeout=20)
        found = r.json()["results"] if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError, KeyError):
        return "The search did not answer. Try again later, or open a page you know.", True
    if found is None:
        return f"The search did not work: {WRONG.get(r.status_code, f'error {r.status_code}')}.", True
    if not found:
        return "Nothing was found. Try other words.", False
    rows = [f"{x.get('title') or 'No title'}\n{x.get('url')}\n{str(x.get('content') or '')[:600]}" for x in found]
    return wrap_untrusted("web search", "\n\n".join(rows)), False
