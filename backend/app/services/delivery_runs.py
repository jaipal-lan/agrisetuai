"""Transport-cost pooling: group paid, pre-pickup orders headed to the same
destination mandal into one delivery run, split one trip's cost across them
pro-rata by billable weight, refund each buyer the difference, and pay the
transport partner the pooled (shared) amount at settlement.

Money model (per order, over its lifetime, nets to zero on transport_payable):
  capture:    transport_payable  += transport_charge            (buyer paid a full trip)
  pool:       transport_payable  -= rebate ; cash_clearing -= rebate   (refund the buyer)
  settle:     transport_payable  -= fair_share                   (pay transport the shared cost)
  where rebate = transport_charge - fair_share, fair_share = pooled_trip_cost * wkg/Σwkg.

The pooled trip cost is the single longest leg among the orders (one vehicle, one
route to the cluster); a buyer is never surcharged (rebate floored at 0).

v1 constraint: prepaid orders only (cash is in hand, so the rebate is a real
refund) in a pre-pickup state. COD/credit orders are not poolable here.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.ids import public_id
from app.core.money import D, money, qty
from app.models.common import LedgerDirection
from app.models.common import OrderStatus as S
from app.models.finance import Refund
from app.models.order import DeliveryRun, DeliveryRunOrder, Order
from app.services import ledger
from app.services.ledger import Leg
from app.services.pricing_engine import billable_kg_for

POOLABLE_STATES = (S.PAID, S.PACKING, S.READY_FOR_PICKUP)
_PREPAID = (None, "online")  # payment methods whose cash is already collected


class PoolError(ValueError):
    pass


def _billable_kg(order: Order):
    t = order.accepted_terms or {}
    return qty(billable_kg_for(t.get("unit"), t.get("quantity") or 0))


def _transport_charge(order: Order):
    return money((order.quote or {}).get("transport_charge", 0))


def _is_prepaid(order: Order) -> bool:
    return (order.quote or {}).get("payment_method") in _PREPAID


def candidates(db: Session) -> list[dict]:
    """Poolable orders (paid, pre-pickup, prepaid, not already pooled) grouped by
    destination mandal, for destinations with two or more such orders."""
    from app.models.location import Mandal

    pooled_ids = {m.order_id for m in db.scalars(select(DeliveryRunOrder))}
    groups: dict[int, list[Order]] = {}
    for o in db.scalars(select(Order).where(Order.status.in_([str(s) for s in POOLABLE_STATES]))):
        if o.id in pooled_ids or not _is_prepaid(o):
            continue
        dest = (o.accepted_terms or {}).get("destination_mandal_id")
        if not dest:
            continue
        groups.setdefault(dest, []).append(o)
    out = []
    for dest, orders in groups.items():
        if len(orders) < 2:
            continue
        m = db.get(Mandal, dest)
        charges = [_transport_charge(o) for o in orders]
        current_total = sum(charges, money(0))
        pooled = max(charges)
        out.append({
            "destination_mandal_id": dest,
            "destination": m.name if m else None,
            "order_count": len(orders),
            "current_transport_total": str(current_total),
            "pooled_trip_cost": str(pooled),
            "potential_saving": str(current_total - pooled),
            "orders": [
                {"order_id": o.id, "public_id": o.public_id,
                 "transport_charge": str(_transport_charge(o)),
                 "billable_kg": str(_billable_kg(o))}
                for o in orders
            ],
        })
    return out


def create_run(db: Session, order_ids: list[int], actor_id: int | None = None) -> DeliveryRun:
    """Pool the given orders into one delivery run: validate, compute each order's
    fair share + rebate, post the buyer rebates, and persist the run. Does NOT
    commit. Raises PoolError on any invalid input (nothing is written)."""
    orders = [o for o in (db.get(Order, oid) for oid in dict.fromkeys(order_ids)) if o is not None]
    if len(orders) < 2:
        raise PoolError("A pooled delivery needs at least two orders.")

    dests = {(o.accepted_terms or {}).get("destination_mandal_id") for o in orders}
    if len(dests) != 1 or None in dests:
        raise PoolError("All orders must share one destination mandal.")
    dest = next(iter(dests))

    for o in orders:
        if o.status not in [str(s) for s in POOLABLE_STATES]:
            raise PoolError(f"Order {o.public_id} is not poolable (must be paid and not yet picked up).")
        if not _is_prepaid(o):
            raise PoolError(f"Order {o.public_id} is not prepaid; pooling supports prepaid orders only.")
        if db.scalar(select(DeliveryRunOrder).where(DeliveryRunOrder.order_id == o.id)):
            raise PoolError(f"Order {o.public_id} is already in a delivery run.")

    wkg = {o.id: _billable_kg(o) for o in orders}
    charges = {o.id: _transport_charge(o) for o in orders}
    total_kg = sum(wkg.values(), qty(0))
    if total_kg <= qty(0):
        raise PoolError("Orders have no billable weight to split the trip by.")
    pooled = max(charges.values())

    run = DeliveryRun(public_id=public_id("RUN", 8), destination_mandal_id=dest, status="open",
                      pooled_trip_cost=pooled, total_billable_kg=total_kg,
                      order_count=len(orders), created_by=actor_id)
    db.add(run)
    db.flush()

    for o in orders:
        share = money(D(pooled) * (D(wkg[o.id]) / D(total_kg)))
        rebate = money(charges[o.id] - share)
        if rebate < money(0):  # never surcharge a buyer when pooling
            rebate, share = money(0), charges[o.id]
        db.add(DeliveryRunOrder(run_id=run.id, order_id=o.id, billable_kg=wkg[o.id],
                                transport_charge=charges[o.id], fair_share=share, rebate=rebate))
        if rebate > money(0):
            cur = (o.quote or {}).get("currency", "INR")
            ledger.post(
                db, txn_group=f"pool-rebate:{run.public_id}:{o.public_id}",
                legs=[
                    Leg("transport_payable", LedgerDirection.DEBIT, rebate, "transport pooling: trip shared"),
                    Leg("cash_clearing", LedgerDirection.CREDIT, rebate, "transport pooling rebate to buyer"),
                ],
                order_id=o.id, currency=cur)
            db.add(Refund(order_id=o.id, amount=rebate, currency=cur, reason_code="transport_pooling",
                          actor_id=actor_id, idempotency_key=f"poolrebate:{o.id}", status="posted",
                          note=f"Pooled delivery {run.public_id}"))
    return run


def transport_payout_basis(db: Session, order: Order):
    """The amount the transport partner is paid for this order at settlement: the
    pooled fair share when the order is in a run, else its full transport charge.
    Keeps transport_payable balanced after a pooling rebate."""
    member = db.scalar(select(DeliveryRunOrder).where(DeliveryRunOrder.order_id == order.id))
    if member is not None:
        return money(member.fair_share)
    return _transport_charge(order)


def to_json(db: Session, run: DeliveryRun) -> dict:
    from app.models.location import Mandal

    m = db.get(Mandal, run.destination_mandal_id) if run.destination_mandal_id else None
    members = list(db.scalars(select(DeliveryRunOrder).where(DeliveryRunOrder.run_id == run.id)))
    orders = {o.id: o.public_id for o in db.scalars(
        select(Order).where(Order.id.in_([mm.order_id for mm in members])))} if members else {}
    total_rebate = sum((money(mm.rebate) for mm in members), money(0))
    return {
        "id": run.id,
        "public_id": run.public_id,
        "destination": m.name if m else None,
        "status": run.status,
        "order_count": run.order_count,
        "pooled_trip_cost": str(money(run.pooled_trip_cost)),
        "total_rebated": str(total_rebate),
        "created_at": run.created_at.isoformat() if run.created_at else None,
        "orders": [
            {"order_public_id": orders.get(mm.order_id), "order_id": mm.order_id,
             "billable_kg": str(qty(mm.billable_kg)),
             "transport_charge": str(money(mm.transport_charge)),
             "fair_share": str(money(mm.fair_share)), "rebate": str(money(mm.rebate))}
            for mm in members
        ],
    }
