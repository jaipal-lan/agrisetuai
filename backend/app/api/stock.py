"""Buyer-facing godown shelf stock (KissanSetu v2).

Buyers view and purchase from shelf ``StockItem`` held at a hub. A purchase
creates a CONFIRMED order (goods already verified at intake) via
``services.shelf_orders`` and then follows the normal quote -> pay -> pack ->
deliver flow. Market/mandi prices are deliberately NOT exposed here — the buyer
sees only the shelf price.
"""
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import get_current_user
from app.core.money import money, qty
from app.models.hub import Hub, StockItem
from app.models.location import Mandal
from app.models.user import User
from app.services import discovery, shelf_orders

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


def _resolve_origin(db: Session, user: User, lat, lng, mandal_id):
    """The buyer's delivery point as (lat, lng): an explicit map pin / manual
    search wins, then a chosen mandal's centroid, then the buyer's default saved
    address. None when nothing resolves (the UI then asks for a location)."""
    if lat is not None and lng is not None:
        return float(lat), float(lng)
    if mandal_id is not None:
        m = db.get(Mandal, mandal_id)
        if m is not None and m.latitude is not None and m.longitude is not None:
            return float(m.latitude), float(m.longitude)
    from app.models.account import SavedAddress

    addr = db.scalar(
        select(SavedAddress).where(SavedAddress.user_id == user.id)
        .order_by(SavedAddress.is_default.desc(), SavedAddress.id)
    )
    if addr is not None and addr.mandal_id:
        m = db.get(Mandal, addr.mandal_id)
        if m is not None and m.latitude is not None and m.longitude is not None:
            return float(m.latitude), float(m.longitude)
    return None


@router.get("/nearby")
def nearby(
    lat: float | None = Query(default=None),
    lng: float | None = Query(default=None),
    mandal_id: int | None = Query(default=None),
    commodity_id: int | None = Query(default=None),
    category: str | None = Query(default=None),
    q: str | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Shelf stock near the buyer, nearest-first. Location comes from a map pin
    (``lat``/``lng``), a manually chosen ``mandal_id``, or the buyer's default
    saved address. Searches within the base radius and widens only if nothing is
    in stock closer; each item carries its distance and a delivery estimate."""
    origin = _resolve_origin(db, user, lat, lng, mandal_id)
    if origin is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Tell us where to deliver: share your location, pick a mandal, or set a default address.",
        )
    o_lat, o_lng = origin
    hits, radius = discovery.find_nearby_stock(
        db, o_lat, o_lng, commodity_id=commodity_id, category=category, q=q
    )
    items = []
    for straight_km, road_km, si, hub in hits:
        est_hours, charge_from = discovery.delivery_estimate(
            db, road_km=road_km, origin_mandal_id=hub.mandal_id, commodity_id=si.commodity_id
        )
        row = _stock_json(db, si)
        row.update({
            "hub_public_id": hub.public_id,
            "distance_km": round(straight_km, 1),
            "est_delivery_hours": round(est_hours, 1),
            "est_delivery_charge_from": charge_from,
        })
        items.append(row)
    return {"radius_km": radius, "count": len(items), "items": items}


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
