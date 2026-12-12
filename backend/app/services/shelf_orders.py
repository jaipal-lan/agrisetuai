"""Shelf-order creation + settlement (KissanSetu v2, agent-hub model).

In the v2 model produce is bought from farmers into a godown and held as shelf
``StockItem`` (already weighed, graded and verified at intake). A buyer purchases
from shelf stock, so there is **no per-order field inspection and no farmer
payout on the sale** — the farmer was already paid a procurement payable at
intake (see ``services/procurement.py``). The platform owns the goods, so a sale
recognises platform revenue and relieves the godown inventory at cost (COGS).

This module is the shelf-model counterpart to ``offers._materialise_order`` (the
legacy farmer-direct order factory). A shelf order is born **CONFIRMED** — it
skips PROVISIONAL_AGREEMENT and the five inspection states — and then flows
forward through the existing quote -> pay -> pack -> deliver -> settle machinery
unchanged.
"""
from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.ids import order_id as gen_order_id
from app.core.money import D, money, qty
from app.models.common import LedgerDirection
from app.models.common import OrderStatus as S
from app.models.hub import Hub, StockItem
from app.models.order import Order, OrderLine
from app.models.user import User
from app.services import audit, ledger, notify
from app.services.ledger import Leg


def is_shelf_order(order: Order) -> bool:
    """True when an order draws from godown shelf stock (v2) rather than a legacy
    farmer listing/RFQ. Detected from the order line or the accepted-terms source
    marker, so it holds even before the lines are loaded from a fresh fetch."""
    if (order.accepted_terms or {}).get("source") == "hub":
        return True
    return any(getattr(line, "stock_item_id", None) for line in order.lines)


def _resolve_seller(db: Session, hub: Hub, stock_item: StockItem) -> int:
    """The agent accountable for fulfilling the order: the hub's lead agent, else
    whoever stocked the item. In the hub model this 'seller' packs and dispatches
    but is NOT paid the sale proceeds (the platform owns the goods)."""
    seller_id = hub.lead_agent_id or stock_item.created_by
    if not seller_id:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This godown has no responsible agent assigned; cannot take orders yet.",
        )
    return seller_id


def create_shelf_order(
    db: Session,
    *,
    stock_item: StockItem,
    buyer: User,
    quantity: float,
    actor_id: int,
    grade_spec_id: int | None = None,
) -> Order:
    """Reserve shelf stock and create a CONFIRMED order for it. Commits.

    Mirrors the legacy ``_materialise_order`` reservation/snapshot/notify shape,
    but sources from a ``StockItem`` and skips inspection + buyer approval (the
    goods were verified at intake). The order is ready to quote and pay at once.
    """
    if stock_item.status != "active":
        raise HTTPException(status.HTTP_409_CONFLICT, "This item is no longer available")

    hub = db.get(Hub, stock_item.hub_id)
    if hub is None or hub.status != "active":
        raise HTTPException(status.HTTP_409_CONFLICT, "This godown is not active")

    seller_id = _resolve_seller(db, hub, stock_item)
    if seller_id == buyer.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "You cannot buy stock you manage")

    want = qty(quantity)
    # Minimum order quantity: the stricter of the per-item and per-commodity rule.
    from app.models.catalog import Commodity

    commodity = db.get(Commodity, stock_item.commodity_id)
    product_moq = qty(commodity.min_order_qty) if commodity and commodity.min_order_qty else qty(0)
    item_moq = qty(stock_item.min_order_qty) if stock_item.min_order_qty else qty(0)
    moq = max(product_moq, item_moq)
    if moq > qty(0) and want < moq:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Below minimum order quantity ({moq} {stock_item.unit})",
        )

    # Reserve against live availability under a row lock (real on Postgres, a
    # no-op on SQLite dev). Prevents overselling the shelf.
    fresh = db.get(StockItem, stock_item.id, with_for_update=True)
    if want > qty(fresh.available_qty):
        raise HTTPException(status.HTTP_409_CONFLICT, "Quantity exceeds available stock")
    fresh.reserved_qty = qty(fresh.reserved_qty) + want
    # When the shelf is now fully committed, take the item off sale so it drops
    # out of discovery and carts (agents restock to reactivate).
    if qty(fresh.available_qty) <= qty(0):
        fresh.status = "out_of_stock"

    grade = grade_spec_id or fresh.grade_spec_id
    accepted_terms = {
        "source": "hub",
        "hub_id": hub.id,
        "hub_public_id": hub.public_id,
        "stock_item_id": fresh.id,
        "stock_public_id": fresh.public_id,
        "price_per_unit": str(money(fresh.shelf_price)),
        "quantity": str(want),
        "unit": fresh.unit,
        "grade_spec_id": grade,
        "quality_grade": fresh.quality_grade,
        "commodity_id": fresh.commodity_id,
        "variety_id": fresh.variety_id,
        # Origin mandal = the godown's mandal; drives pricing + delivery distance.
        "mandal_id": hub.mandal_id,
    }

    order = Order(
        public_id=gen_order_id(),
        buyer_id=buyer.id,
        seller_id=seller_id,
        offer_id=None,
        status=S.CONFIRMED,
        accepted_terms=accepted_terms,
    )
    db.add(order)
    db.flush()
    db.add(
        OrderLine(
            order_id=order.id,
            stock_item_id=fresh.id,
            quantity=want,
            price_per_unit=money(fresh.shelf_price),
            unit=fresh.unit,
            grade_spec_id=grade,
            allocation_status="reserved",
        )
    )

    notify.send(db, user_id=buyer.id, title="Order placed",
                body=f"Order {order.public_id} is confirmed. Complete payment to schedule delivery.",
                object_type="order", object_id=order.public_id)
    notify.send(db, user_id=seller_id, title="New shelf order",
                body=f"Order {order.public_id}: {want} {fresh.unit} reserved from {hub.name}.",
                object_type="order", object_id=order.public_id)
    audit.record(db, actor_id=actor_id, action="shelf.order.create", object_type="order",
                 object_id=order.public_id,
                 new_values={"stock_item": fresh.public_id, "quantity": str(want),
                             "hub": hub.public_id})
    db.commit()
    db.refresh(order)
    return order


def settle_shelf_stock(db: Session, order: Order) -> None:
    """On settlement move each shelf line reserved -> sold and relieve the godown
    inventory at cost (COGS). No farmer/seller payout — the platform owns the
    goods. Does NOT commit (the caller commits inside ``accept_and_settle``)."""
    for line in order.lines:
        if not line.stock_item_id:
            continue
        si = db.get(StockItem, line.stock_item_id, with_for_update=True)
        if si is not None:
            dq = qty(line.quantity)
            si.reserved_qty = max(qty(0), qty(si.reserved_qty) - dq)
            si.sold_qty = qty(si.sold_qty) + dq
            # Relieve inventory at its weighted-average procurement cost. Skipped
            # (no-op) when no cost basis was recorded, keeping the ledger balanced.
            cost = money(si.avg_cost_per_unit) if si.avg_cost_per_unit is not None else money(0)
            cogs = money(cost * dq)
            if cogs > money(0):
                ledger.post(
                    db,
                    txn_group=f"cogs:{order.public_id}:{si.public_id}",
                    order_id=order.id,
                    currency=si.currency or "INR",
                    legs=[
                        Leg("cogs", LedgerDirection.DEBIT, cogs, "cost of goods sold"),
                        Leg("godown_inventory", LedgerDirection.CREDIT, cogs,
                            "relieve shelf stock sold"),
                    ],
                )
        line.allocation_status = "delivered"
