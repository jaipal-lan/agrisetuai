"""Business trade-credit (net-7/15/30) facility.

A superadmin grants a business buyer a credit line (a limit + a net term). At
checkout the buyer may pay "on credit": the order books a `credit_receivable`
(reusing the proven COD receivable path — the buyer owes us an asset amount) and
proceeds to PAID so fulfilment runs. The receivable is cleared to cash when the
buyer settles within the net window; `reconcile.py` flags overdue and over-limit.

Outstanding balance is **computed from unsettled credit payments**, never stored
(a stored balance would drift from the ledger, which is the source of truth):
  outstanding = Σ amount of credit payments still `pending_collection`
  available   = limit − outstanding

This module is the single authority on "can this buyer charge to credit?"; the
API and the overdue scan both call through it.
"""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.money import money
from app.models.common import ensure_aware, utcnow
from app.models.finance import CreditLine, Payment
from app.models.order import Order

# A credit capture that is still owed. Mirrors COD's "pending_collection"; a
# settled credit payment flips to "paid" (the receivable cleared to cash).
_OWED = "pending_collection"
_PROVIDER = "credit"

VALID_NET_DAYS = (7, 15, 30)


def get_line(db: Session, buyer_id: int) -> CreditLine | None:
    return db.scalar(select(CreditLine).where(CreditLine.buyer_id == buyer_id))


def _owed_payments(db: Session, buyer_id: int) -> list[Payment]:
    """Every credit capture for this buyer that has not yet been settled."""
    return list(db.scalars(
        select(Payment).join(Order, Payment.order_id == Order.id).where(
            Order.buyer_id == buyer_id,
            Payment.provider == _PROVIDER,
            Payment.status == _OWED,
        )
    ))


def outstanding(db: Session, buyer_id: int) -> Decimal:
    return sum((money(p.amount) for p in _owed_payments(db, buyer_id)), money(0))


def available(db: Session, line: CreditLine) -> Decimal:
    return money(line.limit_amount) - outstanding(db, line.buyer_id)


def due_date(line: CreditLine, now=None):
    return (now or utcnow()) + timedelta(days=line.net_days)


def can_charge(db: Session, buyer_id: int, amount) -> tuple[bool, str | None]:
    """Whether `buyer_id` may put an order of `amount` on credit, and why not.

    Blocks when there is no active line, when anything is overdue (settle first),
    or when the order would exceed the remaining limit.
    """
    line = get_line(db, buyer_id)
    if line is None:
        return False, "no_credit_line"
    if line.status != "active":
        return False, "credit_suspended"
    now = utcnow()
    owed = _owed_payments(db, buyer_id)
    if any(p.due_at is not None and ensure_aware(p.due_at) < now for p in owed):
        return False, "credit_overdue"
    used = sum((money(p.amount) for p in owed), money(0))
    if used + money(amount) > money(line.limit_amount):
        return False, "credit_limit_exceeded"
    return True, None


def summary(db: Session, buyer_id: int) -> dict:
    """Buyer-facing (and admin) view of a credit facility and what's outstanding."""
    line = get_line(db, buyer_id)
    if line is None:
        return {"has_line": False}
    now = utcnow()
    owed = _owed_payments(db, buyer_id)
    used = sum((money(p.amount) for p in owed), money(0))
    overdue = [p for p in owed if p.due_at is not None and ensure_aware(p.due_at) < now]
    overdue_amt = sum((money(p.amount) for p in overdue), money(0))
    orders = {o.id: o.public_id for o in db.scalars(
        select(Order).where(Order.id.in_([p.order_id for p in owed])))} if owed else {}
    return {
        "has_line": True,
        "status": line.status,
        "limit": str(money(line.limit_amount)),
        "net_days": line.net_days,
        "outstanding": str(used),
        "available": str(money(line.limit_amount) - used),
        "overdue_amount": str(overdue_amt),
        "overdue_count": len(overdue),
        "note": line.note,
        "invoices": [
            {
                "order_public_id": orders.get(p.order_id),
                "order_id": p.order_id,
                "amount": str(money(p.amount)),
                "due_at": ensure_aware(p.due_at).isoformat() if p.due_at else None,
                "overdue": bool(p.due_at is not None and ensure_aware(p.due_at) < now),
            }
            # Sort by due date (soonest first); payments without one go last.
            # ensure_aware keeps naive (SQLite) and aware (Postgres) comparable.
            for p in sorted(owed, key=lambda p: (p.due_at is None, ensure_aware(p.due_at) if p.due_at else now))
        ],
    }


def settle_order(db: Session, order: Order, *, actor_id: int | None = None) -> bool:
    """Clear an order's outstanding credit receivable to cash (buyer has paid us).

    Idempotent: only an unsettled credit payment is affected. Posts a balanced
    ledger move (cash in, receivable down) and flips the payment to `paid`. Does
    NOT commit — the caller commits. Returns True if a settlement was posted.
    """
    from app.models.common import LedgerDirection
    from app.services import ledger
    from app.services.ledger import Leg

    pay = db.scalar(select(Payment).where(
        Payment.order_id == order.id,
        Payment.provider == _PROVIDER,
        Payment.status == _OWED,
    ))
    if not pay:
        return False
    amt = money(pay.amount)
    ledger.post(
        db, txn_group=f"credit-settle:{order.public_id}",
        legs=[
            Leg("cash_clearing", LedgerDirection.DEBIT, amt, "credit settled by buyer"),
            Leg("credit_receivable", LedgerDirection.CREDIT, amt, "clear credit receivable"),
        ],
        order_id=order.id, currency=(order.quote or {}).get("currency", "INR"),
    )
    pay.status = "paid"
    return True
