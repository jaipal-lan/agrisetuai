"""Mandi-price anchoring: map a listing's commodity to today's government mandi
modal price, so sellers price to the market and buyers can see how a listing
compares. Reference only — the mandi price is an observation, never a guaranteed
sale price on this platform.

Matching is by commodity NAME (market prices carry no commodity_id), using the
national modal median across reporting markets, converted to Rupees per kg.
"""
from statistics import median

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.prices import MarketPrice

# Sale units -> kg, so a listing's per-unit price can be compared to a per-kg mandi
# modal. Non-weight units have no reliable kg basis; treated as per-kg (documented).
_UNIT_TO_KG = {"kg": 1.0, "quintal": 100.0, "ton": 1000.0, "tonne": 1000.0, "litre": 1.0}


def modal_per_kg(modal_price, unit: str | None) -> float | None:
    """A mandi modal price (usually Rupees/quintal) as Rupees/kg."""
    try:
        m = float(modal_price)
    except (TypeError, ValueError):
        return None
    u = (unit or "").lower()
    if "qtl" in u or "quintal" in u:
        return m / 100.0
    if "ton" in u:
        return m / 1000.0
    return m  # already per-kg (or unknown — assume per-kg)


def listing_per_kg(asking_price, unit: str | None) -> float | None:
    """A listing's per-unit asking price as Rupees/kg."""
    try:
        a = float(asking_price)
    except (TypeError, ValueError):
        return None
    factor = _UNIT_TO_KG.get((unit or "kg").lower(), 1.0)
    return a / factor if factor else a


def _ref_from_rows(name: str, rows: list[MarketPrice]) -> dict | None:
    vals = [v for v in (modal_per_kg(p.modal_price, p.unit) for p in rows) if v is not None]
    if not vals:
        return None
    return {
        "commodity": name,
        "per_kg": round(median(vals), 2),
        "market_count": len(vals),
        "as_of": rows[0].as_of,
        "source_name": rows[0].source_name,
    }


def build_index(db: Session) -> dict:
    """{commodity_name_lower: reference} across all commodities, in one query —
    for bulk list views (avoids a per-listing price query)."""
    by_c: dict[str, list[MarketPrice]] = {}
    for p in db.scalars(select(MarketPrice)):
        by_c.setdefault(p.commodity, []).append(p)
    idx = {}
    for name, rows in by_c.items():
        ref = _ref_from_rows(name, rows)
        if ref:
            idx[name.lower()] = ref
    return idx


def reference_from_index(index: dict, commodity_name: str | None) -> dict | None:
    if not commodity_name:
        return None
    return index.get(commodity_name.lower())


def reference(db: Session, commodity_name: str | None) -> dict | None:
    """Single-commodity lookup (detail views / the sell form)."""
    if not commodity_name:
        return None
    rows = list(db.scalars(select(MarketPrice).where(MarketPrice.commodity == commodity_name)))
    return _ref_from_rows(commodity_name, rows)


def anchor(ref: dict | None, asking_price, unit: str | None) -> dict | None:
    """A listing's mandi anchor: the mandi per-kg modal plus how the listing's
    price compares (positive delta = above mandi, negative = below)."""
    if not ref:
        return None
    out = {
        "modal_per_kg": ref["per_kg"],
        "as_of": ref["as_of"],
        "market_count": ref["market_count"],
        "source_name": ref["source_name"],
        "basis": "national",
    }
    lpk = listing_per_kg(asking_price, unit)
    if lpk is not None and ref["per_kg"]:
        out["listing_per_kg"] = round(lpk, 2)
        out["delta_pct"] = round((lpk / ref["per_kg"] - 1) * 100, 1)
    return out
