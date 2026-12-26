"""Remove secrets and card or government ID numbers from anything we store, show or log."""

from __future__ import annotations

import re
from typing import Any

REDACTED = "[REDACTED]"

_PATTERNS = [
    re.compile(p)
    for p in (
        r"sk-(?:ant-|proj-)?[A-Za-z0-9_\-]{20,}",
        r"xox[abprs]-[A-Za-z0-9\-]{10,}",
        r"gh[pousr]_[A-Za-z0-9]{30,}",
        r"github_pat_[A-Za-z0-9_]{40,}",
        r"(?:AKIA|ASIA)[0-9A-Z]{16}",
        r"AIza[0-9A-Za-z\-_]{30,}",
        r"\b(?:gsk_|nvapi-)[0-9A-Za-z\-_]{20,}",
        r"rzp_(?:live|test)_[A-Za-z0-9]{10,}",
        r"(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}",
        r"ak_[0-9a-f]{12}_[A-Za-z0-9_\-]{20,}",
        r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}",
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z ]*PRIVATE KEY-----",
        r"(?i)(bearer\s+)[A-Za-z0-9._\-]{16,}",
        r"(?i)((?:password|passwd|secret|api[_-]?key|token|otp)\s*[=:]\s*)[^\s'\",;]{4,}",
    )
]
_CARD = re.compile(r"\b(?:\d[ -]?){13,19}\b")
_AADHAAR = re.compile(r"\b[2-9]\d{3}[ -]\d{4}[ -]\d{4}\b")
_PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
_SECRET_KEY = re.compile(
    r"(?i)(password|secret|token|api[_-]?key|authorization|cvc|cvv|card_number|otp|signature|cookie)"
)


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch) * (2 if i % 2 else 1)
        total += d - 9 if d > 9 else d
    return total % 10 == 0


def redact_text(text: str) -> str:
    for pat in _PATTERNS:
        text = pat.sub(lambda m: (m.group(1) if m.groups() else "") + REDACTED, text)
    text = _CARD.sub(lambda m: REDACTED if _luhn_ok(re.sub(r"\D", "", m.group(0))) else m.group(0), text)
    return _PAN.sub(REDACTED, _AADHAAR.sub(REDACTED, text))


def redact(obj: Any) -> Any:
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, dict):
        return {k: REDACTED if isinstance(k, str) and _SECRET_KEY.search(k) else redact(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [redact(v) for v in obj]
    return obj
