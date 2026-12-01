"""Transport distance between mandals (PRD section 8 / Phase D).

`route_km` feeds the pricing engine's transport charge. It used to be passed in by
hand; this service computes it from mandal coordinates so quotes are reproducible
and not caller-controlled.

The default provider is `haversine`: great-circle distance between two mandal
centroids, scaled by `road_distance_factor` to approximate road distance. A real
maps/routing provider (OSRM, Google, Mapbox) can be swapped in behind
`route_km_between` without touching the pricing or order code — same signature,
same return shape.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from decimal import Decimal

import httpx
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.money import D
from app.models.location import Mandal

log = logging.getLogger("agrisetu.distance")

_REAL_PROVIDERS = ("osrm", "google", "mapbox")

# Process-local cache of provider road distances, keyed by (provider, rounded
# coords). Mandal centroids don't move, so a pair's road distance is stable — this
# avoids re-hitting the routing API for the same pair on every quote.
_route_cache: dict[tuple, float] = {}


@dataclass
class RouteResult:
    route_km: Decimal
    source: str  # "haversine" | "default" | "override"
    serviceable: bool
    from_mandal_id: int | None = None
    to_mandal_id: int | None = None

    def to_json(self) -> dict:
        return {
            "route_km": str(self.route_km),
            "source": self.source,
            "serviceable": self.serviceable,
            "from_mandal_id": self.from_mandal_id,
            "to_mandal_id": self.to_mandal_id,
        }


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometres between two WGS84 points."""
    r = 6371.0088  # mean Earth radius (km)
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _has_coords(m: Mandal | None) -> bool:
    return m is not None and m.latitude is not None and m.longitude is not None


def _http_route_km(provider: str, lat1: float, lon1: float, lat2: float, lon2: float) -> float | None:
    """Call a real routing provider and return driving distance in km, or None if
    the provider isn't configured or anything goes wrong (fail open — the caller
    falls back to haversine so a quote is never blocked)."""
    timeout = settings.route_api_timeout_seconds
    try:
        if provider == "osrm":
            base = (settings.osrm_base_url or "").rstrip("/")
            if not base:
                return None
            r = httpx.get(f"{base}/route/v1/driving/{lon1},{lat1};{lon2},{lat2}",
                          params={"overview": "false"}, timeout=timeout)
            data = r.json()
            if r.status_code == 200 and data.get("code") == "Ok" and data.get("routes"):
                return float(data["routes"][0]["distance"]) / 1000.0
        elif provider == "google":
            if not settings.google_maps_api_key:
                return None
            r = httpx.get("https://maps.googleapis.com/maps/api/distancematrix/json",
                          params={"origins": f"{lat1},{lon1}", "destinations": f"{lat2},{lon2}",
                                  "mode": "driving", "key": settings.google_maps_api_key}, timeout=timeout)
            data = r.json()
            el = ((data.get("rows") or [{}])[0].get("elements") or [{}])[0]
            if r.status_code == 200 and el.get("status") == "OK" and el.get("distance"):
                return float(el["distance"]["value"]) / 1000.0
        elif provider == "mapbox":
            if not settings.mapbox_token:
                return None
            r = httpx.get(f"https://api.mapbox.com/directions/v5/mapbox/driving/{lon1},{lat1};{lon2},{lat2}",
                          params={"access_token": settings.mapbox_token, "overview": "false"}, timeout=timeout)
            data = r.json()
            if r.status_code == 200 and data.get("code") == "Ok" and data.get("routes"):
                return float(data["routes"][0]["distance"]) / 1000.0
    except Exception as e:  # noqa: BLE001 — provider down/slow/malformed: fall back
        log.warning("routing provider %s failed: %s", provider, e)
    return None


def _provider_route_km(provider: str, lat1: float, lon1: float, lat2: float, lon2: float) -> float | None:
    """Cached wrapper over _http_route_km (successes only)."""
    key = (provider, round(lat1, 5), round(lon1, 5), round(lat2, 5), round(lon2, 5))
    if key in _route_cache:
        return _route_cache[key]
    km = _http_route_km(provider, lat1, lon1, lat2, lon2)
    if km is not None:
        if len(_route_cache) > 5000:  # crude bound; real mandal pairs are few
            _route_cache.clear()
        _route_cache[key] = km
    return km


def is_serviceable(db: Session, mandal_id: int | None) -> bool:
    if mandal_id is None:
        return False
    m = db.get(Mandal, mandal_id)
    return bool(m and m.serviceable)


def route_km_between(
    db: Session,
    from_mandal_id: int | None,
    to_mandal_id: int | None,
    *,
    override: Decimal | float | None = None,
) -> RouteResult:
    """Resolve the billable road distance between two mandals.

    Precedence: an explicit non-negative ``override`` wins (manual correction /
    backward compatibility); otherwise compute from coordinates; otherwise fall
    back to the configured default so a quote can still be produced.
    """
    serviceable = is_serviceable(db, to_mandal_id) and (
        from_mandal_id is None or is_serviceable(db, from_mandal_id)
    )

    if override is not None and D(override) >= 0:
        return RouteResult(
            route_km=D(override), source="override", serviceable=serviceable,
            from_mandal_id=from_mandal_id, to_mandal_id=to_mandal_id,
        )

    a = db.get(Mandal, from_mandal_id) if from_mandal_id else None
    b = db.get(Mandal, to_mandal_id) if to_mandal_id else None

    if _has_coords(a) and _has_coords(b):
        la, lo = float(a.latitude), float(a.longitude)
        lb, lob = float(b.latitude), float(b.longitude)
        provider = settings.distance_provider

        # Real routing provider (gated): actual road distance, no road_distance_factor.
        if provider in _REAL_PROVIDERS:
            km = _provider_route_km(provider, la, lo, lb, lob)
            if km is not None:
                return RouteResult(
                    route_km=D(round(max(km, 1.0), 1)), source=provider, serviceable=serviceable,
                    from_mandal_id=from_mandal_id, to_mandal_id=to_mandal_id,
                )
            # provider unconfigured/unreachable → fall through to haversine.

        # Haversine (default, and the fallback when a real provider can't answer).
        straight = haversine_km(la, lo, lb, lob)
        # Same-mandal or co-located centroids still incur a minimum local haul.
        km = max(straight * settings.road_distance_factor, 1.0)
        return RouteResult(
            route_km=D(round(km, 1)), source="haversine", serviceable=serviceable,
            from_mandal_id=from_mandal_id, to_mandal_id=to_mandal_id,
        )

    return RouteResult(
        route_km=D(settings.default_route_km), source="default", serviceable=serviceable,
        from_mandal_id=from_mandal_id, to_mandal_id=to_mandal_id,
    )
