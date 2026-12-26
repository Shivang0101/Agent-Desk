"""Idempotency keys: a retried POST must not do the work twice.

The browser sends `Idempotency-Key: <random id>` and reuses it if it retries. The key is saved in the
same transaction as the work, so either both exist or neither does. A second request with the same key
gets the first answer back; if the first is still running, the database makes the second wait for it.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from app.db import J, Tx
from app.domain import Person

_KEY = re.compile(r"^[A-Za-z0-9_.:-]{8,200}$")


async def once(
    tx: Tx, who: Person, request: Request, work: Callable[[], Awaitable[Any]], status: int = 201
) -> JSONResponse:
    key = request.headers.get("idempotency-key")
    if not key:
        return JSONResponse(jsonable_encoder(await work()), status)
    if not _KEY.match(key):
        raise HTTPException(400, "the Idempotency-Key is not valid")
    digest = hashlib.sha256(
        json.dumps([request.method, request.url.path, (await request.body()).decode()]).encode()
    ).hexdigest()
    new = await tx.run(
        "INSERT INTO idempotency_keys (tenant_id, member_id, key, request_hash) VALUES (:t, :m, :k, :h) "
        "ON CONFLICT DO NOTHING",
        t=who.tenant_id,
        m=who.member_id,
        k=key,
        h=digest,
    )
    if not new:
        row = await tx.one(
            "SELECT request_hash, status_code, response FROM idempotency_keys WHERE member_id = :m AND key = :k",
            m=who.member_id,
            k=key,
        )
        if not row or row["request_hash"] != digest:
            raise HTTPException(422, "this Idempotency-Key was already used for a different request")
        return JSONResponse(row["response"], row["status_code"], {"Idempotent-Replayed": "true"})
    body = jsonable_encoder(await work())
    await tx.run(
        "UPDATE idempotency_keys SET status_code = :s, response = :r WHERE member_id = :m AND key = :k",
        s=status,
        r=J(body),
        m=who.member_id,
        k=key,
    )
    return JSONResponse(body, status)
