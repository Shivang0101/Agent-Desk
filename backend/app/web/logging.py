"""One JSON object per log line, with secrets and email addresses masked."""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import sys
from typing import Any

from app.safety.redaction import redact, redact_text
from app.web import context

_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_STANDARD = set(vars(logging.LogRecord("", 0, "", 0, "", (), None))) | {"message", "asctime"}


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        return _EMAIL.sub("[EMAIL]", redact_text(value))
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in redact(value).items()}
    return value


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str) -> None:
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        line: dict[str, Any] = {
            "ts": dt.datetime.fromtimestamp(record.created, dt.UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": _clean(record.getMessage()),
            "service": self.service,
        }
        for key, var in (
            ("request_id", context.request_id),
            ("tenant_id", context.tenant_id),
            ("member_id", context.member_id),
        ):
            if value := var.get():
                line[key] = value
        line |= _clean({k: v for k, v in record.__dict__.items() if k not in _STANDARD})
        if record.exc_info:
            line["exc"] = _clean(self.formatException(record.exc_info))
        return json.dumps(line, default=str)


def configure_logging(service: str, level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter(service))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    logging.getLogger("uvicorn.access").disabled = True  # the middleware logs requests, with their ids
    for noisy in ("botocore", "urllib3", "asyncio", "httpx", "httpx2", "httpcore", "httpcore2"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
