"""Users, their API tokens, and who may do what with a radar (plan task 38).

**Single-user** (no token was ever issued): as before. Everyone who reaches the API is the ``local`` user and owns every
radar; ``CAROUSEL_API_TOKEN``, if set, protects writes.

**Multi-user** (from the first ``carousel users add``, and for good: revoked tokens keep it on): every request needs a
user's token, and a radar is visible only to its members. ``CAROUSEL_API_TOKEN`` no longer opens anything.

========  ======================================================================
viewer    read the radar, its runs, library, and events; judge method transfers
editor    also scan, schedule, change the radar, and give feedback
owner     also share it, change roles, and export everyone's transfer judgments
========  ======================================================================

To someone who isn't a member, a radar does not exist (404, the same answer as for a wrong ID). Papers are public
bibliographic records shared by every radar: any signed-in user can look them up, but never why a radar chose them.

Tokens are 256-bit random values shown once; only their SHA-256 is stored.
"""

from __future__ import annotations

import base64
import binascii
import dataclasses
import datetime as dt
import hashlib
import re
import secrets
from typing import Any, Dict, Iterable, List, Optional, Set

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from carousel.database import models as m

ROLES = ("viewer", "editor", "owner")
LOCAL_USER = "local"
USER_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,62}")


class Forbidden(PermissionError):
    """The caller can see the radar but may not do this."""


class Conflict(ValueError):
    pass


class NotFound(LookupError):
    pass


@dataclasses.dataclass(frozen=True)
class Caller:
    user_id: str
    name: str
    multi_user: bool


# -------------------------
# Users and tokens
# -------------------------

def ensure_user(s: Session, user_id: str) -> None:
    if s.get(m.User, user_id) is None:
        s.add(m.User(id=user_id))
        s.flush()


def multi_user(s: Session) -> bool:
    return s.scalar(select(m.UserToken.id).limit(1)) is not None


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def add_user(s: Session, user_id: str, name: Optional[str] = None) -> str:
    """Create the user (or rename an existing one) and issue a token, returned once."""
    if not USER_ID.fullmatch(user_id):
        raise ValueError("a user ID is 1-63 lower-case letters, digits, '.', '_' or '-', starting with a letter or digit")
    ensure_user(s, user_id)
    if name:
        s.get(m.User, user_id).display_name = name.strip()  # type: ignore[union-attr]
    return issue_token(s, user_id)


def issue_token(s: Session, user_id: str) -> str:
    _user(s, user_id)
    token = "carousel_" + secrets.token_urlsafe(32)
    s.add(m.UserToken(user_id=user_id, token_hash=_digest(token)))
    s.flush()
    return token


def revoke_tokens(s: Session, user_id: str) -> int:
    """Revoke all the user's tokens; returns how many. Their memberships and feedback stay."""
    _user(s, user_id)
    rows = s.scalars(select(m.UserToken).where(m.UserToken.user_id == user_id, m.UserToken.revoked_at.is_(None))).all()
    for r in rows:
        r.revoked_at = dt.datetime.now(dt.timezone.utc)
    s.flush()
    return len(rows)


def bearer(authorization: Optional[str]) -> str:
    """The token in a Bearer header, or the password of a Basic one (feed readers can send only that); "" if none."""
    scheme, _, value = (authorization or "").partition(" ")
    if scheme.lower() == "bearer":
        return value.strip()
    if scheme.lower() == "basic":
        try:
            return base64.b64decode(value, validate=True).decode().partition(":")[2]
        except (binascii.Error, UnicodeDecodeError):
            return ""
    return ""


def authenticate(s: Session, token: str) -> Optional[Caller]:
    row = s.execute(select(m.User).join(m.UserToken, m.UserToken.user_id == m.User.id).where(
        m.UserToken.token_hash == _digest(token), m.UserToken.revoked_at.is_(None))).scalar_one_or_none() if token else None
    return Caller(row.id, row.display_name or row.id, True) if row else None


def _user(s: Session, user_id: str) -> m.User:
    u = s.get(m.User, user_id)
    if u is None:
        raise NotFound(f"user {user_id!r}")
    return u


def labels(s: Session, user_ids: Iterable[str]) -> Dict[str, str]:
    """{user_id: name to show}; two users with one name are told apart by ID."""
    names = {u.id: u.display_name or u.id for u in s.scalars(select(m.User).where(m.User.id.in_(set(user_ids))))}
    values = list(names.values())
    return {k: v if values.count(v) == 1 else f"{v} ({k})" for k, v in names.items()}


def list_users(s: Session) -> List[Dict[str, Any]]:
    active = dict(s.execute(select(m.UserToken.user_id, func.count()).where(m.UserToken.revoked_at.is_(None))
                            .group_by(m.UserToken.user_id)).all())
    radars: Dict[str, List[str]] = {}
    for r in s.scalars(select(m.RadarMember).order_by(m.RadarMember.radar_id)):
        radars.setdefault(r.user_id, []).append(f"{r.radar_id} ({r.role})")
    return [{"user_id": u.id, "name": u.display_name, "tokens": active.get(u.id, 0), "radars": radars.get(u.id, [])}
            for u in s.scalars(select(m.User).order_by(m.User.id))]


# -------------------------
# Membership
# -------------------------

def role_of(s: Session, who: Caller, radar_id: str) -> Optional[str]:
    if not who.multi_user:
        return "owner"
    row = s.get(m.RadarMember, (radar_id, who.user_id))
    return row.role if row else None


def require(s: Session, who: Caller, radar_id: str, role: str = "viewer") -> None:
    """NotFound for a radar the caller isn't a member of (or that doesn't exist); Forbidden when the role is too low."""
    if s.get(m.Radar, radar_id) is None:
        raise NotFound(f"radar {radar_id!r}")
    have = role_of(s, who, radar_id)
    if have is None:
        raise NotFound(f"radar {radar_id!r}")
    if ROLES.index(have) < ROLES.index(role):
        raise Forbidden(f"this needs the {role} role on the radar; yours is {have}")


def visible(s: Session, who: Caller, role: str = "viewer") -> Optional[Set[str]]:
    """The radars on which the caller has at least ``role``; None means all of them (single-user)."""
    if not who.multi_user:
        return None
    return set(s.scalars(select(m.RadarMember.radar_id).where(m.RadarMember.user_id == who.user_id,
                                                             m.RadarMember.role.in_(ROLES[ROLES.index(role):]))))


def memberless(s: Session) -> List[str]:
    """Radars nobody is a member of (imported ones): invisible to every user until the admin grants one."""
    return list(s.scalars(select(m.Radar.id).where(m.Radar.id.notin_(select(m.RadarMember.radar_id))).order_by(m.Radar.id)))


def members(s: Session, radar_id: str) -> List[Dict[str, Any]]:
    rows = s.execute(select(m.RadarMember, m.User).join(m.User, m.User.id == m.RadarMember.user_id)
                     .where(m.RadarMember.radar_id == radar_id)).all()
    return [{"user_id": u.id, "name": u.display_name or u.id, "role": r.role, "added_at": r.added_at}
            for r, u in sorted(rows, key=lambda x: (-ROLES.index(x[0].role), x[1].id))]


def _lock(s: Session, radar_id: str) -> m.Radar:
    """Serialize membership changes of one radar, so two owners can't both leave at once."""
    radar = s.execute(select(m.Radar).where(m.Radar.id == radar_id).with_for_update()).scalar_one_or_none()
    if radar is None:
        raise NotFound(f"radar {radar_id!r}")
    return radar


def _keep_an_owner(s: Session, radar_id: str, except_user: str) -> None:
    if s.scalar(select(m.RadarMember.user_id).where(m.RadarMember.radar_id == radar_id, m.RadarMember.role == "owner",
                                                    m.RadarMember.user_id != except_user).limit(1)) is None:
        raise Conflict("a radar needs an owner: make someone else an owner first")


def set_member(s: Session, radar_id: str, user_id: str, role: str) -> None:
    if role not in ROLES:
        raise ValueError(f"role must be one of {', '.join(ROLES)}")
    _lock(s, radar_id)
    _user(s, user_id)
    row = s.get(m.RadarMember, (radar_id, user_id), populate_existing=True)
    if row is None:
        s.add(m.RadarMember(radar_id=radar_id, user_id=user_id, role=role))
    else:
        if row.role == "owner" and role != "owner":
            _keep_an_owner(s, radar_id, user_id)
        row.role = role
    s.flush()


def remove_member(s: Session, radar_id: str, user_id: str) -> None:
    """End a membership. The member's feedback is kept in the history but stops counting for the radar."""
    _lock(s, radar_id)
    row = s.get(m.RadarMember, (radar_id, user_id), populate_existing=True)
    if row is None:
        raise NotFound(f"member {user_id!r}")
    if row.role == "owner":
        _keep_an_owner(s, radar_id, user_id)
    s.delete(row)
    s.flush()


__all__ = ["Caller", "Conflict", "Forbidden", "LOCAL_USER", "NotFound", "ROLES", "add_user", "authenticate", "bearer",
           "ensure_user", "issue_token", "labels", "list_users", "memberless", "members", "multi_user", "remove_member",
           "require", "revoke_tokens", "role_of", "set_member", "visible"]
