"""Buyer shopping cart (KissanSetu v2, agent-hub model).

A buyer collects shelf ``StockItem`` from one or more godowns, then checks out.
Checkout **splits the cart into one shelf order per item**, so each item's own
hub/agent owns its shipment (and same-destination orders pool delivery
downstream). Items whose stock has run out are auto-removed — on view and at
checkout — so a buyer never pays for stock an agent has already sold.
"""
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import get_current_user
from app.core.money import money, qty
from app.models.cart import CartItem
from app.models.hub import Hub, StockItem
from app.models.user import User
from app.services import shelf_orders

router = APIRouter(prefix="/cart", tags=["cart"])


def _live_stock(db: Session, stock_item_id: int) -> StockItem | None:
    """A shelf item that is still sellable (active with stock), else None."""
    si = db.get(StockItem, stock_item_id)
    if si is None or si.status != "active" or qty(si.available_qty) <= qty(0):
        return None
    return si


def _prune(db: Session, buyer_id: int) -> list[int]:
    """Drop cart rows whose stock is gone/out-of-stock (the auto-remove rule).
    Returns the stock_item_ids removed. Caller commits."""
    removed: list[int] = []
    rows = db.scalars(select(CartItem).where(CartItem.buyer_id == buyer_id))
    for ci in list(rows):
        if _live_stock(db, ci.stock_item_id) is None:
            removed.append(ci.stock_item_id)
            db.delete(ci)
    return removed


def _item_json(db: Session, ci: CartItem, si: StockItem) -> dict:
    from app.models.catalog import Commodity

    commodity = db.get(Commodity, si.commodity_id)
    hub = db.get(Hub, si.hub_id)
    want = qty(ci.quantity)
    avail = qty(si.available_qty)
    return {
        "id": ci.id,
        "stock_item_id": si.id,
        "stock_public_id": si.public_id,
        "hub_id": si.hub_id,
        "hub_name": hub.name if hub else None,
        "commodity": commodity.name if commodity else None,
        "commodity_te": commodity.name_te if commodity else None,
        "quality_grade": si.quality_grade,
        "unit": si.unit,
        "quantity": str(want),
        "available_qty": str(avail),
        "shelf_price": str(money(si.shelf_price)),
        "line_total": str(money(si.shelf_price * want)),
        "currency": si.currency,
        # True when the line can be ordered as-is at checkout.
        "orderable": want <= avail and want > qty(0),
    }


def _cart_json(db: Session, buyer_id: int) -> dict:
    rows = list(db.scalars(
        select(CartItem).where(CartItem.buyer_id == buyer_id).order_by(CartItem.id)
    ))
    items, total = [], money(0)
    hubs: set[int] = set()
    for ci in rows:
        si = db.get(StockItem, ci.stock_item_id)
        if si is None:
            continue
        row = _item_json(db, ci, si)
        items.append(row)
        hubs.add(si.hub_id)
        if row["orderable"]:
            total += money(row["line_total"])
    return {
        "items": items,
        "count": len(items),
        # How many separate shipments a checkout will create (one per hub).
        "shipment_count": len(hubs),
        "subtotal": str(total),
    }


@router.get("")
def get_cart(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The buyer's cart, after auto-removing any items whose stock has run out."""
    removed = _prune(db, user.id)
    if removed:
        db.commit()
    out = _cart_json(db, user.id)
    out["removed_sold_out"] = removed
    return out


class AddItem(BaseModel):
    stock_item_id: int
    quantity: float = Field(gt=0)


def _validate_qty(db: Session, si: StockItem, want) -> None:
    from app.models.catalog import Commodity

    want = qty(want)
    if want > qty(si.available_qty):
        raise HTTPException(status.HTTP_409_CONFLICT, "Quantity exceeds available stock")
    commodity = db.get(Commodity, si.commodity_id)
    product_moq = qty(commodity.min_order_qty) if commodity and commodity.min_order_qty else qty(0)
    item_moq = qty(si.min_order_qty) if si.min_order_qty else qty(0)
    moq = max(product_moq, item_moq)
    if moq > qty(0) and want < moq:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            f"Below minimum order quantity ({moq} {si.unit})")


@router.post("/items", status_code=status.HTTP_201_CREATED)
def add_item(body: AddItem, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Add a shelf item to the cart (or set its quantity if already present)."""
    si = _live_stock(db, body.stock_item_id)
    if si is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This item is not available")
    _validate_qty(db, si, body.quantity)
    ci = db.scalar(select(CartItem).where(
        CartItem.buyer_id == user.id, CartItem.stock_item_id == si.id))
    if ci is None:
        ci = CartItem(buyer_id=user.id, stock_item_id=si.id, quantity=qty(body.quantity))
        db.add(ci)
    else:
        ci.quantity = qty(body.quantity)
    db.commit()
    return _cart_json(db, user.id)


class UpdateItem(BaseModel):
    quantity: float = Field(gt=0)


@router.patch("/items/{item_id}")
def update_item(item_id: int, body: UpdateItem, user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    """Change a cart line's quantity."""
    ci = db.get(CartItem, item_id)
    if ci is None or ci.buyer_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Cart item not found")
    si = _live_stock(db, ci.stock_item_id)
    if si is None:
        db.delete(ci)
        db.commit()
        raise HTTPException(status.HTTP_409_CONFLICT, "This item is no longer available")
    _validate_qty(db, si, body.quantity)
    ci.quantity = qty(body.quantity)
    db.commit()
    return _cart_json(db, user.id)


@router.delete("/items/{item_id}")
def remove_item(item_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Remove a line from the cart."""
    ci = db.get(CartItem, item_id)
    if ci is None or ci.buyer_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Cart item not found")
    db.delete(ci)
    db.commit()
    return _cart_json(db, user.id)


@router.post("/checkout")
def checkout(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Turn the cart into orders: one CONFIRMED shelf order per item, reserving
    its stock. Shipment responsibility splits to each item's hub/agent. Items
    whose stock ran out are skipped (and dropped from the cart), not fatal — the
    rest still go through. The buyer then quotes + pays each order."""
    rows = list(db.scalars(
        select(CartItem).where(CartItem.buyer_id == user.id).order_by(CartItem.id)
    ))
    if not rows:
        raise HTTPException(status.HTTP_409_CONFLICT, "Your cart is empty")

    created: list[dict] = []
    skipped: list[dict] = []
    hubs: set[int] = set()
    for ci in rows:
        si = db.get(StockItem, ci.stock_item_id)
        try:
            if si is None:
                raise HTTPException(status.HTTP_409_CONFLICT, "Item no longer available")
            hub_id = si.hub_id
            order = shelf_orders.create_shelf_order(
                db, stock_item=si, buyer=user, quantity=float(ci.quantity), actor_id=user.id
            )
            created.append({"stock_item_id": ci.stock_item_id, "hub_id": hub_id,
                            "order_id": order.id, "order_public_id": order.public_id,
                            "status": order.status})
            hubs.add(hub_id)
            db.delete(ci)
            db.commit()
        except HTTPException as e:
            db.rollback()
            skipped.append({"stock_item_id": ci.stock_item_id, "reason": e.detail})
            # Drop a permanently-unavailable item from the cart; keep it when the
            # issue is a transient quantity clash the buyer can fix.
            if _live_stock(db, ci.stock_item_id) is None:
                _dead = db.get(CartItem, ci.id)
                if _dead is not None:
                    db.delete(_dead)
                    db.commit()
    # One order per item, but shipment responsibility is per hub/agent — so
    # same-hub orders count as one shipment (they pool delivery downstream).
    return {"orders": created, "skipped": skipped,
            "order_count": len(created), "shipment_count": len(hubs)}
