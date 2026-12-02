"""Carrier auto-assignment (dispatch) logic.

Picks the best tied-up carrier for an order's shipment instead of a human guessing.
A carrier is *eligible* when it is active, KYC-verified, serves the destination
area, and offers the required vehicle class (when one is specified). Eligible
carriers are ranked best-first by rating (desc), then lightest active load (so work
spreads fairly across couriers), then name (stable tiebreak).

Pure read helpers — no commits. Callers (orders.auto_assign_courier,
logistics.suggest/control_tower) decide what to do with the ranking.
"""
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.carrier import Carrier
from app.models.common import OrderStatus as S
from app.models.location import Mandal
from app.models.order import Order, Shipment

# Order states in which an assigned carrier is actively committed to the trip —
# used to measure each carrier's current workload for fair spreading.
INFLIGHT = (S.PAID, S.PACKING, S.READY_FOR_PICKUP, S.PICKED_UP,
            S.IN_TRANSIT, S.OUT_FOR_DELIVERY)


def destination_mandal(db: Session, order: Order) -> Mandal | None:
    terms = order.accepted_terms or {}
    mid = terms.get("destination_mandal_id") or terms.get("mandal_id")
    return db.get(Mandal, mid) if mid else None


def _area_tokens(db: Session, mandal: Mandal | None) -> set[str]:
    """The mandal's own name plus its district and state, lowercased — the set a
    carrier's free-form service_areas is matched against."""
    if not mandal:
        return set()
    toks = {mandal.name}
    district = mandal.district
    if district:
        toks.add(district.name)
        if district.state:
            toks.add(district.state.name)
    return {t.strip().lower() for t in toks if t and t.strip()}


def serves_area(carrier: Carrier, area_tokens: set[str]) -> bool:
    """A carrier with no declared service_areas serves everywhere (pilot default).
    Otherwise any overlap (exact or substring, case-insensitive) counts, since
    service_areas is free-form (mandal / district / state names)."""
    areas = [a.strip().lower() for a in (carrier.service_areas or []) if a and a.strip()]
    if not areas:
        return True
    if not area_tokens:
        return True  # unknown destination — don't exclude anyone
    return any(a == t or a in t or t in a for a in areas for t in area_tokens)


def vehicle_ok(carrier: Carrier, vehicle_class: str | None) -> bool:
    """When a vehicle class is required and the carrier declares its fleet, it must
    offer that class; a carrier that declares no classes is treated as flexible."""
    if not vehicle_class:
        return True
    classes = carrier.vehicle_classes or []
    return not classes or vehicle_class in classes


def active_load(db: Session, carrier_id: int) -> int:
    return db.scalar(
        select(func.count(Shipment.id)).join(Order, Shipment.order_id == Order.id).where(
            Shipment.courier_id == carrier_id, Order.status.in_(INFLIGHT))
    ) or 0


def active_loads(db: Session) -> dict[int, int]:
    """Every carrier's active (inflight) load in a single grouped query —
    {carrier_id: count}. Lets a caller scoring many carriers (suggest) or many
    orders (control tower) avoid a per-carrier count query."""
    rows = db.execute(
        select(Shipment.courier_id, func.count(Shipment.id))
        .join(Order, Shipment.order_id == Order.id)
        .where(Shipment.courier_id.is_not(None), Order.status.in_(INFLIGHT))
        .group_by(Shipment.courier_id)
    ).all()
    return {cid: n for cid, n in rows}


def _rank_key(row: dict):
    # Eligible first; then best rating (None sorts last); then lightest load; then name.
    rating = row["rating"] if row["rating"] is not None else -1.0
    return (not row["eligible"], -rating, row["active_load"], row["name"].lower())


def suggest(db: Session, order: Order, vehicle_class: str | None = None, *,
            loads: dict[int, int] | None = None,
            carriers: list[Carrier] | None = None) -> list[dict]:
    """Every carrier scored for this order, best-first, each row carrying the exact
    reasons it is or isn't eligible (so the UI can explain the pick).

    `loads` / `carriers` let a caller that scores several orders (e.g. the control
    tower) pass the carrier list and the active-load map it already fetched, so this
    doesn't re-query them per order."""
    area = _area_tokens(db, destination_mandal(db, order))
    if loads is None:
        loads = active_loads(db)
    if carriers is None:
        carriers = list(db.scalars(select(Carrier)))
    rows = []
    for c in carriers:
        serves = serves_area(c, area)
        veh = vehicle_ok(c, vehicle_class)
        verified = c.kyc_status == "verified"
        rows.append({
            "carrier_id": c.id, "name": c.name, "code": c.code,
            "active": bool(c.active), "kyc_status": c.kyc_status,
            "rating": float(c.rating) if c.rating is not None else None,
            "active_load": loads.get(c.id, 0),
            "serves_area": serves, "vehicle_ok": veh,
            "vehicle_classes": c.vehicle_classes or [],
            "eligible": bool(c.active and verified and serves and veh),
        })
    rows.sort(key=_rank_key)
    return rows


def best_carrier(db: Session, order: Order, vehicle_class: str | None = None, *,
                 loads: dict[int, int] | None = None,
                 carriers: list[Carrier] | None = None) -> dict | None:
    """The top eligible carrier for the order, or None when none qualifies."""
    for row in suggest(db, order, vehicle_class, loads=loads, carriers=carriers):
        if row["eligible"]:
            return row
    return None
