"""Inventory allocation helpers.

A single place for returning reserved stock to availability, so cancellation, a
full refund and a failed inspection all release godown ``StockItem`` stock the
same way (and we never leak reserved quantity that can no longer be sold).
"""
from decimal import Decimal as D

from sqlalchemy.orm import Session

from app.models.hub import StockItem


def release_reserved(db: Session, order) -> int:
    """Return any still-reserved/packed line quantities to availability.

    Only lines that have NOT yet been handed over (allocation_status in
    reserved/packed) are released; delivered/sold stock is left alone. Safe to
    call more than once — an already-released line is skipped. Returns the number
    of lines released.
    """
    released = 0
    for line in order.lines:
        if line.allocation_status not in ("reserved", "packed"):
            continue
        if line.stock_item_id:
            si = db.get(StockItem, line.stock_item_id, with_for_update=True)
            if si:
                si.reserved_qty = max(D("0"), D(si.reserved_qty) - D(line.quantity))
                # Freed stock goes back on sale if it had sold out.
                if si.status == "out_of_stock" and (
                    (D(si.total_qty) - D(si.reserved_qty) - D(si.sold_qty)) > D("0")
                ):
                    si.status = "active"
        else:
            continue
        line.allocation_status = "released"
        released += 1
    return released
