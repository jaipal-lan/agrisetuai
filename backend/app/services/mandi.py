"""Mandi-price anchoring: map a listing's commodity to today's government mandi
modal price, so sellers price to the market and buyers can see how a listing
compares. Reference only — the mandi price is an observation, never a guaranteed
sale price on this platform.

Matching is by commodity NAME (market prices carry no commodity_id). The anchor
is **state-preferred**: when the listing's own state reports a modal for the
commodity, that state's median is used; otherwise it falls back to the national
median across all reporting markets. Prices are converted to Rupees per kg.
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


def _ref_from_rows(name: str, rows: list[MarketPrice], *, basis: str = "national",
                   scope_state: str | None = None) -> dict | None:
    vals = [v for v in (modal_per_kg(p.modal_price, p.unit) for p in rows) if v is not None]
    if not vals:
        return None
    return {
        "commodity": name,
        "per_kg": round(median(vals), 2),
        "market_count": len(vals),
        "as_of": rows[0].as_of,
        "source_name": rows[0].source_name,
        "basis": basis,          # "state" | "national"
        "scope_state": scope_state,  # the state name when basis == "state"
    }


def build_index(db: Session) -> dict:
    """{commodity_lower: {"national": ref, "states": {state_lower: ref}}} across all
    commodities, in one query — for bulk list views (avoids a per-listing query).
    Each listing then picks its own state's ref (or the national one)."""
    buckets: dict[str, dict] = {}
    for p in db.scalars(select(MarketPrice)):
        b = buckets.setdefault(p.commodity.lower(), {"name": p.commodity, "all": [], "states": {}})
        b["all"].append(p)
        st = (p.state or "").strip()
        if st:
            b["states"].setdefault(st.lower(), {"name": st, "rows": []})["rows"].append(p)
    idx: dict[str, dict] = {}
    for key, b in buckets.items():
        national = _ref_from_rows(b["name"], b["all"])
        if not national:
            continue
        states = {}
        for sl, sb in b["states"].items():
            r = _ref_from_rows(b["name"], sb["rows"], basis="state", scope_state=sb["name"])
            if r:
                states[sl] = r
        idx[key] = {"national": national, "states": states}
    return idx


def reference_from_index(index: dict, commodity_name: str | None,
                         state: str | None = None) -> dict | None:
    """Pick the state's ref when the index has one for (commodity, state), else the
    national ref. `state` is the listing's own state name."""
    if not commodity_name:
        return None
    bundle = index.get(commodity_name.lower())
    if not bundle:
        return None
    if state:
        r = bundle["states"].get(state.lower())
        if r:
            return r
    return bundle["national"]


def reference(db: Session, commodity_name: str | None, state: str | None = None) -> dict | None:
    """Single-commodity lookup (detail views / the sell form). State-preferred when
    `state` is given and that state reports the commodity, else national."""
    if not commodity_name:
        return None
    rows = list(db.scalars(select(MarketPrice).where(MarketPrice.commodity == commodity_name)))
    if not rows:
        return None
    if state:
        srows = [p for p in rows if (p.state or "").strip().lower() == state.lower()]
        if srows:
            return _ref_from_rows(commodity_name, srows, basis="state", scope_state=srows[0].state)
    return _ref_from_rows(commodity_name, rows)


def mandal_state_index(db: Session) -> dict:
    """{mandal_id: state_name} via mandal -> district -> state, in one query, so a
    bulk list view can resolve each listing's state without a per-row lookup."""
    from app.models.location import District, Mandal, State

    rows = db.execute(
        select(Mandal.id, State.name)
        .join(District, Mandal.district_id == District.id)
        .join(State, District.state_id == State.id)
    )
    return {mid: name for mid, name in rows}


def state_for_mandal(db: Session, mandal_id: int | None) -> str | None:
    """The state name for a single mandal (detail views / the sell form)."""
    if not mandal_id:
        return None
    from app.models.location import District, Mandal, State

    return db.scalar(
        select(State.name)
        .join(District, State.id == District.state_id)
        .join(Mandal, District.id == Mandal.district_id)
        .where(Mandal.id == mandal_id)
    )


def anchor(ref: dict | None, asking_price, unit: str | None) -> dict | None:
    """A listing's mandi anchor: the mandi per-kg modal plus how the listing's
    price compares (positive delta = above mandi, negative = below). Carries the
    basis ("state"/"national") and, for a state anchor, the state name."""
    if not ref:
        return None
    out = {
        "modal_per_kg": ref["per_kg"],
        "as_of": ref["as_of"],
        "market_count": ref["market_count"],
        "source_name": ref["source_name"],
        "basis": ref.get("basis", "national"),
        "scope_state": ref.get("scope_state"),
    }
    lpk = listing_per_kg(asking_price, unit)
    if lpk is not None and ref["per_kg"]:
        out["listing_per_kg"] = round(lpk, 2)
        out["delta_pct"] = round((lpk / ref["per_kg"] - 1) * 100, 1)
    return out
