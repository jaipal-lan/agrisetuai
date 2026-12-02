"""Rule-based fraud / risk signals for staff review.

Deterministic checks over data the platform already holds — no external service,
no ML. Each rule returns flags with the concrete reasons behind them, so an
operator can judge, not a black box. Tuned to be low-false-positive: a flag means
"worth a look", never an automated block.
"""
from __future__ import annotations

from statistics import median

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.money import money
from app.models.catalog import Commodity
from app.models.common import OrderStatus as S
from app.models.marketplace import Listing, ListingMedia
from app.models.order import Order
from app.models.support import Dispute, MediaObject
from app.models.user import FarmerProfile, User

_SEV_RANK = {"high": 0, "medium": 1, "low": 2}

# Order states that represent a real, committed transaction (for self-dealing).
_REAL_ORDER = (S.PAID, S.PACKING, S.READY_FOR_PICKUP, S.PICKED_UP, S.IN_TRANSIT,
               S.OUT_FOR_DELIVERY, S.DELIVERED_PENDING_ACCEPTANCE, S.COMPLETED, S.SETTLED)


def _name(db: Session, user_id: int) -> str | None:
    u = db.get(User, user_id) if user_id else None
    return (u.name if u else None) or (f"user#{user_id}" if user_id else None)


def _self_dealing(db: Session) -> list[dict]:
    """A buyer buying from themselves — wash trades to inflate reputation/volume."""
    flags = []
    for o in db.scalars(select(Order).where(Order.buyer_id == Order.seller_id,
                                            Order.status.in_(_REAL_ORDER))):
        flags.append({
            "type": "self_dealing", "severity": "high",
            "entity_type": "order", "entity_id": o.id, "public_id": o.public_id,
            "label": _name(db, o.buyer_id),
            "reasons": ["Buyer and seller are the same account (possible wash trade)"],
        })
    return flags


def _unverified_high_value(db: Session) -> list[dict]:
    """Open listings exposing high value from a seller who isn't KYC-verified."""
    threshold = money(settings.fraud_highvalue_inr)
    verified = {
        r for (r,) in db.execute(
            select(FarmerProfile.user_id).where(FarmerProfile.verification_status == "verified"))
    }
    flags = []
    for ls in db.scalars(select(Listing).where(Listing.status == "open")):
        if ls.seller_id in verified:
            continue
        value = money(ls.asking_price) * money(ls.available_qty)
        if value >= threshold:
            flags.append({
                "type": "unverified_high_value", "severity": "medium",
                "entity_type": "listing", "entity_id": ls.id, "public_id": f"listing #{ls.id}",
                "label": _name(db, ls.seller_id),
                "reasons": [f"Unverified seller with ₹{value} of open stock listed"],
            })
    return flags


def _price_outliers(db: Session) -> list[dict]:
    """A listing priced far from its peers for the same commodity + unit — catches
    bait pricing (too cheap) and gouging (too dear). Peer-relative, so it needs no
    external market feed and no cross-unit conversion."""
    low_m, high_m = settings.fraud_price_low_mult, settings.fraud_price_high_mult
    min_peers = settings.fraud_price_min_peers
    groups: dict[tuple, list[Listing]] = {}
    for ls in db.scalars(select(Listing).where(Listing.status == "open")):
        groups.setdefault((ls.commodity_id, ls.unit), []).append(ls)

    flags = []
    for (commodity_id, unit), items in groups.items():
        if len(items) < min_peers + 1:  # need enough peers to judge an outlier
            continue
        prices = sorted(float(x.asking_price) for x in items)
        med = median(prices)
        if med <= 0:
            continue
        cname = (db.get(Commodity, commodity_id).name if commodity_id else None) or "this commodity"
        for ls in items:
            p = float(ls.asking_price)
            if p < med * low_m or p > med * high_m:
                direction = "far below" if p < med else "far above"
                flags.append({
                    "type": "price_outlier", "severity": "low",
                    "entity_type": "listing", "entity_id": ls.id, "public_id": f"listing #{ls.id}",
                    "label": _name(db, ls.seller_id),
                    "reasons": [f"₹{money(p)}/{unit} is {direction} the ₹{money(med)}/{unit} "
                                f"median for {cname}"],
                })
    return flags


def _reused_images(db: Session) -> list[dict]:
    """Open listings that share the same photo (by image checksum) — a stock-photo
    or copied-listing smell. Reuses the checksums the media layer already stores;
    cross-seller reuse is treated as more suspicious than one seller re-listing."""
    open_listings = {ls.id: ls for ls in db.scalars(select(Listing).where(Listing.status == "open"))}
    if not open_listings:
        return []
    media = list(db.scalars(
        select(ListingMedia).where(ListingMedia.listing_id.in_(list(open_listings.keys())))))
    # Resolve each image's checksum: ListingMedia.checksum if set, else the
    # MediaObject registered under the same object_key.
    need = [m.object_key for m in media if not m.checksum]
    by_key: dict[str, str] = {}
    if need:
        for mo in db.scalars(select(MediaObject).where(MediaObject.object_key.in_(need))):
            if mo.checksum:
                by_key[mo.object_key] = mo.checksum

    checksum_listings: dict[str, set[int]] = {}
    for m in media:
        cs = m.checksum or by_key.get(m.object_key)
        if cs:
            checksum_listings.setdefault(cs, set()).add(m.listing_id)

    cross_seller: dict[int, bool] = {}
    for lids in checksum_listings.values():
        if len(lids) < 2:
            continue
        sellers = {open_listings[lid].seller_id for lid in lids}
        for lid in lids:
            cross_seller[lid] = cross_seller.get(lid, False) or (len(sellers) > 1)

    flags = []
    for lid, cross in cross_seller.items():
        ls = open_listings[lid]
        flags.append({
            "type": "reused_image", "severity": "medium" if cross else "low",
            "entity_type": "listing", "entity_id": ls.id, "public_id": f"listing #{ls.id}",
            "label": _name(db, ls.seller_id),
            "reasons": ["Listing photo is reused on other listings"
                        + (" by different sellers" if cross else "")],
        })
    return flags


def _dispute_abuse(db: Session) -> list[dict]:
    """Accounts that open disputes at an unusual rate (possible refund abuse)."""
    threshold = settings.fraud_dispute_count
    counts = db.execute(
        select(Dispute.opener_id, func.count(Dispute.id)).group_by(Dispute.opener_id)
    ).all()
    flags = []
    for opener_id, n in counts:
        if opener_id and n >= threshold:
            flags.append({
                "type": "dispute_abuse", "severity": "medium",
                "entity_type": "user", "entity_id": opener_id, "public_id": None,
                "label": _name(db, opener_id),
                "reasons": [f"Opened {n} disputes (threshold {threshold})"],
            })
    return flags


def scan(db: Session) -> dict:
    """Run all rules and return flags (most severe first) plus a summary."""
    flags = (_self_dealing(db) + _unverified_high_value(db)
             + _price_outliers(db) + _reused_images(db) + _dispute_abuse(db))
    flags.sort(key=lambda f: _SEV_RANK.get(f["severity"], 9))
    by_severity = {"high": 0, "medium": 0, "low": 0}
    by_type: dict[str, int] = {}
    for f in flags:
        by_severity[f["severity"]] = by_severity.get(f["severity"], 0) + 1
        by_type[f["type"]] = by_type.get(f["type"], 0) + 1
    return {"count": len(flags), "by_severity": by_severity, "by_type": by_type, "flags": flags}
