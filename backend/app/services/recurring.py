"""Recurring (scheduled) reorders, and the reusable one-shot reorder they share.

`reorder_offer` re-opens a negotiation on a past order's product at its previous
terms (preferring the original listing, else the cheapest active listing of the
same commodity). Both the manual `POST /orders/{id}/reorder` endpoint and the
scheduler call it, so there is one code path. `run_due` fires every active
standing order whose schedule has come up and advances it.

A standing order automates the *ask*, not the purchase: each firing creates a
fresh negotiation offer the buyer still reviews and confirms.
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.money import D
from app.core.money import qty as _qty
from app.models.common import OfferStatus, ensure_aware, utcnow
from app.models.marketplace import Listing, Offer, OfferVersion
from app.models.order import Order, RecurringOrder
from app.services import notify

VALID_INTERVALS = (7, 14, 30)


def reorder_offer(db: Session, order: Order, buyer_id: int, quantity=None) -> dict:
    """Re-open a negotiation on `order`'s product at its previous terms, for
    `buyer_id`. Prefers the original listing; falls back to the cheapest active
    listing of the same commodity (original seller first). Does NOT commit.
    Returns {"reorderable": True, "offer_id", ...} or {"reorderable": False, ...}.
    """
    terms = order.accepted_terms or {}
    line = order.lines[0] if order.lines else None
    listing = db.get(Listing, line.listing_id) if line and line.listing_id else None
    commodity_id = terms.get("commodity_id") or (listing.commodity_id if listing else None)

    if not listing or listing.status != "open" or _qty(listing.available_qty) <= _qty(0):
        alts = [l for l in db.scalars(select(Listing).where(
            Listing.commodity_id == commodity_id, Listing.status == "open"))
            if l.seller_id != buyer_id and _qty(l.available_qty) > _qty(0)] if commodity_id else []
        if not alts:
            return {"reorderable": False, "commodity_id": commodity_id,
                    "reason": "No active listing for this product right now. Post a requirement (RFQ) to source it."}
        alts.sort(key=lambda l: (l.seller_id != order.seller_id, float(l.asking_price)))
        listing = alts[0]

    want = _qty(quantity if quantity is not None else (terms.get("quantity") or 0))
    avail = _qty(listing.available_qty)
    want = min(want, avail) if want > _qty(0) else avail  # clamp to what's left

    offer = Offer(listing_id=listing.id, buyer_id=buyer_id, seller_id=listing.seller_id,
                  status=OfferStatus.OPEN)
    db.add(offer)
    db.flush()
    now = utcnow()
    db.add(OfferVersion(
        offer_id=offer.id, version_no=1, proposer_role="buyer", proposer_id=buyer_id,
        price_per_unit=D(terms.get("price_per_unit") or listing.asking_price),
        quantity=want, unit=listing.unit,
        grade_spec_id=terms.get("grade_spec_id") or listing.grade_spec_id,
        expires_at=now + timedelta(hours=48), created_at=now,
    ))
    notify.send(db, user_id=listing.seller_id, title="Repeat offer received",
                body=f"A returning buyer re-ordered {want} {listing.unit}.",
                object_type="offer", object_id=offer.id)
    return {"reorderable": True, "offer_id": offer.id, "listing_id": listing.id,
            "commodity_id": listing.commodity_id, "quantity": str(want)}


def next_run(interval_days: int, now=None):
    return (now or utcnow()) + timedelta(days=interval_days)


def run_due(db: Session, now=None) -> int:
    """Fire every active standing order whose next_run_at has passed: create the
    reorder offer, notify the buyer, and advance the schedule by one interval.
    Commits per row (so one bad row can't lose the others). Returns the number
    fired. Never raises on a single bad row."""
    now = now or utcnow()
    due = [
        ro for ro in db.scalars(select(RecurringOrder).where(RecurringOrder.status == "active"))
        if ensure_aware(ro.next_run_at) is not None and ensure_aware(ro.next_run_at) <= now
    ]
    fired = 0
    for ro in due:
        try:
            order = db.get(Order, ro.source_order_id)
            if order is None:
                ro.status, ro.last_result, ro.last_run_at = "cancelled", "source order gone", now
                db.commit()
                continue
            res = reorder_offer(db, order, ro.buyer_id, quantity=ro.quantity)
            if res.get("reorderable"):
                ro.last_result = f"offer {res['offer_id']} created"
                notify.send(db, user_id=ro.buyer_id, title="Repeat order placed",
                            body=f"Your standing order re-opened a negotiation ({res.get('quantity')} units). Review and confirm it.",
                            object_type="offer", object_id=res["offer_id"])
            else:
                ro.last_result = res.get("reason", "no active listing")
                notify.send(db, user_id=ro.buyer_id, title="Repeat order couldn't be placed",
                            body=ro.last_result, object_type="recurring_order", object_id=ro.id)
            ro.last_run_at = now
            ro.next_run_at = now + timedelta(days=ro.interval_days)
            db.commit()
            fired += 1
        except Exception:
            db.rollback()
            continue
    return fired


def to_json(db: Session, ro: RecurringOrder) -> dict:
    from app.models.catalog import Commodity
    from app.models.order import Order as _Order

    commodity = db.get(Commodity, ro.commodity_id) if ro.commodity_id else None
    src = db.get(_Order, ro.source_order_id)
    return {
        "id": ro.id,
        "source_order_id": ro.source_order_id,
        "source_order_public_id": src.public_id if src else None,
        "commodity": commodity.name if commodity else None,
        "quantity": None if ro.quantity is None else str(_qty(ro.quantity)),
        "interval_days": ro.interval_days,
        "status": ro.status,
        "next_run_at": ensure_aware(ro.next_run_at).isoformat() if ro.next_run_at else None,
        "last_run_at": ensure_aware(ro.last_run_at).isoformat() if ro.last_run_at else None,
        "last_result": ro.last_result,
    }
