"""Who belongs to a workspace, and who may approve payments.

These live in the guard because they decide whose approval counts. If the api could add a member or
link a login to one, taking over the api would be enough to approve a payment.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID

from app.db import Row, Tx, audit
from app.domain import ROLE_RANK, Person
from app.guard.service import Refused
from app.schedules import next_run
from app.text import timezone


def code_hash(code: str) -> str:
    return hashlib.sha256(code.strip().encode()).hexdigest()


async def invite(tx: Tx, tenant_id: UUID, member_id: UUID, makes_approver: bool, by: UUID | None) -> str:
    """A one-time code, valid for a week. Whoever signs in with it becomes this member."""
    code = secrets.token_urlsafe(24)
    await tx.run("UPDATE invites SET used_at = now() WHERE member_id = :m AND used_at IS NULL", m=member_id)
    await tx.run(
        "INSERT INTO invites (tenant_id, member_id, code_hash, makes_approver, created_by, expires_at) VALUES (:t, :m, :h, :a, :b, :e)",
        t=tenant_id,
        m=member_id,
        h=code_hash(code),
        a=makes_approver,
        b=by,
        e=datetime.now(UTC) + timedelta(days=7),
    )
    return code


async def is_approver(tx: Tx, member_id: UUID) -> bool:
    return bool(await tx.value("SELECT 1 FROM approvers WHERE member_id = :m", m=member_id))


def _may_give(who: Person, role: str) -> None:
    if not who.at_least("admin") or (ROLE_RANK[role] >= ROLE_RANK["admin"] and not who.at_least("owner")):
        raise Refused("only an owner can choose admins and owners; admins can add members and viewers", 403)


async def add_member(
    tx: Tx, who: Person, name: str, email: str | None, role: str, approver: bool
) -> tuple[Row, str]:
    _may_give(who, role)
    if approver and not await is_approver(tx, who.member_id):
        raise Refused("only someone who can approve payments can let another person do it", 403)
    m = await tx.one(
        "INSERT INTO members (tenant_id, display_name, email, role) VALUES (:t, :n, :e, :r) RETURNING *",
        t=who.tenant_id,
        n=name,
        e=email,
        r=role,
    )
    assert m
    code = await invite(tx, who.tenant_id, m["id"], approver, who.member_id)
    await audit(tx, who.tenant_id, who.member_id, "member.invited", m["id"], role=role, approver=approver)
    return m, code


async def join(tx: Tx, code: str, subject: str, zone: str = "UTC") -> Row:
    """Tie a verified login to the invited member. The code works once. The first person also brings the
    workspace's time zone, which decides when a day starts for the daily limits."""
    try:
        zone = timezone(zone)
    except ValueError:
        zone = "UTC"  # nothing worth stopping someone at the door for; they can set it later
    if not await tx.value("SELECT 1 FROM pg_timezone_names WHERE name = :z", z=zone):
        zone = "UTC"
    inv = await tx.one(
        "UPDATE invites SET used_at = now() WHERE code_hash = :h AND used_at IS NULL AND expires_at > now() RETURNING *",
        h=code_hash(code),
    )
    if not inv:
        raise Refused("this invitation is not valid any more; ask for a new one", 404)
    if await tx.value(
        "SELECT 1 FROM members WHERE tenant_id = :t AND subject = :s AND id <> :m",
        t=inv["tenant_id"],
        s=subject,
        m=inv["member_id"],
    ):
        raise Refused("this login already belongs to someone in the workspace")
    m = await tx.one(
        "UPDATE members SET subject = :s, timezone = :z WHERE id = :m AND status = 'active' AND subject IS NULL RETURNING *",
        s=subject,
        z=zone,
        m=inv["member_id"],
    )
    if not m:
        raise Refused("this invitation was already used")
    if inv["created_by"] is None:  # made by the setup command, not by a member
        await tx.run("UPDATE tenants SET timezone = :z WHERE id = :t", z=zone, t=m["tenant_id"])
    for s in await tx.all(  # the example that setup made for them, before anyone knew where they are
        "SELECT id, cron FROM schedules WHERE member_id = :m AND timezone = 'UTC'", m=m["id"]
    ):
        await tx.run(
            "UPDATE schedules SET timezone = :z, next_run_at = :n WHERE id = :s",
            z=zone,
            n=next_run(s["cron"], zone),
            s=s["id"],
        )
    if inv["makes_approver"]:
        await tx.run(
            "INSERT INTO approvers (tenant_id, member_id, added_by) VALUES (:t, :m, :b) ON CONFLICT DO NOTHING",
            t=m["tenant_id"],
            m=m["id"],
            b=inv["created_by"],
        )
    await audit(tx, m["tenant_id"], m["id"], "member.joined", m["id"], approver=inv["makes_approver"])
    return m


async def change_member(tx: Tx, who: Person, member_id: UUID, role: str | None, remove: bool) -> None:
    m = await tx.one("SELECT * FROM members WHERE id = :m AND status = 'active' FOR UPDATE", m=member_id)
    if not m:
        raise Refused("there is no such member", 404)
    _may_give(who, m["role"])
    if role:
        _may_give(who, role)
    if m["role"] == "owner" and (remove or (role and role != "owner")):
        owners = await tx.all("SELECT id FROM members WHERE role = 'owner' AND status = 'active' FOR UPDATE")
        if len(owners) == 1:
            raise Refused("a workspace needs at least one owner")
    if remove:
        await set_approver(tx, who, member_id, False, removing=True)
        await tx.run("UPDATE members SET status = 'removed', subject = NULL WHERE id = :m", m=member_id)
        # Their own accounts at other apps are theirs: the keys go too.
        await tx.run(
            "WITH gone AS (DELETE FROM connector_installs WHERE owner_member_id = :m RETURNING id) "
            "DELETE FROM vault_secrets WHERE owner_kind = 'connector' AND owner_id IN (SELECT id FROM gone)",
            m=member_id,
        )
    elif role:
        await tx.run("UPDATE members SET role = :r WHERE id = :m", r=role, m=member_id)
    await audit(
        tx, who.tenant_id, who.member_id, "member.removed" if remove else "member.role", member_id, role=role
    )


async def set_approver(tx: Tx, who: Person, member_id: UUID, on: bool, removing: bool = False) -> None:
    if on:
        if not await is_approver(tx, who.member_id):
            raise Refused("only someone who can approve payments can let another person do it", 403)
        if not await tx.value(
            "SELECT 1 FROM members WHERE id = :m AND status = 'active' AND subject IS NOT NULL", m=member_id
        ):
            raise Refused("that person has not joined yet")
        await tx.run(
            "INSERT INTO approvers (tenant_id, member_id, added_by) VALUES (:t, :m, :b) ON CONFLICT DO NOTHING",
            t=who.tenant_id,
            m=member_id,
            b=who.member_id,
        )
    else:
        rows = await tx.all("SELECT member_id FROM approvers FOR UPDATE")
        if member_id not in [r["member_id"] for r in rows]:
            return
        if len(rows) == 1:
            raise Refused("this is the last person who can approve payments; add another one first")
        if not removing and not (await is_approver(tx, who.member_id) or who.at_least("owner")):
            raise Refused("only an approver or an owner can do this", 403)
        await tx.run("DELETE FROM approvers WHERE member_id = :m", m=member_id)
    await audit(tx, who.tenant_id, who.member_id, "approver.added" if on else "approver.removed", member_id)
