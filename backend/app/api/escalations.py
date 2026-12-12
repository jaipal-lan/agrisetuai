"""Escalation matrix API (KissanSetu v2).

Open an escalation for any object, see your queue (staff) or the ones you raised
(everyone else), push one up the ladder, or resolve it. Routing, SLA and
notifications live in ``services/escalation``.
"""
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import get_current_user
from app.core.rbac import Role
from app.models.common import ensure_aware, utcnow
from app.models.escalation import Escalation
from app.models.user import User
from app.services import escalation as esc_svc

router = APIRouter(prefix="/escalations", tags=["escalations"])

# Reverse of the ladder: a staff role's rank. A user may act on an escalation at
# or below their rank (superadmin acts on anything).
_RANK = {role: lvl for lvl, role in esc_svc.LADDER.items()}


def _can_act(user: User, esc: Escalation) -> bool:
    if user.role == Role.SUPERADMIN:
        return True
    rank = _RANK.get(user.role)
    return rank is not None and rank >= esc.level


def _json(esc: Escalation) -> dict:
    due = ensure_aware(esc.sla_due_at)
    overdue = bool(due and esc.status in ("open", "escalated") and due < utcnow())
    return {
        "id": esc.id,
        "public_id": esc.public_id,
        "object_type": esc.object_type,
        "object_id": esc.object_id,
        "category": esc.category,
        "subject": esc.subject,
        "opened_by": esc.opened_by,
        "level": esc.level,
        "assignee_role": esc.assignee_role,
        "priority": esc.priority,
        "status": esc.status,
        "sla_due_at": due.isoformat() if due else None,
        "overdue": overdue,
        "resolution": esc.resolution,
        "resolved_at": esc.resolved_at.isoformat() if esc.resolved_at else None,
        "created_at": esc.created_at.isoformat() if esc.created_at else None,
    }


class OpenBody(BaseModel):
    object_type: str = Field(min_length=1, max_length=32)
    object_id: str = Field(min_length=1, max_length=40)
    category: str = "other"
    subject: str | None = None
    priority: str = "normal"
    start_level: int = 2


@router.post("", status_code=status.HTTP_201_CREATED)
def open_escalation(body: OpenBody, user: User = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    """Raise an escalation for an object (idempotent per active object)."""
    esc = esc_svc.open_escalation(
        db, object_type=body.object_type, object_id=body.object_id, category=body.category,
        subject=body.subject, opened_by=user.id, priority=body.priority, start_level=body.start_level,
    )
    db.commit()
    db.refresh(esc)
    return _json(esc)


_STAFF = {str(Role.FIELD_AGENT), str(Role.FIELD_LEADER), str(Role.FIELD_MANAGER), str(Role.SUPERADMIN)}


@router.get("")
def list_escalations(status_filter: str | None = None, scope: str = "auto",
                     user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Escalations the caller should see.

    scope=queue (staff): items at/below their rank still active (their work
    queue). scope=opened: items they raised. scope=auto: queue for staff, opened
    for everyone else. Superadmin's queue is everything.
    """
    is_staff = user.role in _STAFF
    if scope == "auto":
        scope = "queue" if is_staff else "opened"
    stmt = select(Escalation).order_by(Escalation.id.desc())
    if scope == "queue":
        if not is_staff:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Not a staff queue")
        if user.role != Role.SUPERADMIN:
            rank = _RANK.get(user.role, 0)
            # Their own rung's items, plus anything they opened.
            stmt = stmt.where(or_(Escalation.level == rank, Escalation.opened_by == user.id))
    else:  # opened
        stmt = stmt.where(Escalation.opened_by == user.id)
    if status_filter:
        stmt = stmt.where(Escalation.status == status_filter)
    return [_json(e) for e in db.scalars(stmt)]


def _get(db: Session, esc_id: int) -> Escalation:
    esc = db.get(Escalation, esc_id)
    if esc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Escalation not found")
    return esc


@router.get("/{esc_id}")
def get_escalation(esc_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    esc = _get(db, esc_id)
    if user.role not in _STAFF and esc.opened_by != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not permitted")
    return _json(esc)


class NoteBody(BaseModel):
    note: str | None = None


@router.post("/{esc_id}/escalate")
def escalate(esc_id: int, body: NoteBody | None = None, user: User = Depends(get_current_user),
             db: Session = Depends(get_db)):
    """Push an escalation up one rung (the responsible staff, or higher)."""
    esc = _get(db, esc_id)
    if not _can_act(user, esc):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not responsible for this escalation")
    if esc.status not in ("open", "escalated"):
        raise HTTPException(status.HTTP_409_CONFLICT, "Escalation is already closed")
    if esc.level >= esc_svc.TOP_LEVEL:
        raise HTTPException(status.HTTP_409_CONFLICT, "Already at the top of the ladder")
    esc_svc.escalate(db, esc, actor_id=user.id, note=(body.note if body else None))
    db.commit()
    db.refresh(esc)
    return _json(esc)


class ResolveBody(BaseModel):
    resolution: str | None = None


@router.post("/{esc_id}/resolve")
def resolve(esc_id: int, body: ResolveBody | None = None, user: User = Depends(get_current_user),
            db: Session = Depends(get_db)):
    """Resolve and close an escalation (the responsible staff, or higher)."""
    esc = _get(db, esc_id)
    if not _can_act(user, esc):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not responsible for this escalation")
    if esc.status in ("resolved", "cancelled"):
        raise HTTPException(status.HTTP_409_CONFLICT, "Escalation is already closed")
    esc_svc.resolve(db, esc, actor_id=user.id, resolution=(body.resolution if body else None))
    db.commit()
    db.refresh(esc)
    return _json(esc)
