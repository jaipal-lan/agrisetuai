from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import get_current_user, require_roles
from app.core.rbac import Role
from app.models.carrier import Carrier
from app.models.common import OrderStatus as S
from app.models.location import Mandal
from app.models.order import Order, Shipment
from app.services import dispatch, distance

router = APIRouter(prefix="/logistics", tags=["logistics"])

_ops = require_roles(Role.FIELD_LEADER, Role.FIELD_MANAGER, Role.SUPERADMIN)

# Pipeline buckets for the control tower.
_AWAITING = (S.PAID, S.PACKING, S.READY_FOR_PICKUP)
_IN_TRANSIT = (S.PICKED_UP, S.IN_TRANSIT, S.OUT_FOR_DELIVERY)
# Ops-attention thresholds (hours). Deliberately generous for the pilot.
UNASSIGNED_OVERDUE_HOURS = 12
STALE_GPS_HOURS = 6


def _hours_since(dt) -> float | None:
    if not dt:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return round((datetime.now(timezone.utc) - dt).total_seconds() / 3600, 1)


@router.get("/distance")
def distance_between(
    from_mandal_id: int,
    to_mandal_id: int,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Computed road distance between two mandals, with how it was derived.

    Used by the quote preview and by confirm-quote when no override is given.
    """
    if not db.get(Mandal, from_mandal_id) or not db.get(Mandal, to_mandal_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Mandal not found")
    return distance.route_km_between(db, from_mandal_id, to_mandal_id).to_json()


@router.get("/serviceability")
def serviceability(mandal_id: int, user=Depends(get_current_user), db: Session = Depends(get_db)):
    m = db.get(Mandal, mandal_id)
    if not m:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Mandal not found")
    return {
        "mandal_id": m.id,
        "name": m.name,
        "serviceable": m.serviceable,
        "has_coordinates": m.latitude is not None and m.longitude is not None,
    }


@router.get("/carriers/suggest")
def suggest_carriers(
    order_id: int,
    vehicle_class: str | None = None,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Ranked carrier suggestions for an order (best eligible first), each row
    carrying why it is/isn't eligible. Previews what auto-assign would pick."""
    order = db.get(Order, order_id)
    if not order:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Order not found")
    staff = user.role in (Role.FIELD_LEADER, Role.FIELD_MANAGER, Role.SUPERADMIN, Role.TRANSPORT)
    if not staff and user.id != order.buyer_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not your order")
    dest = dispatch.destination_mandal(db, order)
    rows = dispatch.suggest(db, order, vehicle_class)
    return {
        "order_id": order.id,
        "public_id": order.public_id,
        "destination": dest.name if dest else None,
        "best": next((r for r in rows if r["eligible"]), None),
        "suggestions": rows,
    }


@router.get("/control-tower")
def control_tower(limit: int = 30, user=Depends(_ops), db: Session = Depends(get_db)):
    """Ops-wide logistics view: pipeline counts, orders awaiting a courier (with a
    suggested carrier), in-transit shipments (with GPS freshness), exceptions that
    need attention, and each carrier's current load. Staff only."""
    pipeline_states = list(_AWAITING) + list(_IN_TRANSIT) + [
        S.DELIVERED_PENDING_ACCEPTANCE, S.DELIVERY_FAILED]
    orders = list(db.scalars(
        select(Order).where(Order.status.in_(pipeline_states)).order_by(Order.updated_at)))
    ship_by_order = {}
    if orders:
        ship_by_order = {s.order_id: s for s in db.scalars(
            select(Shipment).where(Shipment.order_id.in_([o.id for o in orders])))}

    # Batch the lookups the loop (and the per-order suggestion below) would otherwise
    # repeat per row: destination mandals in one query, and every carrier plus its
    # active load once — reused for both the suggestions and the carrier-load panel.
    mandal_ids = set()
    for o in orders:
        t = o.accepted_terms or {}
        mid = t.get("destination_mandal_id") or t.get("mandal_id")
        if mid:
            mandal_ids.add(mid)
    mandal_by_id = {}
    if mandal_ids:
        mandal_by_id = {m.id: m for m in db.scalars(select(Mandal).where(Mandal.id.in_(mandal_ids)))}
    all_carriers = list(db.scalars(select(Carrier).order_by(Carrier.name)))
    loads = dispatch.active_loads(db)

    counts = {"awaiting_courier": 0, "ready_for_pickup": 0, "in_transit": 0,
              "delivered_pending": 0, "held_at_warehouse": 0}
    awaiting, in_transit, exceptions = [], [], []

    for o in orders:
        sh = ship_by_order.get(o.id)
        t = o.accepted_terms or {}
        mid = t.get("destination_mandal_id") or t.get("mandal_id")
        dest = mandal_by_id.get(mid) if mid else None
        dest_name = dest.name if dest else None

        if o.status == S.DELIVERY_FAILED:
            counts["held_at_warehouse"] += 1
            continue
        if o.status == S.DELIVERED_PENDING_ACCEPTANCE:
            counts["delivered_pending"] += 1
            continue
        if o.status in _IN_TRANSIT:
            counts["in_transit"] += 1
            ping_h = _hours_since(sh.last_location_at) if sh else None
            stale = ping_h is None or ping_h > STALE_GPS_HOURS
            in_transit.append({
                "order_id": o.id, "public_id": o.public_id, "status": str(o.status),
                "courier_name": sh.courier_name if sh else None, "destination": dest_name,
                "last_ping_hours": ping_h, "stale_gps": stale})
            if stale:
                exceptions.append({
                    "type": "stale_gps", "order_id": o.id, "public_id": o.public_id,
                    "detail": "No GPS ping yet" if ping_h is None else f"No GPS ping for {ping_h}h"})
            continue

        # Awaiting bucket (paid / packing / ready-for-pickup).
        if o.status == S.READY_FOR_PICKUP:
            counts["ready_for_pickup"] += 1
        if not (sh and sh.courier_id):
            counts["awaiting_courier"] += 1
            waiting_h = _hours_since(o.updated_at)
            awaiting.append({
                "order_id": o.id, "public_id": o.public_id, "status": str(o.status),
                "destination": dest_name, "waiting_hours": waiting_h, "suggestion": None})
            if waiting_h is not None and waiting_h > UNASSIGNED_OVERDUE_HOURS:
                exceptions.append({
                    "type": "unassigned_overdue", "order_id": o.id, "public_id": o.public_id,
                    "detail": f"Waiting {waiting_h}h for a courier"})

    # Worst-first ordering, then bound the lists before the per-order suggestion query.
    awaiting.sort(key=lambda r: -(r["waiting_hours"] or 0))
    in_transit.sort(key=lambda r: (not r["stale_gps"], -(r["last_ping_hours"] or 0)))
    awaiting = awaiting[:limit]
    for row in awaiting:  # fill suggested carrier only for the rows we return
        o = db.get(Order, row["order_id"])  # already loaded above — served from the identity map
        best = dispatch.best_carrier(db, o, loads=loads, carriers=all_carriers) if o else None
        if best:
            row["suggestion"] = {"carrier_id": best["carrier_id"], "name": best["name"]}

    carriers = [{
        "carrier_id": c.id, "name": c.name, "code": c.code, "active": bool(c.active),
        "kyc_status": c.kyc_status,
        "rating": float(c.rating) if c.rating is not None else None,
        "active_load": loads.get(c.id, 0),
    } for c in all_carriers]

    return {
        "pipeline": counts,
        "awaiting": awaiting,
        "in_transit": in_transit[:limit],
        "exceptions": exceptions[:limit],
        "carriers": carriers,
        "thresholds": {"unassigned_overdue_hours": UNASSIGNED_OVERDUE_HOURS,
                       "stale_gps_hours": STALE_GPS_HOURS},
    }
