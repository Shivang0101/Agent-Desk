"""Secrets at rest: connector tokens, Slack tokens, payment keys.

Envelope encryption: each secret gets its own random key, and that key is itself encrypted by a master
key (AWS KMS in production, MASTER_KEY on a laptop). Which workspace and which record a secret belongs
to is part of the encryption, so a row copied onto another workspace's record cannot be opened.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException

from app.db import Tx
from app.settings import Settings


def _seal(key: bytes, data: bytes, context: bytes) -> bytes:
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, data, context)


def _open(key: bytes, sealed: bytes, context: bytes) -> bytes:
    return AESGCM(key).decrypt(sealed[:12], sealed[12:], context)


class MasterKey(Protocol):
    key_id: str

    def wrap(self, key: bytes, context: dict[str, str]) -> bytes: ...
    def unwrap(self, wrapped: bytes, context: dict[str, str]) -> bytes: ...


class LocalMasterKey:
    key_id = "local"

    def __init__(self, encoded: str) -> None:
        self._key = base64.urlsafe_b64decode(encoded)
        if len(self._key) != 32:
            raise RuntimeError("MASTER_KEY must be 32 bytes; `make setup` writes one to .env")

    def wrap(self, key: bytes, context: dict[str, str]) -> bytes:
        return _seal(self._key, key, json.dumps(context, sort_keys=True).encode())

    def unwrap(self, wrapped: bytes, context: dict[str, str]) -> bytes:
        return _open(self._key, wrapped, json.dumps(context, sort_keys=True).encode())


class KmsMasterKey:
    def __init__(self, key_id: str, region: str, client: Any = None) -> None:
        if client is None:
            import boto3

            client = boto3.client("kms", region_name=region)
        self._kms, self.key_id = client, key_id

    def wrap(self, key: bytes, context: dict[str, str]) -> bytes:
        return self._kms.encrypt(KeyId=self.key_id, Plaintext=key, EncryptionContext=context)["CiphertextBlob"]

    def unwrap(self, wrapped: bytes, context: dict[str, str]) -> bytes:
        return self._kms.decrypt(KeyId=self.key_id, CiphertextBlob=wrapped, EncryptionContext=context)["Plaintext"]


class Vault:
    def __init__(self, master: MasterKey) -> None:
        self.master = master

    @classmethod
    def from_settings(cls, st: Settings) -> Vault:
        if st.kms_key_id:
            return cls(KmsMasterKey(st.kms_key_id, st.aws_region))
        assert st.master_key
        return cls(LocalMasterKey(st.master_key.get_secret_value()))

    @staticmethod
    def _context(tenant_id: UUID, kind: str, owner: UUID, name: str) -> dict[str, str]:
        return {"tenant": str(tenant_id), "kind": kind, "owner": str(owner), "name": name}

    async def put(
        self,
        tx: Tx,
        tenant_id: UUID,
        kind: str,
        owner: UUID,
        name: str,
        value: str,
        expires_at: datetime | None = None,
    ) -> None:
        ctx, key = self._context(tenant_id, kind, owner, name), os.urandom(32)
        wrapped = await asyncio.to_thread(self.master.wrap, key, ctx)
        await tx.run(
            "INSERT INTO vault_secrets (tenant_id, owner_kind, owner_id, name, ciphertext, wrapped_key, key_id, expires_at) "
            "VALUES (:t, :k, :o, :n, :c, :w, :kid, :e) ON CONFLICT (tenant_id, owner_kind, owner_id, name) DO UPDATE SET "
            "ciphertext = EXCLUDED.ciphertext, wrapped_key = EXCLUDED.wrapped_key, key_id = EXCLUDED.key_id, "
            "expires_at = EXCLUDED.expires_at, updated_at = now()",
            t=tenant_id,
            k=kind,
            o=owner,
            n=name,
            c=_seal(key, value.encode(), json.dumps(ctx, sort_keys=True).encode()),
            w=wrapped,
            kid=self.master.key_id,
            e=expires_at,
        )

    async def get(self, tx: Tx, tenant_id: UUID, kind: str, owner: UUID, name: str) -> str | None:
        return (await self.get_with_expiry(tx, tenant_id, kind, owner, name))[0]

    async def get_with_expiry(
        self, tx: Tx, tenant_id: UUID, kind: str, owner: UUID, name: str
    ) -> tuple[str | None, datetime | None]:
        row = await tx.one(
            "SELECT ciphertext, wrapped_key, expires_at FROM vault_secrets WHERE tenant_id = :t AND owner_kind = :k "
            "AND owner_id = :o AND name = :n",
            t=tenant_id,
            k=kind,
            o=owner,
            n=name,
        )
        if not row:
            return None, None
        ctx = self._context(tenant_id, kind, owner, name)
        try:
            key = await asyncio.to_thread(self.master.unwrap, bytes(row["wrapped_key"]), ctx)
        except InvalidTag:
            raise HTTPException(
                503,
                "the saved keys were locked with another MASTER_KEY; put the earlier .env back, or enter the keys again",
            ) from None
        return _open(key, bytes(row["ciphertext"]), json.dumps(ctx, sort_keys=True).encode()).decode(), row[
            "expires_at"
        ]

    async def delete(self, tx: Tx, tenant_id: UUID, kind: str, owner: UUID) -> None:
        await tx.run(
            "DELETE FROM vault_secrets WHERE tenant_id = :t AND owner_kind = :k AND owner_id = :o",
            t=tenant_id,
            k=kind,
            o=owner,
        )
