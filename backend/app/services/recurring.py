"""Recurring (scheduled) reorders, and the reusable one-shot reorder they share.

`reorder_shelf` re-buys a past order's product from godown shelf stock: it picks
the cheapest active `StockItem` of the same commodity and opens a fresh CONFIRMED
shelf order at the previous quantity. Both the manual `POST /orders/{id}/reorder`
endpoint and the scheduler call it, so there is one code path. `run_due` fires
every active standing order whose schedule has come up and advances it.

A standing order automates the purchase itself: each firing places a shelf order
(subject to stock being available), which the buyer then pays for as usual.
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.money import qty as _qty
from app.models.common import ensure_aware, utcnow
from app.models.hub import StockItem
from app.models.order import Order, RecurringOrder
from app.models.user import User
from app.services import notify, shelf_orders

VALID_INTERVALS = (7, 14, 30)


def reorder_shelf(db: Session, order: Order, buyer_id: int, quantity=None) -> dict:
    """Re-buy `order`'s product from godown shelf stock for `buyer_id`: pick the
    cheapest active shelf item of the same commodity with enough stock and open a
    CONFIRMED order at the previous (or given) quantity. Does NOT commit. Returns
    {"reorderable": True, "order_id", ...} or {"reorderable": False, ...}.
    """
    terms = order.accepted_terms or {}
    line = order.lines[0] if order.lines else None
    commodity_id = terms.get("commodity_id") or (
        None if line is None else getattr(line, "commodity_id_snapshot", None))

    want = _qty(quantity if quantity is not None else (terms.get("quantity") or 0))
    if not commodity_id:
        return {"reorderable": False, "commodity_id": None,
                "reason": "We can no longer identify this product to reorder."}

    candidates = [
        si for si in db.scalars(select(StockItem).where(
            StockItem.commodity_id == commodity_id, StockItem.status == "active"))
        if _qty(si.available_qty) > _qty(0)
    ]
    if want > _qty(0):
        candidates = [si for si in candidates if _qty(si.available_qty) >= want]
    if not candidates:
        return {"reorderable": False, "commodity_id": commodity_id,
                "reason": "This product isn't in stock at any godown right now. Please try again later."}
    candidates.sort(key=lambda si: float(si.shelf_price))
    stock = candidates[0]

    if want <= _qty(0):
        want = min(_qty(stock.available_qty), _qty(stock.min_order_qty or 0) or _qty(stock.available_qty))

    buyer = db.get(User, buyer_id)
    new_order = shelf_orders.create_shelf_order(
        db, stock_item=stock, buyer=buyer, quantity=float(want), actor_id=buyer_id)
    return {"reorderable": True, "order_id": new_order.id,
            "order_public_id": new_order.public_id, "stock_item_id": stock.id,
            "commodity_id": commodity_id, "quantity": str(want)}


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
            res = reorder_shelf(db, order, ro.buyer_id, quantity=ro.quantity)
            if res.get("reorderable"):
                ro.last_result = f"order {res['order_public_id']} placed"
                notify.send(db, user_id=ro.buyer_id, title="Repeat order placed",
                            body=f"Your standing order placed a new order ({res.get('quantity')} units) from godown stock. Pay to confirm it.",
                            object_type="order", object_id=res["order_id"])
            else:
                ro.last_result = res.get("reason", "not in stock")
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
