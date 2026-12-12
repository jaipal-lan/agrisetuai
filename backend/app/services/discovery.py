"""Buyer shelf-stock discovery (KissanSetu v2, agent-hub model).

Buyers see produce held at the **nearest godowns** to their delivery point. The
search starts at a base radius (``discovery_radius_base_km``, 100 km) and widens
in steps (``discovery_radius_step_km``, +50 km) up to a cap
(``discovery_radius_max_km``) only when nothing is in stock closer — so a buyer
in a sparsely served area still sees something, while a well-served buyer sees
local stock first. Delivery time and an indicative charge scale with distance.

Market/mandi prices are never part of discovery — buyers see only the shelf
price (see ``api/stock``).
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.money import D, money, qty
from app.models.catalog import Commodity
from app.models.hub import Hub, StockItem
from app.services.distance import haversine_km


def _candidates(db: Session, *, commodity_id, category, q) -> list[tuple[StockItem, Hub]]:
    """Active shelf items (with stock to sell) at active, geo-located hubs,
    optionally filtered by commodity / category / name search."""
    stmt = select(StockItem).where(StockItem.status == "active")
    if commodity_id is not None:
        stmt = stmt.where(StockItem.commodity_id == commodity_id)

    # Name/category filters resolve through the commodity.
    com_filter_ids: set[int] | None = None
    if category or q:
        cstmt = select(Commodity.id)
        if category:
            cstmt = cstmt.where(Commodity.category == category)
        if q:
            like = f"%{q.lower()}%"
            from sqlalchemy import func, or_
            cstmt = cstmt.where(or_(
                func.lower(Commodity.name).like(like),
                func.lower(func.coalesce(Commodity.name_te, "")).like(like),
            ))
        com_filter_ids = set(db.scalars(cstmt))
        if not com_filter_ids:
            return []

    hub_cache: dict[int, Hub | None] = {}
    out: list[tuple[StockItem, Hub]] = []
    for si in db.scalars(stmt):
        if com_filter_ids is not None and si.commodity_id not in com_filter_ids:
            continue
        if qty(si.available_qty) <= qty(0):
            continue
        hub = hub_cache.get(si.hub_id, ...)
        if hub is ...:
            hub = db.get(Hub, si.hub_id)
            hub_cache[si.hub_id] = hub
        if hub is None or hub.status != "active" or hub.latitude is None or hub.longitude is None:
            continue
        out.append((si, hub))
    return out


def find_nearby_stock(
    db: Session,
    lat: float,
    lng: float,
    *,
    commodity_id: int | None = None,
    category: str | None = None,
    q: str | None = None,
) -> tuple[list[tuple[float, float, StockItem, Hub]], float]:
    """Return (hits, radius_km_used). Each hit is
    (straight_line_km, road_km, stock_item, hub), sorted nearest-first.

    Gates on straight-line distance against the discovery radius (base, widening
    only when nothing closer is in stock). ``road_km`` (straight x
    road_distance_factor) is what the delivery estimate and the eventual quote
    use, so browse estimates and checkout agree.
    """
    scored: list[tuple[float, float, StockItem, Hub]] = []
    for si, hub in _candidates(db, commodity_id=commodity_id, category=category, q=q):
        straight = haversine_km(lat, lng, float(hub.latitude), float(hub.longitude))
        road = straight * settings.road_distance_factor
        scored.append((straight, road, si, hub))
    scored.sort(key=lambda t: t[0])

    base = settings.discovery_radius_base_km
    step = max(1.0, settings.discovery_radius_step_km)
    cap = settings.discovery_radius_max_km
    radius = base
    while radius <= cap:
        within = [t for t in scored if t[0] <= radius]
        if within:
            return within, radius
        radius += step
    return [], cap


def delivery_estimate(db: Session, *, road_km: float, origin_mandal_id: int | None,
                      commodity_id: int | None) -> tuple[float, str | None]:
    """A browse-time delivery estimate that scales with distance:
    (est_hours, 'from' charge). The charge is the weight-independent floor of the
    applicable pricing rule (per-km + fixed pickup, clamped to the rule's
    min/max); the exact, weight-aware charge locks at confirm-quote. Returns a
    None charge when no rule applies."""
    # ~40 km/h effective on rural routes + 1h handling buffer, min 2h.
    est_hours = max(2.0, road_km / 40.0 + 1.0)

    from app.api.pricing import active_rule_for

    handling = None
    if commodity_id is not None:
        c = db.get(Commodity, commodity_id)
        handling = c.handling_class if c else None
    rule = active_rule_for(db, mandal_id=origin_mandal_id, handling_class=handling)
    charge_from: str | None = None
    if rule is not None:
        raw = D(str(road_km)) * D(str(rule.rate_per_km)) + D(str(rule.fixed_pickup_fee))
        charge = max(D(str(rule.min_transport_charge)), raw)
        if rule.max_transport_charge is not None:
            charge = min(charge, D(str(rule.max_transport_charge)))
        charge_from = str(money(charge))
    return est_hours, charge_from
