"""Reverse-logistics pickups (returns).

A ReturnRequest is opened automatically when a buyer reports a defect on a
return-required (staple) order. Ops/transport move it through its lifecycle here;
the refund for that order stays blocked until the return is `received` or `waived`
(see app.services.returns + perform_refund).
"""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import get_current_user
from app.core.rbac import Role
from app.models.order import Order, ReturnRequest
from app.services import audit, notify

router = APIRouter(prefix="/returns", tags=["returns"])

_OPS_ROLES = {Role.FIELD_LEADER, Role.FIELD_MANAGER, Role.SUPERADMIN, Role.TRANSPORT}

# Allowed status transitions for a return pickup.
_FLOW: dict[str, set[str]] = {
    "requested": {"pickup_scheduled", "picked_up", "waived", "closed"},
    "pickup_scheduled": {"picked_up", "waived", "closed"},
    "picked_up": {"received", "waived"},
    "received": {"closed"},
    "closed": set(),
    "waived": set(),
}


def _return_json(db: Session, rr: ReturnRequest) -> dict:
    order = db.get(Order, rr.order_id)
    return {
        "id": rr.id,
        "order_id": rr.order_id,
        "order_public_id": order.public_id if order else None,
        "dispute_id": rr.dispute_id,
        "buyer_id": rr.buyer_id,
        "reason_code": rr.reason_code,
        "status": rr.status,
        "carrier_id": rr.carrier_id,
        "note": rr.note,
        "picked_up_at": rr.picked_up_at.isoformat() if rr.picked_up_at else None,
        "received_at": rr.received_at.isoformat() if rr.received_at else None,
        "created_at": rr.created_at.isoformat() if rr.created_at else None,
    }


@router.get("")
def list_returns(user=Depends(get_current_user), db: Session = Depends(get_db)):
    stmt = select(ReturnRequest).order_by(ReturnRequest.id.desc())
    if user.role not in _OPS_ROLES:
        stmt = stmt.where(ReturnRequest.buyer_id == user.id)
    return [_return_json(db, rr) for rr in db.scalars(stmt.limit(200))]


@router.get("/{return_id}")
def get_return(return_id: int, user=Depends(get_current_user), db: Session = Depends(get_db)):
    rr = db.get(ReturnRequest, return_id)
    if not rr:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Return not found")
    if user.role not in _OPS_ROLES and rr.buyer_id != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not your return")
    return _return_json(db, rr)


class ReturnStatusBody(BaseModel):
    status: str
    note: str | None = None


@router.post("/{return_id}/status")
def update_return(return_id: int, body: ReturnStatusBody,
                  user=Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role not in _OPS_ROLES:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only ops/transport can progress a return")
    rr = db.get(ReturnRequest, return_id)
    if not rr:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Return not found")
    target = (body.status or "").strip().lower()
    if target not in _FLOW.get(rr.status, set()):
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"Cannot move return from {rr.status} to {target or '?'}")
    now = datetime.now(timezone.utc)
    rr.status = target
    if body.note:
        rr.note = body.note
    if target == "picked_up":
        rr.picked_up_at = now
        rr.carrier_id = rr.carrier_id or user.id
    elif target == "received":
        rr.received_at = now
    order = db.get(Order, rr.order_id)
    audit.record(db, actor_id=user.id, action="return.status", object_type="return",
                 object_id=str(rr.id), new_values={"status": target})
    # Keep the buyer informed; tell ops once the goods are back so the refund can go out.
    try:
        if order and target in ("picked_up", "received"):
            msg = ("Your returned goods have been collected." if target == "picked_up"
                   else "Your return has been received — your refund will be processed.")
            notify.send(db, user_id=rr.buyer_id, title="Return update", body=msg,
                        object_type="order", object_id=order.public_id)
    except Exception:
        pass
    db.commit()
    db.refresh(rr)
    return _return_json(db, rr)
