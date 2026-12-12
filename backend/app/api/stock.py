"""Buyer-facing godown shelf stock (KissanSetu v2).

Buyers view and purchase from shelf ``StockItem`` held at a hub. A purchase
creates a CONFIRMED order (goods already verified at intake) via
``services.shelf_orders`` and then follows the normal quote -> pay -> pack ->
deliver flow. Market/mandi prices are deliberately NOT exposed here — the buyer
sees only the shelf price.
"""
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import get_current_user
from app.core.money import money, qty
from app.models.hub import Hub, StockItem
from app.models.user import User
from app.services import shelf_orders

router = APIRouter(prefix="/stock", tags=["stock"])


def _stock_json(db: Session, si: StockItem) -> dict:
    from app.models.catalog import Commodity, Variety

    commodity = db.get(Commodity, si.commodity_id)
    variety = db.get(Variety, si.variety_id) if si.variety_id else None
    hub = db.get(Hub, si.hub_id)
    return {
        "id": si.id,
        "public_id": si.public_id,
        "hub_id": si.hub_id,
        "hub_name": hub.name if hub else None,
        "commodity_id": si.commodity_id,
        "commodity": commodity.name if commodity else None,
        "commodity_te": commodity.name_te if commodity else None,
        "variety": variety.name if variety else None,
        "quality_grade": si.quality_grade,
        "unit": si.unit,
        "available_qty": str(qty(si.available_qty)),
        "min_order_qty": str(qty(si.min_order_qty)),
        "shelf_price": str(money(si.shelf_price)),
        "currency": si.currency,
        "negotiable": bool(si.negotiable),
        "status": si.status,
    }


@router.get("/{stock_id}")
def get_stock(stock_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Shelf-item detail for a buyer's product page (shelf price only)."""
    si = db.get(StockItem, stock_id)
    if si is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Stock item not found")
    return _stock_json(db, si)


class BuyStockBody(BaseModel):
    quantity: float = Field(gt=0)
    grade_spec_id: int | None = None


@router.post("/{stock_id}/buy", status_code=status.HTTP_201_CREATED)
def buy_stock(
    stock_id: int,
    body: BuyStockBody,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Purchase from shelf stock: reserve the quantity and open a CONFIRMED order.

    One item per call (the multi-hub cart splits across items/hubs in a later
    step). The buyer then locks a quote and pays as usual.
    """
    si = db.get(StockItem, stock_id)
    if si is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Stock item not found")
    order = shelf_orders.create_shelf_order(
        db, stock_item=si, buyer=user, quantity=body.quantity,
        actor_id=user.id, grade_spec_id=body.grade_spec_id,
    )
    return {
        "order": {
            "id": order.id,
            "public_id": order.public_id,
            "status": order.status,
            "accepted_terms": order.accepted_terms,
        }
    }
