"""Escalation routing + SLA (KissanSetu v2).

A fixed role ladder and per-priority SLA clock behind the ``Escalation`` model.
Opening an issue places it at a starting level with the matching role on the
hook; escalating bumps it up the ladder and resets the clock; overdue items can
be auto-escalated by the scheduler. Every transition notifies the responsible
role and is audited.
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.rbac import Role
from app.models.common import utcnow
from app.models.escalation import Escalation
from app.models.user import User
from app.services import audit, notify

# The ladder: level -> responsible role. Escalating moves up; the top is terminal.
LADDER: dict[int, str] = {
    1: str(Role.FIELD_AGENT),
    2: str(Role.FIELD_LEADER),
    3: str(Role.FIELD_MANAGER),
    4: str(Role.SUPERADMIN),
}
TOP_LEVEL = max(LADDER)

# SLA budget (hours) by priority — how long the current level has before it is
# considered overdue (and eligible for auto-escalation).
SLA_HOURS: dict[str, int] = {"urgent": 4, "high": 24, "normal": 72, "low": 168}

_ACTIVE = ("open", "escalated")


def _role_for(level: int) -> str:
    return LADDER.get(max(1, min(TOP_LEVEL, level)), LADDER[TOP_LEVEL])


def _sla_due(priority: str):
    return utcnow() + timedelta(hours=SLA_HOURS.get(priority, SLA_HOURS["normal"]))


def _notify_assignees(db: Session, esc: Escalation, title: str, body: str) -> None:
    """Alert everyone in the currently-responsible role (best-effort)."""
    try:
        users = db.scalars(select(User).where(User.role == esc.assignee_role, User.status == "active"))
        for u in users:
            notify.send(db, user_id=u.id, title=f"{title} · {esc.public_id}", body=body,
                        object_type="escalation", object_id=esc.public_id)
    except Exception:
        pass  # a notification must never break an escalation transition


def open_escalation(db: Session, *, object_type: str, object_id: str, category: str = "other",
                    subject: str | None = None, opened_by: int | None = None,
                    priority: str = "normal", start_level: int = 2) -> Escalation:
    """Open an escalation for an object. Defaults to starting at the field-leader
    level (issues usually skip the agent who may be the subject). Idempotent per
    active (object_type, object_id): returns the existing open one if present.
    The caller commits."""
    if priority not in SLA_HOURS:
        priority = "normal"
    existing = db.scalar(select(Escalation).where(
        Escalation.object_type == object_type, Escalation.object_id == str(object_id),
        Escalation.status.in_(_ACTIVE)))
    if existing:
        return existing
    level = max(1, min(TOP_LEVEL, start_level))
    esc = Escalation(
        object_type=object_type, object_id=str(object_id), category=category,
        subject=subject, opened_by=opened_by, level=level, assignee_role=_role_for(level),
        priority=priority, status="open", sla_due_at=_sla_due(priority),
    )
    db.add(esc)
    db.flush()
    _notify_assignees(db, esc, "New escalation", subject or f"{object_type} {object_id} needs attention")
    audit.record(db, actor_id=opened_by, action="escalation.open", object_type="escalation",
                 object_id=esc.public_id,
                 new_values={"object": f"{object_type}:{object_id}", "level": level, "priority": priority})
    return esc


def escalate(db: Session, esc: Escalation, *, actor_id: int | None = None, note: str | None = None) -> Escalation:
    """Bump an escalation up one rung and reset its SLA clock. A no-op at the top
    (already with the superadmin). The caller commits."""
    if esc.status not in _ACTIVE:
        return esc
    if esc.level >= TOP_LEVEL:
        esc.sla_due_at = _sla_due(esc.priority)  # still reset the clock at the top
        return esc
    esc.level += 1
    esc.assignee_role = _role_for(esc.level)
    esc.assignee_id = None
    esc.status = "escalated"
    esc.sla_due_at = _sla_due(esc.priority)
    _notify_assignees(db, esc, "Escalation raised to you",
                      note or (esc.subject or f"{esc.object_type} {esc.object_id}"))
    audit.record(db, actor_id=actor_id, action="escalation.escalate", object_type="escalation",
                 object_id=esc.public_id, new_values={"level": esc.level, "note": note})
    return esc


def resolve(db: Session, esc: Escalation, *, actor_id: int | None = None, resolution: str | None = None) -> Escalation:
    """Close an escalation as resolved. The caller commits."""
    if esc.status in ("resolved", "cancelled"):
        return esc
    esc.status = "resolved"
    esc.resolved_at = utcnow()
    esc.resolution = resolution
    if esc.opened_by:
        try:
            notify.send(db, user_id=esc.opened_by, title=f"Escalation resolved · {esc.public_id}",
                        body=resolution or "Your escalation has been resolved.",
                        object_type="escalation", object_id=esc.public_id)
        except Exception:
            pass
    audit.record(db, actor_id=actor_id, action="escalation.resolve", object_type="escalation",
                 object_id=esc.public_id, new_values={"resolution": resolution})
    return esc


def auto_escalate_overdue(db: Session, *, limit: int = 200) -> int:
    """Escalate every active escalation whose SLA has lapsed (one rung each).
    Returns how many were bumped. Safe to call repeatedly (a scheduler hook)."""
    now = utcnow()
    rows = db.scalars(select(Escalation).where(
        Escalation.status.in_(_ACTIVE), Escalation.sla_due_at.is_not(None),
        Escalation.sla_due_at < now).limit(limit))
    bumped = 0
    for esc in rows:
        before = esc.level
        escalate(db, esc, actor_id=None, note="Auto-escalated: SLA breached")
        if esc.level != before:
            bumped += 1
    if bumped:
        db.commit()
    return bumped
