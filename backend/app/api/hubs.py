"""Agent-facing godown operations (KissanSetu v2, agent-hub model).

The backend behind the agent dashboard: record produce received from farmers
(``Intake``), stock it onto the shelf (which sets the shelf item's weighted-
average procurement cost — the COGS basis relieved on sale), pay farmers for
received goods, and update shelf stock by hand. Plus a simple farmer view of the
goods they've handed over and what they're owed.

Mandi/market prices live elsewhere and are intentionally not re-exposed here.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import get_current_user, require_roles
from app.core.money import D, money, qty
from app.core.rbac import Role
from app.models.finance import Payout
from app.models.hub import Hub, HubAgent, Intake, StockItem
from app.models.user import User
from app.services import audit, procurement

router = APIRouter(prefix="/hubs", tags=["hubs"])

_HUB_STAFF = (Role.FIELD_AGENT, Role.FIELD_LEADER, Role.FIELD_MANAGER, Role.SUPERADMIN)


def _staffs_hub(db: Session, hub: Hub, user: User) -> bool:
    """True when the user may operate this godown: platform staff, its lead
    agent, or a listed hub agent."""
    if user.role in (Role.FIELD_LEADER, Role.FIELD_MANAGER, Role.SUPERADMIN):
        return True
    if hub.lead_agent_id == user.id:
        return True
    return db.scalar(
        select(HubAgent).where(HubAgent.hub_id == hub.id, HubAgent.agent_id == user.id)
    ) is not None


def _hub_json(db: Session, hub: Hub) -> dict:
    from app.models.location import Mandal

    mandal = db.get(Mandal, hub.mandal_id) if hub.mandal_id else None
    return {
        "id": hub.id,
        "public_id": hub.public_id,
        "name": hub.name,
        "mandal_id": hub.mandal_id,
        "location": mandal.name if mandal else None,
        "address": hub.address,
        "status": hub.status,
        "is_lead": hub.lead_agent_id is not None,
    }


@router.get("/mine")
def my_hubs(user: User = Depends(require_roles(*_HUB_STAFF)), db: Session = Depends(get_db)):
    """The godowns this agent operates (lead or listed), driving the agent console.
    Platform staff (leader/manager/superadmin) see all active hubs."""
    if user.role in (Role.FIELD_LEADER, Role.FIELD_MANAGER, Role.SUPERADMIN):
        rows = db.scalars(select(Hub).where(Hub.status == "active").order_by(Hub.id))
        return [_hub_json(db, h) for h in rows]
    seen: dict[int, Hub] = {}
    for h in db.scalars(select(Hub).where(Hub.lead_agent_id == user.id)):
        seen[h.id] = h
    for ha in db.scalars(select(HubAgent).where(HubAgent.agent_id == user.id)):
        if ha.hub_id not in seen:
            h = db.get(Hub, ha.hub_id)
            if h is not None:
                seen[h.id] = h
    return [_hub_json(db, h) for h in sorted(seen.values(), key=lambda x: x.id)]


def _get_hub_for_staff(db: Session, hub_id: int, user: User) -> Hub:
    hub = db.get(Hub, hub_id)
    if hub is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Hub not found")
    if not _staffs_hub(db, hub, user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You do not operate this godown")
    return hub


def _payment_status(db: Session, intake: Intake) -> str:
    """How far along the farmer's payment is: pending -> approved -> paid."""
    payout = db.scalar(select(Payout).where(Payout.idempotency_key == f"procpay:{intake.public_id}"))
    if payout is None:
        return "pending"
    return "paid" if payout.status == "processed" else "approved"


def _intake_json(db: Session, intake: Intake, *, for_farmer: bool = False) -> dict:
    from app.models.catalog import Commodity
    from app.models.location import Mandal

    commodity = db.get(Commodity, intake.commodity_id)
    hub = db.get(Hub, intake.hub_id)
    mandal = db.get(Mandal, hub.mandal_id) if hub and hub.mandal_id else None
    agent = db.get(User, intake.agent_id)
    out = {
        "id": intake.id,
        "public_id": intake.public_id,
        "hub_id": intake.hub_id,
        "hub_name": hub.name if hub else None,
        "location": mandal.name if mandal else (hub.address if hub else None),
        "commodity": commodity.name if commodity else None,
        "commodity_te": commodity.name_te if commodity else None,
        "net_weight": str(qty(intake.net_weight)),
        "quality_grade": intake.quality_grade,
        "procurement_price_per_kg": str(money(intake.procurement_price_per_kg)),
        "procurement_total": str(money(intake.procurement_total)),
        "currency": intake.currency,
        "status": intake.status,
        "payment_status": _payment_status(db, intake),
        "paid_at": intake.paid_at.isoformat() if intake.paid_at else None,
        "created_at": intake.created_at.isoformat() if intake.created_at else None,
    }
    if for_farmer:
        out["agent_id"] = intake.agent_id
        out["agent_name"] = (agent.name if agent else None) or (agent.phone if agent else None)
    else:
        out["farmer_id"] = intake.farmer_id
        out["stock_item_id"] = intake.stock_item_id
    return out


def _stock_json(db: Session, si: StockItem) -> dict:
    from app.models.catalog import Commodity

    commodity = db.get(Commodity, si.commodity_id)
    return {
        "id": si.id,
        "public_id": si.public_id,
        "hub_id": si.hub_id,
        "commodity": commodity.name if commodity else None,
        "quality_grade": si.quality_grade,
        "unit": si.unit,
        "total_qty": str(qty(si.total_qty)),
        "reserved_qty": str(qty(si.reserved_qty)),
        "sold_qty": str(qty(si.sold_qty)),
        "available_qty": str(qty(si.available_qty)),
        "min_order_qty": str(qty(si.min_order_qty)),
        "shelf_price": str(money(si.shelf_price)),
        "avg_cost_per_unit": None if si.avg_cost_per_unit is None else str(money(si.avg_cost_per_unit)),
        "currency": si.currency,
        "status": si.status,
    }


# --- Intake: record produce received from a farmer -----------------------

class IntakeCreate(BaseModel):
    farmer_id: int
    commodity_id: int
    variety_id: int | None = None
    net_weight: float = Field(gt=0)
    gross_weight: float | None = None
    tare_weight: float | None = None
    quality_grade: str | None = None
    moisture_pct: float | None = None
    foreign_matter_pct: float | None = None
    damaged_pct: float | None = None
    photos: list | None = None
    procurement_price_per_kg: float = Field(gt=0)
    note: str | None = None


@router.post("/{hub_id}/intakes", status_code=status.HTTP_201_CREATED)
def create_intake(hub_id: int, body: IntakeCreate,
                  user: User = Depends(require_roles(*_HUB_STAFF)),
                  db: Session = Depends(get_db)):
    """Record a lot of produce received from a farmer into the godown. Posts the
    farmer procurement payable immediately (the hub now owns the stock and owes
    the farmer, paid within a week) — see the two-sided ledger."""
    hub = _get_hub_for_staff(db, hub_id, user)
    farmer = db.get(User, body.farmer_id)
    if farmer is None or farmer.role != Role.FARMER:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "farmer_id must be a farmer")

    total = money(D(str(body.net_weight)) * D(str(body.procurement_price_per_kg)))
    intake = Intake(
        hub_id=hub.id, farmer_id=farmer.id, agent_id=user.id,
        commodity_id=body.commodity_id, variety_id=body.variety_id,
        net_weight=qty(body.net_weight),
        gross_weight=qty(body.gross_weight) if body.gross_weight is not None else None,
        tare_weight=qty(body.tare_weight) if body.tare_weight is not None else None,
        quality_grade=body.quality_grade,
        moisture_pct=body.moisture_pct, foreign_matter_pct=body.foreign_matter_pct,
        damaged_pct=body.damaged_pct, photos=body.photos or [],
        procurement_price_per_kg=money(body.procurement_price_per_kg),
        procurement_total=total, status="received", note=body.note,
    )
    db.add(intake)
    db.flush()
    procurement.post_intake_payable(db, intake)
    audit.record(db, actor_id=user.id, action="intake.create", object_type="intake",
                 object_id=intake.public_id,
                 new_values={"farmer_id": farmer.id, "net_weight": str(intake.net_weight),
                             "total": str(total)})
    db.commit()
    db.refresh(intake)
    return _intake_json(db, intake)


@router.get("/{hub_id}/intakes")
def list_intakes(hub_id: int, status_filter: str | None = None,
                 user: User = Depends(require_roles(*_HUB_STAFF)),
                 db: Session = Depends(get_db)):
    """Intakes recorded at this godown (newest first), optionally by status."""
    hub = _get_hub_for_staff(db, hub_id, user)
    stmt = select(Intake).where(Intake.hub_id == hub.id).order_by(Intake.id.desc())
    if status_filter:
        stmt = stmt.where(Intake.status == status_filter)
    return [_intake_json(db, i) for i in db.scalars(stmt)]


# --- Stock the intake onto the shelf --------------------------------------

class StockIntakeBody(BaseModel):
    # Required only when this creates a NEW shelf item; appending to an existing
    # one keeps its price unless a new one is given.
    shelf_price: float | None = Field(default=None, gt=0)
    grade_spec_id: int | None = None
    min_order_qty: float | None = None


@router.post("/intakes/{intake_id}/stock")
def stock_intake(intake_id: int, body: StockIntakeBody,
                 user: User = Depends(require_roles(*_HUB_STAFF)),
                 db: Session = Depends(get_db)):
    """Move a received intake onto the sellable shelf.

    Appends the intake's net weight to the matching shelf item (same hub /
    commodity / variety / grade), or creates one. Recomputes the shelf item's
    weighted-average procurement cost (``avg_cost_per_unit``) — the COGS basis a
    sale relieves from godown inventory."""
    intake = db.get(Intake, intake_id)
    if intake is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Intake not found")
    hub = _get_hub_for_staff(db, intake.hub_id, user)
    if intake.stock_item_id is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "This intake is already stocked")

    grade = body.grade_spec_id if body.grade_spec_id is not None else None
    si = db.scalar(select(StockItem).where(
        StockItem.hub_id == hub.id,
        StockItem.commodity_id == intake.commodity_id,
        StockItem.variety_id == intake.variety_id,
        StockItem.quality_grade == intake.quality_grade,
        StockItem.status != "paused",
    ))
    add_qty = qty(intake.net_weight)
    unit_cost = money(intake.procurement_price_per_kg)

    if si is None:
        if body.shelf_price is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                "A shelf price is required to create a new shelf item")
        si = StockItem(
            hub_id=hub.id, commodity_id=intake.commodity_id, variety_id=intake.variety_id,
            grade_spec_id=grade, quality_grade=intake.quality_grade, unit="kg",
            total_qty=add_qty, reserved_qty=qty(0), sold_qty=qty(0),
            min_order_qty=qty(body.min_order_qty) if body.min_order_qty is not None else qty(0),
            shelf_price=money(body.shelf_price), avg_cost_per_unit=unit_cost,
            currency=intake.currency or "INR", status="active", created_by=user.id,
        )
        db.add(si)
        db.flush()
    else:
        # Weighted-average cost over the goods already on the shelf plus this lot.
        prior_qty = qty(si.total_qty)
        prior_cost = money(si.avg_cost_per_unit) if si.avg_cost_per_unit is not None else unit_cost
        new_total = prior_qty + add_qty
        if new_total > qty(0):
            si.avg_cost_per_unit = money(
                (prior_qty * prior_cost + add_qty * unit_cost) / new_total
            )
        si.total_qty = new_total
        if body.shelf_price is not None:
            si.shelf_price = money(body.shelf_price)
        if body.min_order_qty is not None:
            si.min_order_qty = qty(body.min_order_qty)
        if si.status == "out_of_stock" and qty(si.available_qty) > qty(0):
            si.status = "active"

    intake.stock_item_id = si.id
    intake.status = "stocked"
    audit.record(db, actor_id=user.id, action="intake.stock", object_type="intake",
                 object_id=intake.public_id,
                 new_values={"stock_item": si.public_id, "added_qty": str(add_qty)})
    db.commit()
    db.refresh(si)
    return {"intake": _intake_json(db, intake), "stock_item": _stock_json(db, si)}


# --- Pay the farmer for a received intake ---------------------------------

@router.post("/intakes/{intake_id}/pay")
def pay_intake(intake_id: int,
               user: User = Depends(require_roles(*_HUB_STAFF)),
               db: Session = Depends(get_db)):
    """Approve the farmer's payment for a received intake (due within a week).
    Accrues a pending farmer payout, disbursed later by the payout batch (which
    enforces a verified payout account). Idempotent per intake."""
    intake = db.get(Intake, intake_id)
    if intake is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Intake not found")
    _get_hub_for_staff(db, intake.hub_id, user)
    payout = procurement.approve_farmer_payment(db, intake, actor_id=user.id)
    if payout is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Nothing payable on this intake")
    audit.record(db, actor_id=user.id, action="intake.pay", object_type="intake",
                 object_id=intake.public_id, new_values={"amount": str(payout.amount)})
    db.commit()
    return _intake_json(db, intake)


# --- Agent shelf-stock management -----------------------------------------

@router.get("/{hub_id}/stock")
def hub_stock(hub_id: int, user: User = Depends(require_roles(*_HUB_STAFF)),
              db: Session = Depends(get_db)):
    """All shelf items at this godown (agent view — includes cost + reserved)."""
    hub = _get_hub_for_staff(db, hub_id, user)
    rows = db.scalars(select(StockItem).where(StockItem.hub_id == hub.id).order_by(StockItem.id.desc()))
    return [_stock_json(db, si) for si in rows]


class StockUpdate(BaseModel):
    shelf_price: float | None = Field(default=None, gt=0)
    status: str | None = None               # active | paused | out_of_stock
    min_order_qty: float | None = None
    set_total_qty: float | None = None       # agent recount (absolute)


@router.patch("/stock/{stock_id}")
def update_stock(stock_id: int, body: StockUpdate,
                 user: User = Depends(require_roles(*_HUB_STAFF)),
                 db: Session = Depends(get_db)):
    """Manually update a shelf item: price, availability (pause / resume), MOQ, or
    a physical recount. Agents keep stock accurate by hand; it goes out of stock
    at zero available."""
    si = db.get(StockItem, stock_id)
    if si is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Stock item not found")
    hub = db.get(Hub, si.hub_id)
    if hub is None or not _staffs_hub(db, hub, user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You do not operate this godown")

    if body.shelf_price is not None:
        si.shelf_price = money(body.shelf_price)
    if body.min_order_qty is not None:
        si.min_order_qty = qty(body.min_order_qty)
    if body.set_total_qty is not None:
        new_total = qty(body.set_total_qty)
        committed = qty(si.reserved_qty) + qty(si.sold_qty)
        if new_total < committed:
            raise HTTPException(status.HTTP_409_CONFLICT,
                                f"Total cannot drop below committed stock ({committed} {si.unit})")
        si.total_qty = new_total
    if body.status is not None:
        if body.status not in ("active", "paused", "out_of_stock"):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid status")
        si.status = body.status
    # Keep the availability flag honest after a recount / status change.
    if si.status == "active" and qty(si.available_qty) <= qty(0):
        si.status = "out_of_stock"
    elif si.status == "out_of_stock" and qty(si.available_qty) > qty(0):
        si.status = "active"

    audit.record(db, actor_id=user.id, action="stock.update", object_type="stock_item",
                 object_id=si.public_id, new_values=body.model_dump(exclude_none=True))
    db.commit()
    db.refresh(si)
    return _stock_json(db, si)


# --- Simple farmer view ----------------------------------------------------

@router.get("/farmer-intakes")
def farmer_intakes(user: User = Depends(require_roles(Role.FARMER)),
                   db: Session = Depends(get_db)):
    """The farmer's own simple view: goods handed to agents — which agent, where,
    what, how much, and the payment status / pending amount."""
    rows = list(db.scalars(
        select(Intake).where(Intake.farmer_id == user.id).order_by(Intake.id.desc())
    ))
    items = [_intake_json(db, i, for_farmer=True) for i in rows]
    pending = money(0)
    for i, row in zip(rows, items):
        if row["payment_status"] != "paid":
            pending += money(i.procurement_total)
    return {"items": items, "count": len(items), "pending_amount": str(pending)}
