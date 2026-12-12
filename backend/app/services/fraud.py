"""Rule-based fraud / risk signals for staff review.

Deterministic checks over data the platform already holds — no external service,
no ML. Each rule returns flags with the concrete reasons behind them, so an
operator can judge, not a black box. Tuned to be low-false-positive: a flag means
"worth a look", never an automated block.
"""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.common import OrderStatus as S
from app.models.order import Order
from app.models.support import Dispute
from app.models.user import User

_SEV_RANK = {"high": 0, "medium": 1, "low": 2}

# Order states that represent a real, committed transaction (for self-dealing).
_REAL_ORDER = (S.PAID, S.PACKING, S.READY_FOR_PICKUP, S.PICKED_UP, S.IN_TRANSIT,
               S.OUT_FOR_DELIVERY, S.DELIVERED_PENDING_ACCEPTANCE, S.COMPLETED, S.SETTLED)


def _name(db: Session, user_id: int) -> str | None:
    u = db.get(User, user_id) if user_id else None
    return (u.name if u else None) or (f"user#{user_id}" if user_id else None)


def _self_dealing(db: Session) -> list[dict]:
    """A buyer buying from themselves — wash trades to inflate reputation/volume."""
    flags = []
    for o in db.scalars(select(Order).where(Order.buyer_id == Order.seller_id,
                                            Order.status.in_(_REAL_ORDER))):
        flags.append({
            "type": "self_dealing", "severity": "high",
            "entity_type": "order", "entity_id": o.id, "public_id": o.public_id,
            "label": _name(db, o.buyer_id),
            "reasons": ["Buyer and seller are the same account (possible wash trade)"],
        })
    return flags


def _dispute_abuse(db: Session) -> list[dict]:
    """Accounts that open disputes at an unusual rate (possible refund abuse)."""
    threshold = settings.fraud_dispute_count
    counts = db.execute(
        select(Dispute.opener_id, func.count(Dispute.id)).group_by(Dispute.opener_id)
    ).all()
    flags = []
    for opener_id, n in counts:
        if opener_id and n >= threshold:
            flags.append({
                "type": "dispute_abuse", "severity": "medium",
                "entity_type": "user", "entity_id": opener_id, "public_id": None,
                "label": _name(db, opener_id),
                "reasons": [f"Opened {n} disputes (threshold {threshold})"],
            })
    return flags


def scan(db: Session) -> dict:
    """Run all rules and return flags (most severe first) plus a summary."""
    flags = _self_dealing(db) + _dispute_abuse(db)
    flags.sort(key=lambda f: _SEV_RANK.get(f["severity"], 9))
    by_severity = {"high": 0, "medium": 0, "low": 0}
    by_type: dict[str, int] = {}
    for f in flags:
        by_severity[f["severity"]] = by_severity.get(f["severity"], 0) + 1
        by_type[f["type"]] = by_type.get(f["type"], 0) + 1
    return {"count": len(flags), "by_severity": by_severity, "by_type": by_type, "flags": flags}
