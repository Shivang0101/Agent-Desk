"""Two small repairs for text that comes from outside."""

from __future__ import annotations

from typing import Any
from zoneinfo import ZoneInfo, available_timezones

# Browsers still report the old names of some time zones, and Debian's images no longer include them.
RENAMED = {
    "Africa/Asmera": "Africa/Asmara",
    "America/Buenos_Aires": "America/Argentina/Buenos_Aires",
    "America/Coral_Harbour": "America/Atikokan",
    "America/Godthab": "America/Nuuk",
    "America/Indianapolis": "America/Indiana/Indianapolis",
    "America/Louisville": "America/Kentucky/Louisville",
    "Asia/Calcutta": "Asia/Kolkata",
    "Asia/Katmandu": "Asia/Kathmandu",
    "Asia/Rangoon": "Asia/Yangon",
    "Asia/Saigon": "Asia/Ho_Chi_Minh",
    "Atlantic/Faeroe": "Atlantic/Faroe",
    "Europe/Kiev": "Europe/Kyiv",
    "Pacific/Ponape": "Pacific/Pohnpei",
    "Pacific/Truk": "Pacific/Chuuk",
}


# Models write with look-alike characters: a narrow space in "page 1", another dash, other brackets. A program that looks for
# words has to read them as the usual ones.
_USUAL = str.maketrans(
    {c: " " for c in "\u00a0\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f\u3000"}
    | {c: "-" for c in "\u2010\u2011\u2012\u2013\u2212"}
    | {c: None for c in "\u200b\u2060\ufeff\u00ad"}
    | {"\u3010": "[", "\u3011": "]", "\uff3b": "[", "\uff3d": "]"}
)


def usual(text: str) -> str:
    return text.translate(_USUAL)


def timezone(name: str) -> str:
    """The current name of a time zone. Raises ValueError if there is no such zone."""
    name = RENAMED.get(name, name)
    if name not in available_timezones():
        raise ValueError("that is not a time zone; an example is Asia/Kolkata")
    ZoneInfo(name)
    return name


def clean(value: Any) -> Any:
    """Replace the two things Postgres cannot store in text: NUL, and halves of a character."""
    if isinstance(value, str):
        if "\x00" in value:
            value = value.replace("\x00", "\ufffd")
        return value if value.isascii() else value.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    if isinstance(value, dict):
        return {clean(k): clean(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [clean(v) for v in value]
    return value
