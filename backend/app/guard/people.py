"""Who belongs to a workspace, and who may approve payments.

These live in the guard because they decide whose approval counts. If the api could add a member or
link a login to one, taking over the api would be enough to approve a payment.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from app import jobs, rooms
from app.db import Row, Tx, audit, notify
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
        "UPDATE invites SET used_at = now() WHERE code_hash = :h AND used_at IS NULL AND expires_at > now() AND resets IS NULL RETURNING *",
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
        await jobs.leaves(tx, member_id)  # while it is still known who decides for them
        await rooms.leaves(tx, member_id)
        await tx.run(
            "UPDATE members SET status = 'removed', subject = NULL, team_id = NULL, away_until = NULL WHERE id = :m",
            m=member_id,
        )
        await tx.run(
            "UPDATE teams SET manager_id = nullif(manager_id, CAST(:m AS uuid)), stand_in_id = nullif(stand_in_id, CAST(:m AS uuid)) "
            "WHERE manager_id = :m OR stand_in_id = :m",
            m=member_id,
        )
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


async def password_link(tx: Tx, who: Person, member_id: UUID) -> str:
    """A link for somebody who lost their password. Whoever has it can choose that password, and so sign in as them and read
    what is theirs. So: only for people below whoever asks, the person is told, the history keeps it, and a second step of
    theirs is asked for all the same."""
    m = await tx.one("SELECT * FROM members WHERE id = :m AND status = 'active'", m=member_id)
    if not m:
        raise Refused("there is no such member", 404)
    if member_id == who.member_id:
        raise Refused("change your own password on the page You")
    _may_give(who, m["role"])
    if not m["subject"]:
        raise Refused("they have not joined yet; make them a new invitation instead")
    if await is_approver(tx, member_id) and not (who.at_least("owner") and await is_approver(tx, who.member_id)):
        raise Refused("this person approves payments: only an owner who approves payments too can do this", 403)
    code = await invite(tx, who.tenant_id, member_id, False, who.member_id)
    await tx.run("UPDATE invites SET resets = :s WHERE code_hash = :h", s=m["subject"], h=code_hash(code))
    asker = await tx.value("SELECT display_name FROM members WHERE id = :m", m=who.member_id)
    await notify(
        tx,
        who.tenant_id,
        member_id,
        "alert",
        f"{asker} made a link to set a new password for you. If you did not ask for it, tell an owner.",
    )
    await audit(tx, who.tenant_id, who.member_id, "member.password_link", member_id)
    return code


async def password_chosen(tx: Tx, code: str) -> None:
    """Uses up a password link, once. The sign-in page asks before it saves the new password."""
    inv = await tx.one(
        "UPDATE invites i SET used_at = now() FROM members m WHERE i.code_hash = :h AND i.used_at IS NULL AND i.expires_at > now() "
        "AND i.resets IS NOT NULL AND m.id = i.member_id AND m.status = 'active' AND m.subject = i.resets "
        "RETURNING i.tenant_id, i.member_id",
        h=code_hash(code),
    )
    if not inv:
        raise Refused("this link is not valid any more; ask for a new one", 404)
    await audit(tx, inv["tenant_id"], inv["member_id"], "member.password_chosen", inv["member_id"])


async def look(tx: Tx, code: str) -> dict[str, str]:
    """The name in an open invitation, for the page where someone chooses a password. It does not use the invitation up."""
    row = await tx.one(
        "SELECT m.display_name, t.name, i.resets FROM invites i JOIN members m ON m.id = i.member_id JOIN tenants t ON t.id = i.tenant_id "
        "WHERE i.code_hash = :h AND i.used_at IS NULL AND i.expires_at > now() AND m.status = 'active' "
        "AND m.subject IS NOT DISTINCT FROM i.resets",  # an invitation: nobody yet. A password link: still the same sign-in
        h=code_hash(code),
    )
    if not row:
        raise Refused("this invitation is not valid any more; ask for a new one", 404)
    said = {"name": row["display_name"], "workspace": row["name"]}
    return said | ({"resets": row["resets"]} if row["resets"] else {})


# ------------------------------------------------------------------ teams


async def save_team(
    tx: Tx, who: Person, team_id: UUID | None, name: str, manager: UUID | None, stand_in: UUID | None
) -> UUID:
    name = " ".join(name.split())
    if not name:
        raise Refused("a team needs a name", 422)
    if manager and manager == stand_in:
        raise Refused("the stand-in has to be someone else than the manager", 422)
    for m in filter(None, (manager, stand_in)):
        if not await tx.value("SELECT 1 FROM members WHERE id = :m AND status = 'active'", m=m):
            raise Refused("there is no such member", 404)
    if await tx.value(
        "SELECT 1 FROM teams WHERE lower(name) = lower(:n) AND id IS DISTINCT FROM CAST(:i AS uuid)",
        n=name,
        i=team_id,
    ):
        raise Refused("there is a team with that name already")
    values: dict[str, Any] = {"n": name, "m": manager, "s": stand_in}
    if team_id:
        row = await tx.value(
            "UPDATE teams SET name = :n, manager_id = :m, stand_in_id = :s WHERE id = :i RETURNING id",
            i=team_id,
            **values,
        )
        if not row:
            raise Refused("there is no such team", 404)
    else:
        row = await tx.value(
            "INSERT INTO teams (tenant_id, name, manager_id, stand_in_id) VALUES (:t, :n, :m, :s) RETURNING id",
            t=who.tenant_id,
            **values,
        )
    await audit(
        tx,
        who.tenant_id,
        who.member_id,
        "team.saved",
        row,
        name=name,
        manager=str(manager or ""),
        stand_in=str(stand_in or ""),
    )
    return row


async def place(tx: Tx, who: Person, member_id: UUID, change: dict[str, Any]) -> None:
    """Put someone in a team, or give them an amount of AI money of their own."""
    if not who.at_least("admin"):
        raise Refused("only an admin can do this", 403)
    if not await tx.value("SELECT 1 FROM members WHERE id = :m AND status = 'active'", m=member_id):
        raise Refused("there is no such member", 404)
    if "team_id" in change:
        team = change["team_id"]
        if team and not await tx.value("SELECT 1 FROM teams WHERE id = :i", i=team):
            raise Refused("there is no such team", 404)
        await tx.run("UPDATE members SET team_id = :i WHERE id = :m", i=team, m=member_id)
    if "ai_usd_a_day" in change:
        await tx.run(
            "UPDATE members SET ai_usd_a_day = CAST(:u AS numeric) WHERE id = :m",
            u=change["ai_usd_a_day"],
            m=member_id,
        )
    await audit(
        tx,
        who.tenant_id,
        who.member_id,
        "member.placed",
        member_id,
        **{k: v if isinstance(v, float) else str(v or "") for k, v in change.items()},
    )


# ------------------------------------------------------------------ a list of people

MOST_AT_ONCE = 200
_MAIL = re.compile(r"[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+")


async def read_list(tx: Tx, who: Person, text: str) -> list[dict[str, Any]]:
    """Lines such as `Meera Nair, meera@example.com, Sales, member`, or the same columns copied from a spreadsheet. Only the
    name is needed. `problem` says what is wrong with a line, `here` that this person is a member already."""
    first = next((x for x in text.splitlines() if x.strip()), "")
    sep = "\t" if "\t" in first else ";" if first.count(";") > first.count(",") else ","
    lines = [
        [c.strip() for c in r] for r in csv.reader(io.StringIO(text.strip()), delimiter=sep, skipinitialspace=True)
    ]
    lines = [r for r in lines if any(r)]
    if lines and lines[0][0].lower() in ("name", "full name", "display name"):
        lines = lines[1:]
    if not lines:
        raise Refused("there is no name in this list", 422)
    if len(lines) > MOST_AT_ONCE:
        raise Refused(f"{MOST_AT_ONCE} people at once, please; this list has {len(lines)}", 422)
    now = await tx.all(
        "SELECT lower(display_name) AS name, lower(email) AS email FROM members WHERE status = 'active'"
    )
    names, mails = {r["name"] for r in now}, {r["email"] for r in now if r["email"]}
    seen: set[str] = set()
    out = []
    for r in lines:
        name, rest = " ".join(r[0].split()), r[1:]
        mail = next((c for c in rest if "@" in c), "")
        role = next((c.lower() for c in rest if c.lower() in ROLE_RANK), "member")
        team = next((c for c in rest if c and "@" not in c and c.lower() not in ROLE_RANK), "")
        key = mail.lower() or name.lower()
        problem = ""
        if not name or "@" in name or len(name) > 100:
            problem = "the first column has to be a name"
        elif mail and not _MAIL.fullmatch(mail):
            problem = f"{mail[:60]} is not a mail address"
        elif len(team) > 60:
            problem = "the name of the team is too long"
        elif key in seen:
            problem = "is on the list twice"
        else:
            try:
                _may_give(who, role)
            except Refused as e:
                problem = str(e)
        seen.add(key)
        here = mail.lower() in mails if mail else name.lower() in names
        out.append({"name": name, "email": mail, "team": team, "role": role, "problem": problem, "here": here})
    return out


async def add_from_list(tx: Tx, who: Person, r: dict[str, Any]) -> str:
    m, code = await add_member(tx, who, r["name"], r["email"] or None, r["role"], False)
    if r["team"]:
        team = await tx.value("SELECT id FROM teams WHERE lower(name) = lower(:n)", n=r["team"])
        team = team or await save_team(tx, who, None, r["team"], None, None)
        await tx.run("UPDATE members SET team_id = :i WHERE id = :m", i=team, m=m["id"])
    return code
