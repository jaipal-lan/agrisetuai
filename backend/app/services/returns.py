"""Reverse-logistics (returns) helpers.

When a buyer reports a defect at unboxing, perishable produce is refunded without
asking for the goods back (refund-only), but a dry staple must be collected before
the refund releases (return-required) — the Amazon/Flipkart pattern. This module
decides which policy applies to an order and opens the pickup task when needed, and
the refund path consults `refund_blocked_by_return` so money never leaves before
return-required goods are back (or the return is explicitly waived by ops).
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.catalog import Commodity
from app.models.marketplace import Listing
from app.models.order import Lot, Order, ReturnRequest
from app.services.order_acceptance import _is_perishable

# A return is settled (no longer blocks a refund) once the goods are back or ops
# decide they needn't come back.
SETTLED_RETURN_STATES = {"received", "closed", "waived"}


def _commodity_for_line(db: Session, line) -> Commodity | None:
    cid = None
    if line.listing_id:
        lst = db.get(Listing, line.listing_id)
        cid = lst.commodity_id if lst else None
    if cid is None and line.lot_id:
        lot = db.get(Lot, line.lot_id)
        cid = lot.commodity_id if lot else None
    return db.get(Commodity, cid) if cid else None


def _line_requires_return(db: Session, line) -> bool:
    """A single line's return policy: explicit commodity override wins, else auto
    (perishable -> refund-only, staple -> return-required). An unresolved commodity
    is treated as a staple (safer to ask for it back)."""
    commodity = _commodity_for_line(db, line)
    policy = (getattr(commodity, "return_policy", None) or "").strip().lower() if commodity else ""
    if policy == "return_required":
        return True
    if policy == "refund_only":
        return False
    # auto
    return not _is_perishable(commodity)


def order_requires_return(db: Session, order: Order) -> bool:
    """True if ANY line of the order needs the goods back before a refund (a mixed
    box is return-required if even one item is a staple), False for a pure
    refund-only (perishable) order with no lines resolving to return-required."""
    lines = list(order.lines)
    if not lines:
        return False
    return any(_line_requires_return(db, line) for line in lines)


def open_return_for_dispute(db: Session, order: Order, dispute, *,
                            reason_code: str | None = None) -> ReturnRequest | None:
    """Open a reverse pickup for a defect dispute when the order needs the goods back.
    No-op (returns None) for refund-only orders or if a return is already open for
    this order. Caller commits."""
    if not order_requires_return(db, order):
        return None
    existing = db.scalar(select(ReturnRequest).where(
        ReturnRequest.order_id == order.id,
        ReturnRequest.status.notin_(list(SETTLED_RETURN_STATES)),
    ))
    if existing:
        return existing
    rr = ReturnRequest(
        order_id=order.id,
        dispute_id=getattr(dispute, "id", None),
        buyer_id=order.buyer_id,
        reason_code=reason_code or "defect_on_delivery",
        status="requested",
        evidence=(getattr(dispute, "evidence", None) or None),
    )
    db.add(rr)
    return rr


def active_return_for_order(db: Session, order: Order) -> ReturnRequest | None:
    """The open (not-yet-settled) return pickup for an order, if any."""
    return db.scalar(select(ReturnRequest).where(
        ReturnRequest.order_id == order.id,
        ReturnRequest.status.notin_(list(SETTLED_RETURN_STATES)),
    ))


def refund_blocked_by_return(db: Session, order: Order) -> ReturnRequest | None:
    """Return the open return that must be received/waived before a refund may
    release for this order, or None if nothing blocks the refund."""
    return active_return_for_order(db, order)
