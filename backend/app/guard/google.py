"""Gmail, Google Drive and Google Calendar, through Google's own MCP servers, to read and to draft.

The servers can do far more than that: send mail, share and delete files, change events. None of it is offered to an agent,
whatever the server lists: only the tools named here. Google's permissions (`scopes`) are asked as narrowly as they go.
One of them, gmail.compose, would also allow sending, because Google has none for drafts alone. No tool here sends.

Google does not let a program register itself, so the site needs an app of its own in the Google Cloud console
(GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET, for the guard only). docs/google.md has the steps.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
EXCHANGE = "https://oauth2.googleapis.com/token"  # where a code is exchanged for access
_SCOPE = "https://www.googleapis.com/auth/"


@dataclass(frozen=True)
class App:
    key: str
    name: str
    mcp_url: str
    reads: frozenset[str]
    drafts: frozenset[str]  # what it may write: something new that nobody else sees
    scopes: tuple[str, ...]
    note: str


APPS = (
    App(
        "gmail",
        "Gmail",
        "https://gmailmcp.googleapis.com/mcp/v1",
        frozenset(("search_threads", "get_thread", "get_message", "list_drafts", "get_draft", "list_labels")),
        frozenset(("create_draft", "update_draft")),
        (_SCOPE + "gmail.readonly", _SCOPE + "gmail.compose"),
        "Reads mail and writes drafts. Nothing is sent: you send a draft yourself.",
    ),
    App(
        "gdrive",
        "Google Drive",
        "https://drivemcp.googleapis.com/mcp/v1",
        frozenset(
            (
                "search_files",
                "list_recent_files",
                "get_file_metadata",
                "read_file_content",
                "download_file_content",
            )
        ),
        frozenset(("create_file",)),
        (_SCOPE + "drive.readonly", _SCOPE + "drive.file"),
        "Reads your files and makes new ones. It changes, shares and deletes nothing of yours.",
    ),
    App(
        "gcalendar",
        "Google Calendar",
        "https://calendarmcp.googleapis.com/mcp/v1",
        frozenset(("list_calendars", "list_events", "search_events", "get_event", "suggest_time")),
        frozenset(),
        (
            _SCOPE + "calendar.calendarlist.readonly",
            _SCOPE + "calendar.events.freebusy",
            _SCOPE + "calendar.events.readonly",
        ),
        "Reads your events and finds free time. It changes nothing.",
    ),
)
_BY_HOST = {urlsplit(a.mcp_url).hostname: a for a in APPS}


def of(mcp_url: str) -> App | None:
    """By the host, so that another path on the same server is limited in the same way."""
    return _BY_HOST.get((urlsplit(mcp_url).hostname or "").rstrip("."))
