from fastapi import APIRouter, Body, Depends, Header, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import get_current_user, require_roles
from app.core.ids import idempotency_key as gen_idem
from app.core.ids import lot_id as gen_lot
from app.core.ids import shipment_id as gen_shipment
from app.core.money import D, money
from app.core.rbac import Role
from app.models.common import InspectionOutcome, LedgerDirection
from app.models.common import OrderStatus as S
from app.models.common import ensure_aware, utcnow
from app.models.finance import Payment, Payout
from app.models.marketplace import Listing
from app.models.order import (
    Inspection,
    Lot,
    Order,
    OrderLine,
    Package,
    Shipment,
    ShipmentEvent,
    ShipmentLocation,
)
from app.services import audit
from app.services import inventory
from app.services import ledger
from app.services import notify
from app.services.ledger import Leg
from app.services.state_machine import InvalidTransition, transition

router = APIRouter(prefix="/orders", tags=["orders"])


def _get_order(order_id: int, db: Session) -> Order:
    order = db.get(Order, order_id)
    if not order:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Order not found")
    return order


# Delivery states a transport partner may open (shared delivery pool: /transport/jobs
# lists every active order to any courier, so any courier may view those orders).
_TRANSPORT_VIEW_STATES = (
    S.READY_FOR_PICKUP, S.PICKED_UP, S.IN_TRANSIT, S.OUT_FOR_DELIVERY,
    S.DELIVERED_PENDING_ACCEPTANCE, S.COMPLETED, S.SETTLED,
)


def _require_party(order: Order, user, *, buyer=False, seller=False, transport=False):
    staff = user.role in (Role.SUPERADMIN, Role.FIELD_MANAGER, Role.FIELD_LEADER)
    if staff:
        return
    # Transport partners get read access to orders they can work (never buyer/
    # seller-only actions, which pass buyer=/seller= and skip this branch).
    if transport and user.role == Role.TRANSPORT and order.status in _TRANSPORT_VIEW_STATES:
        return
    if buyer and user.id == order.buyer_id:
        return
    if seller and user.id == order.seller_id:
        return
    if not buyer and not seller and user.id in (order.buyer_id, order.seller_id):
        return
    raise HTTPException(status.HTTP_403_FORBIDDEN, "Not permitted for this order")


def _order_json(order: Order, db: Session, viewer=None, invoice_number=None, detail=True) -> dict:
    inspections = db.scalars(
        select(Inspection).where(Inspection.order_id == order.id).order_by(Inspection.id)
    )
    shipment = db.scalar(select(Shipment).where(Shipment.order_id == order.id))
    out = {
        "id": order.id,
        "public_id": order.public_id,
        "buyer_id": order.buyer_id,
        "seller_id": order.seller_id,
        "assigned_agent_id": order.assigned_agent_id,
        "status": order.status,
        "accepted_terms": order.accepted_terms,
        "quote": order.quote,
        "packing_video": order.packing_video,
        "buyer_total": None if order.buyer_total is None else str(order.buyer_total),
        "seller_payable": None if order.seller_payable is None else str(order.seller_payable),
        "invoice_number": invoice_number,
        "inspections": [
            {
                "id": i.id,
                "outcome": i.outcome,
                "net_qty": None if i.net_qty is None else str(i.net_qty),
                "gross_weight": None if i.gross_weight is None else str(i.gross_weight),
                "tare_weight": None if i.tare_weight is None else str(i.tare_weight),
                "checklist": i.checklist,
                "evidence": i.evidence,
                "reason_codes": i.reason_codes,
            }
            for i in inspections
        ],
        "shipment": None
        if shipment is None
        else {
            "public_id": shipment.public_id,
            "status": shipment.status,
            "vehicle_class": shipment.vehicle_class,
            "courier_id": shipment.courier_id,
            "courier_name": shipment.courier_name,
        },
        "history": [
            {
                "from": e.from_status,
                "to": e.to_status,
                "actor_id": e.actor_id,
                "reason_code": e.reason_code,
                "at": e.at.isoformat(),
            }
            for e in order.status_events
        ],
    }
    # Delivery OTP is only shown to the buyer / staff, never to unrelated roles.
    if shipment and shipment.proof_of_delivery and viewer is not None:
        staff = viewer.role in (Role.SUPERADMIN, Role.FIELD_MANAGER, Role.FIELD_LEADER, Role.TRANSPORT)
        if staff or viewer.id == order.buyer_id:
            out["delivery_otp"] = shipment.proof_of_delivery.get("otp")

    # Inspect-at-unboxing return window (only meaningful while awaiting acceptance),
    # so the buyer's screen can show a live countdown and gate the defect report.
    if order.status == S.DELIVERED_PENDING_ACCEPTANCE:
        from datetime import timedelta

        from app.models.common import ensure_aware
        from app.services.order_acceptance import delivered_at, window_hours_for_order

        da = delivered_at(db, order)
        wh = window_hours_for_order(db, order)
        if da is not None:
            da = ensure_aware(da)
            deadline = da + timedelta(hours=wh)
            seconds_left = int((deadline - utcnow()).total_seconds())
            out["return_window"] = {
                "delivered_at": da.isoformat(),
                "window_hours": wh,
                "deadline": deadline.isoformat(),
                "seconds_left": max(0, seconds_left),
                "can_report_defect": seconds_left > 0,
            }

    # Refund + return details are single-order concerns; skip the extra queries on
    # the orders-list hot path (detail=False).
    if not detail:
        return out

    # Refund visibility: the buyer (and staff) can see what has been refunded and
    # how much of the order remains refundable, so a refund never happens silently.
    from app.models.finance import Refund as _Refund
    refunds = list(db.scalars(select(_Refund).where(_Refund.order_id == order.id).order_by(_Refund.id)))
    if refunds:
        refunded = money(0)
        for r in refunds:
            refunded += money(r.amount)
        out["refunds"] = [
            {"amount": str(r.amount), "reason_code": r.reason_code, "status": r.status,
             "at": r.created_at.isoformat() if r.created_at else None}
            for r in refunds
        ]
        out["refunded_total"] = str(refunded)
        if order.buyer_total is not None:
            out["refundable_remaining"] = str(money(order.buyer_total) - refunded)

    # Open reverse-pickup (return) on this order, if any — buyer and staff see its state.
    from app.services import returns as _returns
    rr = _returns.active_return_for_order(db, order)
    if rr is not None:
        out["return_request"] = {"id": rr.id, "status": rr.status,
                                 "picked_up_at": rr.picked_up_at.isoformat() if rr.picked_up_at else None,
                                 "received_at": rr.received_at.isoformat() if rr.received_at else None}
    return out


# Why a buyer can't put an order on credit, as a buyer-readable message.
_CREDIT_REASON = {
    "no_credit_line": "No trade-credit line is set up for this account. Contact us to apply.",
    "credit_suspended": "Your trade-credit line is on hold. Please contact us.",
    "credit_overdue": "You have an overdue credit invoice. Settle it before ordering on credit.",
    "credit_limit_exceeded": "This order would exceed your available credit. Pay down the balance or pay another way.",
}


def _safe_transition(db, order, to, **kw):
    try:
        transition(db, order, to, **kw)
    except InvalidTransition as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e))


@router.get("")
def my_orders(user=Depends(get_current_user), db: Session = Depends(get_db)):
    rows = list(db.scalars(
        select(Order).where(or_(Order.buyer_id == user.id, Order.seller_id == user.id))
        .order_by(Order.created_at.desc())
    ))
    from app.models.finance import Invoice
    nums: dict[int, str] = {}
    if rows:
        ids = [o.id for o in rows]
        for oid, number in db.execute(
            select(Invoice.order_id, Invoice.number).where(Invoice.order_id.in_(ids))
        ):
            nums[oid] = number
    return [_order_json(o, db, user, nums.get(o.id), detail=False) for o in rows]


@router.get("/credit/summary")
def credit_summary(user=Depends(get_current_user), db: Session = Depends(get_db)):
    """The signed-in buyer's trade-credit facility: limit, outstanding, available,
    overdue, and the open invoices. {has_line: false} when none is set up.

    Declared before ``/{order_id}`` so the literal path isn't captured as an id."""
    from app.services import credit
    return credit.summary(db, user.id)


@router.get("/recurring")
def list_recurring(user=Depends(get_current_user), db: Session = Depends(get_db)):
    """The signed-in buyer's standing orders. Declared before ``/{order_id}`` so
    the literal path isn't captured as an id."""
    from app.models.order import RecurringOrder
    from app.services import recurring

    rows = db.scalars(select(RecurringOrder).where(
        RecurringOrder.buyer_id == user.id).order_by(RecurringOrder.id.desc()))
    return [recurring.to_json(db, ro) for ro in rows]


class RecurringStatus(BaseModel):
    status: str  # active | paused | cancelled


@router.post("/recurring/{rid}")
def update_recurring(rid: int, body: RecurringStatus, user=Depends(get_current_user),
                     db: Session = Depends(get_db)):
    """Pause, resume or cancel a standing order (the owning buyer only)."""
    from app.models.order import RecurringOrder
    from app.services import recurring

    ro = db.get(RecurringOrder, rid)
    if ro is None or ro.buyer_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Standing order not found")
    if body.status not in ("active", "paused", "cancelled"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "status must be active, paused or cancelled")
    ro.status = body.status
    # Resuming: if the next run is in the past, roll it forward so it doesn't
    # fire a burst immediately on the next scheduler tick.
    if body.status == "active":
        now = utcnow()
        if ro.next_run_at is None or ensure_aware(ro.next_run_at) < now:
            ro.next_run_at = recurring.next_run(ro.interval_days, now)
    db.commit()
    return recurring.to_json(db, ro)


@router.get("/{order_id}")
def get_order(order_id: int, user=Depends(get_current_user), db: Session = Depends(get_db)):
    from app.models.finance import Invoice

    order = _get_order(order_id, db)
    _require_party(order, user, transport=True)
    number = db.scalar(select(Invoice.number).where(Invoice.order_id == order.id))
    return _order_json(order, db, user, number)


@router.post("/{order_id}/reorder")
def reorder(order_id: int, user=Depends(get_current_user), db: Session = Depends(get_db)):
    """Buy the same product again: re-open a negotiation on the source listing at
    the previous terms. If that lot is gone, fall back to the cheapest active
    listing of the same commodity, else point the buyer to post an RFQ."""
    from app.services import recurring

    order = _get_order(order_id, db)
    _require_party(order, user, buyer=True)
    result = recurring.reorder_offer(db, order, user.id)
    db.commit()
    return result


# --- Recurring (standing) orders -----------------------------------------

class RecurringBody(BaseModel):
    interval_days: int = 14
    quantity: float | None = None


@router.post("/{order_id}/recurring")
def set_recurring(order_id: int, body: RecurringBody, user=Depends(get_current_user),
                  db: Session = Depends(get_db)):
    """Create (or update) a standing order that re-opens this order's negotiation on
    a cadence. The buyer still reviews and confirms each resulting order."""
    from app.models.order import RecurringOrder
    from app.services import recurring

    order = _get_order(order_id, db)
    _require_party(order, user, buyer=True)
    if body.interval_days not in recurring.VALID_INTERVALS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            f"interval_days must be one of {recurring.VALID_INTERVALS}.")
    if body.quantity is not None and body.quantity <= 0:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "quantity must be positive.")
    terms = order.accepted_terms or {}
    commodity_id = terms.get("commodity_id")
    if commodity_id is None and order.lines and order.lines[0].listing_id:
        lst = db.get(Listing, order.lines[0].listing_id)
        commodity_id = lst.commodity_id if lst else None

    # One standing order per (buyer, source order): upsert.
    ro = db.scalar(select(RecurringOrder).where(
        RecurringOrder.buyer_id == user.id, RecurringOrder.source_order_id == order.id))
    if ro is None:
        ro = RecurringOrder(buyer_id=user.id, source_order_id=order.id)
        db.add(ro)
    ro.commodity_id = commodity_id
    ro.quantity = D(body.quantity) if body.quantity is not None else None
    ro.interval_days = body.interval_days
    ro.status = "active"
    ro.next_run_at = recurring.next_run(body.interval_days)
    db.flush()
    audit.record(db, actor_id=user.id, action="recurring.set", object_type="recurring_order",
                 object_id=str(ro.id), new_values={"interval_days": body.interval_days})
    db.commit()
    return recurring.to_json(db, ro)


# --- AgriSetu Verified Lot Certificate ------------------------------------

# Attributes a physical field inspection can establish vs. those that need a lab.
_NOT_TESTED_NOTE = (
    "This certificate records what the field agent observed and measured on site. "
    "It does NOT test for pesticide residues, chemical adulteration, aflatoxins or "
    "microbial safety; those require accredited laboratory analysis. This is an "
    "KissanSetu verification, not a government or statutory certification."
)


@router.get("/{order_id}/certificate")
def verified_lot_certificate(order_id: int, user=Depends(get_current_user), db: Session = Depends(get_db)):
    """The AgriSetu Verified Lot Certificate shown to the buyer before payment.

    Transparently separates what was observed, what was measured, and what was
    NOT tested. Never implies statutory certification.
    """
    from app.models.catalog import Commodity, GradeSpec, Variety

    order = _get_order(order_id, db)
    _require_party(order, user)

    insp = db.scalar(
        select(Inspection)
        .where(Inspection.order_id == order.id,
               Inspection.outcome.in_([InspectionOutcome.PASS, InspectionOutcome.PASS_WITH_ADJUSTMENT]))
        .order_by(Inspection.id.desc())
    )
    if insp is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "No passed inspection yet; certificate not available")

    terms = order.accepted_terms or {}
    commodity = db.get(Commodity, terms.get("commodity_id")) if terms.get("commodity_id") else None
    variety = None
    grade = db.get(GradeSpec, terms.get("grade_spec_id")) if terms.get("grade_spec_id") else None
    lot = db.scalar(select(Lot).where(Lot.id.in_([l.lot_id for l in order.lines if l.lot_id]))) if order.lines else None

    checklist = insp.checklist or {}
    return {
        "certificate_id": f"ASVL-{order.public_id}",
        "order_public_id": order.public_id,
        "issued_for_buyer_id": order.buyer_id,
        "product": {
            "commodity": commodity.name if commodity else None,
            "commodity_te": commodity.name_te if commodity else None,
            "grade": grade.label if grade else None,
            "grade_attributes": grade.attributes if grade else None,
            "claim_status": terms.get("claim_status"),
        },
        "observed": {
            "outcome": insp.outcome,
            "checklist": checklist,
            "reason_codes": insp.reason_codes,
            "evidence_refs": (insp.evidence or {}).get("refs", []),
        },
        "measured": {
            "declared_qty": None if insp.declared_qty is None else str(insp.declared_qty),
            "gross_weight_kg": None if insp.gross_weight is None else str(insp.gross_weight),
            "tare_weight_kg": None if insp.tare_weight is None else str(insp.tare_weight),
            "net_qty_kg": None if insp.net_qty is None else str(insp.net_qty),
            "moisture_pct": checklist.get("moisture_pct"),
            "scale_ref": insp.scale_ref,
        },
        "lot": None if lot is None else {"public_id": lot.public_id, "seal_ref": lot.seal_ref},
        "inspected_by_agent_id": insp.agent_id,
        "inspected_at": insp.created_at.isoformat() if insp.created_at else None,
        "not_tested_note": _NOT_TESTED_NOTE,
    }


_PAID_STATES = (S.PAID, S.PACKING, S.READY_FOR_PICKUP, S.PICKED_UP, S.IN_TRANSIT,
                S.OUT_FOR_DELIVERY, S.DELIVERED_PENDING_ACCEPTANCE, S.COMPLETED, S.SETTLED)


def _invoice_filename(number: str) -> str:
    safe = number.replace("/", "-").replace(" ", "")
    return f"kissansetu-invoice-{safe}.pdf"


def _render_order_invoice(order: Order, db: Session, *, invoice_number: str) -> bytes:
    from app.models.catalog import Commodity
    from app.models.user import User
    from app.services.invoice_pdf import build_invoice_pdf

    from app.services.invoicing import tax_breakdown

    terms = order.accepted_terms or {}
    commodity = db.get(Commodity, terms.get("commodity_id")) if terms.get("commodity_id") else None
    buyer = db.get(User, order.buyer_id)
    seller = db.get(User, order.seller_id)
    return build_invoice_pdf(
        order=order,
        buyer_name=(buyer.name if buyer else None) or (buyer.phone if buyer else ""),
        seller_name=(seller.name if seller else None) or (seller.phone if seller else ""),
        commodity_name=commodity.name if commodity else "Produce",
        paid=order.status in _PAID_STATES,
        invoice_number=invoice_number,
        hsn_code=(commodity.hsn_code if commodity else None),
        tax_split=tax_breakdown(db, order),
    )


def _notify_invoice_ready(db: Session, order: Order, inv) -> None:
    """In-app + (gated) WhatsApp 'invoice ready' with download link.

    Best-effort on the messaging side: it must never break the payment that
    triggered it. object_type='invoice' keeps this off notify's WhatsApp text
    mirror, so the WhatsApp message here (a document link) isn't duplicated.
    """
    from app.core.config import settings
    from app.models.user import User
    from app.services import notify, whatsapp

    body = f"Invoice {inv.number} for order {order.public_id} - Rs. {order.buyer_total}"
    notify.send(db, user_id=order.buyer_id, title="Invoice ready", body=body,
                object_type="invoice", object_id=order.public_id)
    try:
        if not whatsapp.enabled():
            return
        buyer = db.get(User, order.buyer_id)
        phone = buyer.phone if buyer else None
        if not phone:
            return
        caption = f"{settings.brand_name}: invoice {inv.number} for order {order.public_id}."
        if settings.public_base_url:
            from app.core.security import issue_invoice_token
            token = issue_invoice_token(inv.number)
            link = f"{settings.public_base_url.rstrip('/')}/api/orders/invoice/{token}"
            whatsapp.send_document(phone, link, _invoice_filename(inv.number), caption)
        else:
            whatsapp.send_text(phone, caption)
    except Exception:
        pass


@router.get("/{order_id}/invoice.pdf")
def order_invoice_pdf(order_id: int, user=Depends(get_current_user), db: Session = Depends(get_db)):
    """A4 invoice / receipt PDF (KissanSetu, operated by Lanciere Technologies)."""
    from fastapi.responses import Response

    from app.services.invoicing import get_or_create_order_invoice

    order = _get_order(order_id, db)
    _require_party(order, user)
    if order.quote is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Invoice unavailable until the quote is confirmed")

    inv = get_or_create_order_invoice(db, order)
    db.commit()
    pdf = _render_order_invoice(order, db, invoice_number=inv.number)
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{_invoice_filename(inv.number)}"'})


@router.get("/invoice/{token}", include_in_schema=False)
def public_invoice_pdf(token: str, db: Session = Depends(get_db)):
    """Public, signed invoice download for WhatsApp delivery. No login — the
    short-lived token is bound to one invoice number and nothing else."""
    from fastapi.responses import Response

    from app.core.security import verify_invoice_token
    from app.models.finance import Invoice

    number = verify_invoice_token(token)
    if not number:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Link expired or invalid")
    inv = db.scalar(select(Invoice).where(Invoice.number == number))
    if inv is None or inv.order_id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invoice not found")
    order = _get_order(inv.order_id, db)
    pdf = _render_order_invoice(order, db, invoice_number=inv.number)
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{_invoice_filename(inv.number)}"'})


# --- Inspection assignment & buyer approval ------------------------------

class AssignInspection(BaseModel):
    agent_id: int


@router.post("/{order_id}/assign-inspection")
def assign_inspection(
    order_id: int,
    body: AssignInspection,
    user=Depends(require_roles(Role.FIELD_LEADER, Role.SUPERADMIN)),
    db: Session = Depends(get_db),
):
    from app.models.user import User

    order = _get_order(order_id, db)
    # Only a real field agent/leader/manager can receive an inspection job — a
    # mis-assignment to a buyer/transport user would strand the order.
    assignee = db.get(User, body.agent_id)
    if assignee is None or assignee.role not in (
        Role.FIELD_AGENT, Role.FIELD_LEADER, Role.FIELD_MANAGER
    ):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Assignee must be a field agent.")
    order.assigned_agent_id = body.agent_id
    _safe_transition(db, order, S.INSPECTION_ASSIGNED, actor_id=user.id,
                     reason_code="agent_assigned", note=f"agent={body.agent_id}")
    audit.record(db, actor_id=user.id, action="inspection.assign",
                 object_type="order", object_id=order.public_id,
                 new_values={"agent_id": body.agent_id})
    db.commit()
    return _order_json(order, db, user)


class ReassignBody(BaseModel):
    agent_id: int
    reason: str


@router.post("/{order_id}/reassign-inspection")
def reassign_inspection(
    order_id: int,
    body: ReassignBody,
    user=Depends(require_roles(Role.FIELD_LEADER, Role.SUPERADMIN)),
    db: Session = Depends(get_db),
):
    order = _get_order(order_id, db)
    if order.status not in (S.INSPECTION_ASSIGNED, S.INSPECTION_IN_PROGRESS, S.INSPECTION_HOLD):
        raise HTTPException(status.HTTP_409_CONFLICT, "Cannot reassign in this state")
    old = order.assigned_agent_id
    order.assigned_agent_id = body.agent_id
    audit.record(
        db,
        actor_id=user.id,
        action="inspection.reassign",
        object_type="order",
        object_id=order.public_id,
        reason=body.reason,
        old_values={"agent_id": old},
        new_values={"agent_id": body.agent_id},
    )
    db.commit()
    return _order_json(order, db, user)


class ApproveBody(BaseModel):
    accepted_quantity: float | None = None


@router.post("/{order_id}/buyer-approve")
def buyer_approve(
    order_id: int,
    body: ApproveBody | None = Body(default=None),
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    order = _get_order(order_id, db)
    _require_party(order, user, buyer=True)
    if order.status != S.BUYER_APPROVAL_PENDING:
        raise HTTPException(status.HTTP_409_CONFLICT, "Order not awaiting buyer approval")
    terms = dict(order.accepted_terms or {})
    if terms.get("adjustment_pending"):
        proposed = D(terms.get("proposed_quantity") or terms["quantity"])
        accepted = D(body.accepted_quantity) if body and body.accepted_quantity is not None else proposed
        original = D(terms["quantity"])
        # Update reserved stock to the accepted net quantity (never overwrite history: keep original).
        delta = original - accepted
        for line in order.lines:
            if line.listing_id:
                listing = db.get(Listing, line.listing_id, with_for_update=True)
                if listing and delta != D(0):
                    listing.reserved_qty = max(D("0"), D(listing.reserved_qty) - delta)
            line.accepted_quantity = accepted
            line.quantity = accepted
        terms["original_quantity"] = str(original)
        terms["quantity"] = str(accepted)
        terms["adjustment_pending"] = False
        terms["adjustment_accepted"] = True
        order.accepted_terms = terms
    _safe_transition(db, order, S.CONFIRMED, actor_id=user.id, reason_code="buyer_approved")
    db.commit()
    return _order_json(order, db, user)


# --- Confirmation (snapshot quote) ---------------------------------------

class ConfirmBody(BaseModel):
    # Omit route_km (or send null) to let the server compute it from mandal
    # coordinates. An explicit value is treated as a manual override.
    route_km: float | None = None
    # How the buyer intends to pay: "online" (prepaid via provider/mock) or
    # "cod" (cash collected at the door, captured as a receivable until then).
    payment_method: str = "online"
    # Delivery destination. Prefer address_id (one of the buyer's saved
    # addresses, which also carries the street line for the courier); to_mandal_id
    # is the lower-level fallback when the buyer has no saved address.
    address_id: int | None = None
    to_mandal_id: int | None = None
    # Exact delivery point dropped on the map (optional). If given without a saved
    # address/mandal, the nearest mandal is resolved from it.
    delivery_lat: float | None = None
    delivery_lng: float | None = None


def _resolve_destination(db: Session, order: Order, *, address_id=None, to_mandal_id=None,
                         delivery_lat=None, delivery_lng=None, fallback_mandal_id=None) -> dict:
    """Resolve a delivery destination into accepted_terms fields.

    Priority: a chosen saved address (also carries the street line) → an explicit
    mandal → a dropped map pin (nearest serviceable mandal) → whatever is already
    on the order → the produce's own mandal. Shared by confirm-quote and the
    re-delivery flow so an address correction routes the courier the same way.
    """
    terms = order.accepted_terms or {}
    label = terms.get("delivery_label")
    address_line = terms.get("delivery_address_line")
    chosen = to_mandal_id
    if address_id is not None:
        from app.models.account import SavedAddress
        addr = db.get(SavedAddress, address_id)
        if addr is None or addr.user_id != order.buyer_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Saved address not found")
        chosen = addr.mandal_id
        label = addr.label
        address_line = addr.address_line
    if chosen is None and delivery_lat is not None and delivery_lng is not None:
        from app.api.locations import _haversine_km
        from app.models.location import Mandal as _M
        cand = [m for m in db.scalars(select(_M)) if m.latitude is not None and m.longitude is not None]
        if cand:
            cand.sort(key=lambda m: _haversine_km(delivery_lat, delivery_lng,
                                                  float(m.latitude), float(m.longitude)))
            serviceable = [m for m in cand if m.serviceable]
            chosen = (serviceable or cand)[0].id
    to_mandal = chosen or terms.get("destination_mandal_id") or fallback_mandal_id or terms.get("mandal_id")
    return {
        "destination_mandal_id": to_mandal,
        "delivery_label": label,
        "delivery_address_line": address_line,
        "delivery_lat": delivery_lat if delivery_lat is not None else terms.get("delivery_lat"),
        "delivery_lng": delivery_lng if delivery_lng is not None else terms.get("delivery_lng"),
    }


@router.post("/{order_id}/confirm-quote")
def confirm_quote(
    order_id: int,
    body: ConfirmBody,
    idempotency_key: str | None = Header(default=None),
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Lock the server-computed quote onto a CONFIRMED order and move to PAYMENT_PENDING.

    An unpaid PAYMENT_PENDING order may be re-quoted (re-run) to change the payment
    method or delivery before paying — e.g. to fall back to online/COD after a
    credit confirmation was declined, so a credit order is never stranded. Once a
    payment is captured the quote is immutable and returned as-is."""
    from app.api.pricing import active_rule_for, order_pricing_context
    from app.services import distance
    from app.services.pricing_engine import QuoteInput, compute

    order = _get_order(order_id, db)
    _require_party(order, user, buyer=True)
    if order.status not in (S.CONFIRMED, S.PAYMENT_PENDING):
        raise HTTPException(status.HTTP_409_CONFLICT, "Order is not awaiting a quote")
    # A locked quote is normally returned as-is (idempotent). But an unpaid
    # PAYMENT_PENDING order may re-quote (switch payment method / address) — only
    # once no payment has been captured; after that the quote is frozen.
    if order.quote is not None:
        if db.scalar(select(Payment).where(Payment.order_id == order.id)) is not None:
            return _order_json(order, db, user)  # a payment exists — immutable
        # else fall through and recompute with the new terms/method below

    terms = order.accepted_terms
    product_value = D(terms["price_per_unit"]) * D(terms["quantity"])
    mandal_id, handling_class = order_pricing_context(db, order)

    rule = active_rule_for(db, mandal_id=mandal_id, handling_class=handling_class)
    if not rule:
        raise HTTPException(status.HTTP_409_CONFLICT, "No published pricing rule applies")

    # Delivery destination, in priority order: a chosen saved address, then an
    # explicit mandal, then a map pin, then whatever was already on the order.
    dest = _resolve_destination(
        db, order, address_id=body.address_id, to_mandal_id=body.to_mandal_id,
        delivery_lat=body.delivery_lat, delivery_lng=body.delivery_lng, fallback_mandal_id=mandal_id,
    )
    to_mandal_id = dest["destination_mandal_id"]

    # Resolve the billable distance server-side: origin = the produce's mandal,
    # destination = the buyer's delivery mandal.
    route = distance.route_km_between(db, mandal_id, to_mandal_id, override=body.route_km)

    # Persist the resolved delivery destination onto the order so the courier and
    # the tracking timeline route to the right door.
    order.accepted_terms = {**terms, **dest}

    # Shelf (hub-model) orders carry no per-order inspection fee — the goods were
    # weighed, graded and verified once at intake, not inspected per order.
    from app.services.shelf_orders import is_shelf_order
    from app.services.pricing_engine import billable_kg_for
    quote = compute(rule, QuoteInput(
        product_value=product_value, billable_kg=billable_kg_for(terms.get("unit"), terms["quantity"]),
        route_km=route.route_km, commission_discount_pct=D(0),
        include_inspection=not is_shelf_order(order),
    ))
    qjson = quote.to_json()
    qjson["route_km_source"] = route.source
    qjson["payment_method"] = (
        body.payment_method if body.payment_method in ("cod", "credit") else "online"
    )
    order.quote = qjson
    order.pricing_rule_version = rule.version
    order.buyer_total = money(quote.buyer_total)
    order.seller_payable = money(quote.seller_payable)
    # Credit (pay-later) is business-only and gated on an available line, checked
    # here so the order never locks into a method the buyer can't complete.
    if qjson["payment_method"] == "credit":
        from app.services import credit as _credit
        if user.role != Role.BUYER_BUSINESS:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Trade credit is for business buyers only.")
        ok, reason = _credit.can_charge(db, order.buyer_id, order.buyer_total)
        if not ok:
            raise HTTPException(status.HTTP_409_CONFLICT, _CREDIT_REASON.get(reason, "Credit not available."))
    # Move to PAYMENT_PENDING on the first lock; a re-quote of an already-pending
    # order just updates the quote in place (no same-state transition).
    if order.status == S.CONFIRMED:
        _safe_transition(db, order, S.PAYMENT_PENDING, actor_id=user.id, reason_code="quote_locked")
    db.commit()
    return _order_json(order, db, user)


# --- Payment capture (shared by mock /pay and the provider webhook) -------

def capture_order_payment(db: Session, order: Order, *, idempotency_key: str,
                          provider: str = "mock", provider_ref: str | None = None,
                          actor_id: int | None = None,
                          cash_account: str = "cash_clearing",
                          payment_status: str = "paid",
                          due_at=None) -> bool:
    """Idempotently capture an order's payment and post the full ledger.

    Returns True if a capture was performed, False on idempotent replay. Does NOT
    commit — the caller commits. The same path backs the mock /pay endpoint and a
    real/sandbox provider webhook, so swapping the provider is isolated.

    For cash-on-delivery the money is not in hand yet: the caller passes
    cash_account="cod_receivable" (an asset — the buyer owes us) and
    payment_status="pending_collection"; the receivable is cleared to cash at
    proof-of-delivery. The seller/platform/transport credit legs are identical,
    so the rest of the flow and settlement are unchanged.
    """
    existing = db.scalar(select(Payment).where(Payment.idempotency_key == idempotency_key))
    if existing:
        return False
    if order.status != S.PAYMENT_PENDING:
        raise HTTPException(status.HTTP_409_CONFLICT, "Order not awaiting payment")
    if order.quote is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "No locked quote to pay")

    q = order.quote
    buyer_total = money(order.buyer_total)
    txn = f"pay:{order.public_id}"
    debit_memo = {
        "cod_receivable": "COD receivable (collect on delivery)",
        "credit_receivable": "credit receivable (buyer pays on terms)",
    }.get(cash_account, "buyer payment captured")
    from app.services.shelf_orders import is_shelf_order

    if is_shelf_order(order):
        # Hub model: the platform owns the goods (bought from the farmer at
        # intake), so the product value is platform sales revenue, not a seller
        # payable, and there is no per-order inspection fee (verified at intake).
        # The COGS is relieved from godown_inventory at settlement.
        legs = [
            Leg(cash_account, LedgerDirection.DEBIT, buyer_total, debit_memo),
            Leg("platform_sales_revenue", LedgerDirection.CREDIT,
                money(q["net_product_value"]), "shelf sale proceeds (platform-owned)"),
            Leg("transport_payable", LedgerDirection.CREDIT, money(q["transport_charge"]), "transport"),
            Leg("packing_revenue", LedgerDirection.CREDIT, money(q["packing_fee"]), "packing"),
            Leg("tax_payable", LedgerDirection.CREDIT, money(q["tax"]), "tax"),
        ]
        if q.get("service_fee_payer") == "buyer":
            legs.append(Leg("platform_revenue", LedgerDirection.CREDIT,
                            money(q["service_fee"]), "service fee"))
    else:
        platform_rev = money(q["service_fee"]) + money(q.get("seller_commission", "0"))
        legs = [
            Leg(cash_account, LedgerDirection.DEBIT, buyer_total, debit_memo),
            Leg("seller_payable", LedgerDirection.CREDIT, money(order.seller_payable), "seller proceeds"),
            Leg("platform_revenue", LedgerDirection.CREDIT, platform_rev, "service fee + commission"),
            Leg("transport_payable", LedgerDirection.CREDIT, money(q["transport_charge"]), "transport"),
            Leg("agent_fee_payable", LedgerDirection.CREDIT, money(q["inspection_fee"]), "inspection"),
            Leg("packing_revenue", LedgerDirection.CREDIT, money(q["packing_fee"]), "packing"),
            Leg("tax_payable", LedgerDirection.CREDIT, money(q["tax"]), "tax"),
        ]
    legs = [l for l in legs if money(l.amount) != money(0)]
    ledger.post(db, txn_group=txn, legs=legs, order_id=order.id, currency=q["currency"])
    db.add(Payment(
        order_id=order.id, provider=provider, provider_ref=provider_ref or txn,
        idempotency_key=idempotency_key, amount=buyer_total, currency=q["currency"],
        status=payment_status, due_at=due_at,
    ))
    _safe_transition(db, order, S.PAID, actor_id=actor_id, reason_code="payment_captured")
    audit.record(db, actor_id=actor_id, action="order.pay", object_type="order",
                 object_id=order.public_id, new_values={"amount": str(buyer_total), "provider": provider})
    # Finalise the invoice (assign its permanent KS/LAN number) and let the buyer
    # know in-app + on WhatsApp (gated: a no-op until WhatsApp is configured).
    from app.services.invoicing import get_or_create_order_invoice
    inv = get_or_create_order_invoice(db, order)
    _notify_invoice_ready(db, order, inv)
    return True


@router.post("/{order_id}/cod-confirm")
def cod_confirm(
    order_id: int,
    idempotency_key: str | None = Header(default=None),
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Confirm a cash-on-delivery order.

    The buyer commits to pay cash at the door; we book the amount as a receivable
    (not cash) and move the order to PAID so inspection/packing/delivery proceed.
    The cash is collected — and the receivable cleared — at proof-of-delivery.
    """
    order = _get_order(order_id, db)
    _require_party(order, user, buyer=True)
    if (order.quote or {}).get("payment_method") != "cod":
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "This order is not set to cash on delivery. Choose COD at checkout.")
    idem = idempotency_key or f"cod:{order.public_id}"
    capture_order_payment(db, order, idempotency_key=idem, provider="cod",
                          cash_account="cod_receivable", payment_status="pending_collection",
                          actor_id=user.id)
    db.commit()
    return _order_json(order, db, user)


@router.post("/{order_id}/credit-confirm")
def credit_confirm(
    order_id: int,
    idempotency_key: str | None = Header(default=None),
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Place a credit (pay-later) order: book the amount as a credit receivable
    (the buyer owes us), set a due date from the buyer's net term, and move the
    order to PAID so inspection/packing/delivery proceed. The receivable clears
    when the buyer settles (``/credit-settle``). Business buyers only, gated on an
    active line with available headroom and nothing overdue."""
    from app.services import credit

    order = _get_order(order_id, db)
    _require_party(order, user, buyer=True)
    if (order.quote or {}).get("payment_method") != "credit":
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "This order is not set to trade credit. Choose 'On credit' at checkout.")
    if user.role != Role.BUYER_BUSINESS:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Trade credit is for business buyers only.")
    ok, reason = credit.can_charge(db, order.buyer_id, order.buyer_total)
    if not ok:
        raise HTTPException(status.HTTP_409_CONFLICT, _CREDIT_REASON.get(reason, "Credit not available."))
    line = credit.get_line(db, order.buyer_id)
    idem = idempotency_key or f"credit:{order.public_id}"
    capture_order_payment(db, order, idempotency_key=idem, provider="credit",
                          cash_account="credit_receivable", payment_status="pending_collection",
                          actor_id=user.id, due_at=credit.due_date(line))
    db.commit()
    return _order_json(order, db, user)


@router.post("/{order_id}/credit-settle")
def credit_settle(
    order_id: int,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Settle an order's outstanding credit receivable (the buyer has paid us).

    The buyer themselves, or finance staff recording an offline settlement, may
    call this. Posts the cash-in / receivable-down ledger move and marks the
    credit invoice paid. Idempotent — a second call on a settled order is a 409."""
    from app.services import credit

    order = _get_order(order_id, db)
    staff = user.role in (Role.SUPERADMIN, Role.FIELD_MANAGER)
    if not staff and user.id != order.buyer_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not permitted for this order")
    if not credit.settle_order(db, order, actor_id=user.id):
        raise HTTPException(status.HTTP_409_CONFLICT, "No outstanding credit on this order.")
    audit.record(db, actor_id=user.id, action="credit.settle", object_type="order",
                 object_id=order.public_id, new_values={"amount": str(order.buyer_total)})
    db.commit()
    return _order_json(order, db, user)


def _collect_cod(db: Session, order: Order) -> None:
    """Clear a cash-on-delivery receivable to cash once goods are delivered.

    Idempotent: only an uncollected COD payment is affected, so it is safe to
    call from either delivery path (the 'delivered' shipment event or an explicit
    proof-of-delivery).
    """
    if (order.quote or {}).get("payment_method") != "cod":
        return
    cod_pay = db.scalar(select(Payment).where(
        Payment.order_id == order.id, Payment.provider == "cod",
        Payment.status == "pending_collection"))
    if not cod_pay:
        return
    ledger.post(
        db, txn_group=f"cod-collect:{order.public_id}",
        legs=[
            Leg("cash_clearing", LedgerDirection.DEBIT, money(cod_pay.amount), "COD cash collected"),
            Leg("cod_receivable", LedgerDirection.CREDIT, money(cod_pay.amount), "clear COD receivable"),
        ],
        order_id=order.id, currency=(order.quote or {}).get("currency", "INR"),
    )
    cod_pay.status = "paid"


@router.post("/{order_id}/pay")
def pay(
    order_id: int,
    idempotency_key: str | None = Header(default=None),
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Mock payment capture (in-app). Posts the full double-entry ledger.

    Fail-closed: accepted ONLY when mock payments are allowed (dev_mode, or an
    explicit ALLOW_MOCK_PAYMENTS staging opt-in). In production — regardless of
    PAYMENT_PROVIDER, including the default "mock" — this is refused, so a buyer
    can never mark an order paid for free; payment must flow through the provider
    checkout + signed webhook (or COD).
    """
    from app.core.config import settings
    if not settings.mock_payments_allowed:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "In-app pay is disabled — complete payment through the checkout.",
        )
    order = _get_order(order_id, db)
    _require_party(order, user, buyer=True)
    pm = (order.quote or {}).get("payment_method")
    if pm == "cod":
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "This is a cash-on-delivery order — confirm it with COD, not online pay.")
    if pm == "credit":
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "This is a credit (pay-later) order — confirm it on credit, not online pay.")
    idem = idempotency_key or gen_idem()
    capture_order_payment(db, order, idempotency_key=idem, provider="mock", actor_id=user.id)
    db.commit()
    return _order_json(order, db, user)


# --- Packing -> lot + package --------------------------------------------

class PackingComplete(BaseModel):
    packing_video: str | None = None  # object key of the ≤2-min packing clip


@router.post("/{order_id}/packing-complete")
def packing_complete(
    order_id: int,
    body: PackingComplete | None = None,
    user=Depends(require_roles(Role.FIELD_AGENT, Role.FIELD_LEADER, Role.SUPERADMIN)),
    db: Session = Depends(get_db),
):
    order = _get_order(order_id, db)
    if order.status != S.PAID:
        raise HTTPException(status.HTTP_409_CONFLICT, "Order not paid")
    if body and body.packing_video:
        order.packing_video = body.packing_video
    terms = order.accepted_terms
    line = order.lines[0] if order.lines else None
    listing = db.get(Listing, line.listing_id) if line and line.listing_id else None

    commodity_id = (listing.commodity_id if listing else None) or terms.get("commodity_id")
    lot = Lot(
        public_id=gen_lot(),
        source_listing_id=listing.id if listing else None,
        seller_id=order.seller_id,
        commodity_id=commodity_id,
        quantity=D(terms["quantity"]),
        grade_spec_id=terms.get("grade_spec_id"),
        seal_ref=gen_lot(),
        status="packed",
    )
    db.add(lot)
    db.flush()
    pkg = Package(
        lot_id=lot.id,
        qr_code=lot.public_id,
        net_weight=D(terms["quantity"]),
        package_count=1,
        label_data={"order": order.public_id, "grade": terms.get("grade_spec_id")},
        packing_status="packed",
    )
    db.add(pkg)
    if line:
        line.lot_id = lot.id
        line.allocation_status = "packed"
    _safe_transition(db, order, S.PACKING, actor_id=user.id, reason_code="packing_started")
    _safe_transition(db, order, S.READY_FOR_PICKUP, actor_id=user.id, reason_code="lot_sealed")
    db.commit()
    return {"order": _order_json(order, db, user), "lot_id": lot.public_id, "qr": pkg.qr_code}


# --- Courier assignment + tracking ---------------------------------------

class AssignCourier(BaseModel):
    courier_id: int
    vehicle_class: str | None = None


class AutoAssignCourier(BaseModel):
    vehicle_class: str | None = None


def _can_assign_courier(user, order) -> bool:
    staff = user.role in (Role.FIELD_LEADER, Role.FIELD_MANAGER, Role.SUPERADMIN, Role.TRANSPORT)
    return staff or user.id == order.buyer_id


def _apply_courier(db: Session, order, carrier, vehicle_class, actor_id, *, auto: bool):
    """Upsert the order's shipment and pin it to `carrier` (no commit).

    Shared by manual assign and auto-assign so both take exactly the same code
    path (shipment creation, name snapshot, audit)."""
    if not carrier or not carrier.active:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Carrier not available")
    if carrier.kyc_status != "verified":
        raise HTTPException(status.HTTP_409_CONFLICT, "Carrier KYC not verified")
    shipment = db.scalar(select(Shipment).where(Shipment.order_id == order.id))
    if shipment is None:
        shipment = Shipment(public_id=gen_shipment(), order_id=order.id, status="assigned")
        db.add(shipment)
        db.flush()
    shipment.courier_id = carrier.id
    shipment.courier_name = carrier.name
    if vehicle_class:
        shipment.vehicle_class = vehicle_class
    audit.record(db, actor_id=actor_id,
                 action="shipment.auto_assign_courier" if auto else "shipment.assign_courier",
                 object_type="order", object_id=order.public_id,
                 new_values={"courier": carrier.code, "auto": auto})
    return shipment


@router.post("/{order_id}/assign-courier")
def assign_courier(
    order_id: int,
    body: AssignCourier,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Assign a tied-up transport courier to the order's shipment.

    Logistics are buyer-paid, so the buyer may choose the courier for their own
    order; staff and transport operators can also assign.
    """
    from app.models.carrier import Carrier

    order = _get_order(order_id, db)
    if not _can_assign_courier(user, order):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the buyer or staff can assign a courier")
    carrier = db.get(Carrier, body.courier_id)
    shipment = _apply_courier(db, order, carrier, body.vehicle_class, user.id, auto=False)
    db.commit()
    return {"order": _order_json(order, db, user), "shipment_id": shipment.public_id,
            "courier": carrier.name}


@router.post("/{order_id}/auto-assign-courier")
def auto_assign_courier(
    order_id: int,
    body: AutoAssignCourier,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Pick the best eligible tied-up carrier for this order automatically and
    assign it. Chooses by serviceability + vehicle class, ranked by rating then
    lightest current load. Returns the chosen carrier and the alternatives
    considered (so ops can see why), or 409 when no carrier qualifies."""
    from app.services import dispatch

    order = _get_order(order_id, db)
    if not _can_assign_courier(user, order):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the buyer or staff can assign a courier")
    ranked = dispatch.suggest(db, order, body.vehicle_class)
    chosen = next((r for r in ranked if r["eligible"]), None)
    if not chosen:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "No eligible carrier for this route. Onboard/verify a carrier that serves the destination.")
    from app.models.carrier import Carrier
    carrier = db.get(Carrier, chosen["carrier_id"])
    shipment = _apply_courier(db, order, carrier, body.vehicle_class, user.id, auto=True)
    db.commit()
    return {"order": _order_json(order, db, user), "shipment_id": shipment.public_id,
            "courier": carrier.name, "chosen": chosen,
            "alternatives": [r for r in ranked if r["carrier_id"] != chosen["carrier_id"]][:5]}


# The buyer-facing delivery journey (shipment-centric milestones).
_TRACK_STEPS = [
    ("packed", "Packed & sealed"),
    ("picked_up", "Picked up"),
    ("in_transit", "In transit"),
    ("out_for_delivery", "Out for delivery"),
    ("delivered", "Delivered"),
]


def _estimate_eta(order: Order, picked_at, packed_at):
    """Rough ETA from the quote's route distance. Returns (iso, basis) or (None, None)."""
    q = order.quote or {}
    raw = (q.get("breakdown") or {}).get("route_km", q.get("route_km"))
    try:
        dist = float(raw) if raw is not None else None
    except (TypeError, ValueError):
        dist = None
    if dist is None:
        return None, None
    from datetime import timedelta
    # ~40 km/h effective on rural routes + a 1h handling buffer, min 2h.
    hours = max(2.0, dist / 40.0 + 1.0)
    base = picked_at or packed_at
    if base is None:
        return None, "pending_pickup"
    return (base + timedelta(hours=hours)).isoformat(), "estimated"


@router.get("/{order_id}/tracking")
def tracking(order_id: int, user=Depends(get_current_user), db: Session = Depends(get_db)):
    """Live delivery timeline (milestones, ETA, courier, delivery code) for the
    buyer, seller and staff."""
    from app.models.location import Mandal

    order = _get_order(order_id, db)
    _require_party(order, user, transport=True)
    shipment = db.scalar(select(Shipment).where(Shipment.order_id == order.id))

    ship_at: dict[str, object] = {}
    events = []
    if shipment is not None:
        for e in db.scalars(
            select(ShipmentEvent).where(ShipmentEvent.shipment_id == shipment.id).order_by(ShipmentEvent.at)
        ):
            ship_at.setdefault(e.event, e.at)
            events.append({"event": e.event, "at": e.at.isoformat(), "evidence_ref": e.evidence_ref})

    # "packed" / terminal times come from the order's own status log.
    order_at: dict[str, object] = {}
    for ev in order.status_events:
        order_at[ev.to_status] = ev.at
    packed_at = order_at.get(S.READY_FOR_PICKUP)
    delivered_at = ship_at.get("delivered") or order_at.get(S.DELIVERED_PENDING_ACCEPTANCE)

    at_for = {
        "packed": packed_at,
        "picked_up": ship_at.get("picked_up"),
        "in_transit": ship_at.get("in_transit"),
        "out_for_delivery": ship_at.get("out_for_delivery"),
        "delivered": delivered_at,
    }
    steps = []
    current_set = False
    accepted = order.status in (S.COMPLETED, S.SETTLED)
    for key, label in _TRACK_STEPS:
        when = at_for.get(key)
        done = when is not None
        step = {"key": key, "label": label, "done": done,
                "at": when.isoformat() if done else None, "current": False}
        if not done and not current_set and not accepted:
            step["current"] = True
            current_set = True
        steps.append(step)

    eta, eta_basis = _estimate_eta(order, ship_at.get("picked_up"), packed_at)
    if delivered_at is not None:
        eta, eta_basis = delivered_at.isoformat(), "delivered"

    # Pickup + delivery places (from the accepted-terms snapshot) and a maps
    # navigation link for the courier — door-to-door routing.
    terms = order.accepted_terms or {}

    def _place(mandal_id):
        m = db.get(Mandal, mandal_id) if mandal_id else None
        if not m:
            return None, None
        coord = None
        if m.latitude is not None and m.longitude is not None:
            coord = {"lat": float(m.latitude), "lng": float(m.longitude)}
        return m.name, coord

    # Pickup/drop mandals, with fallbacks so the map works even for orders that
    # didn't capture a destination at checkout (demo + barcode-scan orders):
    #   pickup  = terms.mandal_id -> seller's farm mandal -> the listing's mandal
    #   drop    = terms.destination_mandal_id -> buyer's saved-address mandal -> pickup
    from app.models.account import SavedAddress
    from app.models.user import FarmerProfile

    from_mandal_id = terms.get("mandal_id")
    if not from_mandal_id:
        fp = db.scalar(select(FarmerProfile).where(FarmerProfile.user_id == order.seller_id))
        from_mandal_id = fp.mandal_id if fp else None
    if not from_mandal_id and order.lines:
        line0 = order.lines[0]
        listing0 = db.get(Listing, line0.listing_id) if line0.listing_id else None
        from_mandal_id = listing0.mandal_id if listing0 else None

    to_mandal_id = terms.get("destination_mandal_id")
    if not to_mandal_id:
        addr = db.scalar(
            select(SavedAddress).where(SavedAddress.user_id == order.buyer_id)
            .order_by(SavedAddress.is_default.desc(), SavedAddress.id)
        )
        to_mandal_id = addr.mandal_id if addr else None
    if not to_mandal_id:
        to_mandal_id = from_mandal_id

    from_place, from_coord = _place(from_mandal_id)
    to_place, to_coord = _place(to_mandal_id)
    nav_url = None
    if from_coord and to_coord:
        nav_url = ("https://www.google.com/maps/dir/?api=1"
                   f"&origin={from_coord['lat']},{from_coord['lng']}"
                   f"&destination={to_coord['lat']},{to_coord['lng']}&travelmode=driving")

    out = {
        "order_public_id": order.public_id,
        "order_status": order.status,
        "shipment": None if shipment is None else {
            "public_id": shipment.public_id,
            "status": shipment.status,
            "courier_name": shipment.courier_name,
            "vehicle_class": shipment.vehicle_class,
        },
        "steps": steps,
        "events": events,
        "from_place": from_place,
        "to_place": to_place,
        "to_label": terms.get("delivery_label"),
        "to_address_line": terms.get("delivery_address_line"),
        "from_coord": from_coord,
        "to_coord": to_coord,
        "nav_url": nav_url,
        "eta": eta,
        "eta_basis": eta_basis,
    }
    # Courier live position (if the courier app has been sharing it) + straight-line
    # distance to the destination, for the buyer's live map.
    if shipment is not None and shipment.last_lat is not None and shipment.last_lng is not None \
            and delivered_at is None:
        clat, clng = float(shipment.last_lat), float(shipment.last_lng)
        loc = {"lat": clat, "lng": clng,
               "at": shipment.last_location_at.isoformat() if shipment.last_location_at else None}
        if to_coord:
            from app.core.config import settings
            from app.services.distance import haversine_km
            d = round(haversine_km(clat, clng, to_coord["lat"], to_coord["lng"]), 1)
            loc["distance_km"] = d
            # Live ETA from distance-to-door at the assumed last-mile speed.
            spd = settings.courier_speed_kmph or 25.0
            loc["eta_minutes"] = max(1, round(d / spd * 60)) if d > 0 else 0
        out["courier_location"] = loc

    # Delivery code: the buyer shows it to the courier at handoff. Only the
    # buyer/staff ever see it, and only once the courier is out for delivery.
    pod = (shipment.proof_of_delivery or {}) if shipment else {}
    staff = user.role in (Role.SUPERADMIN, Role.FIELD_MANAGER, Role.FIELD_LEADER, Role.TRANSPORT)
    if pod.get("otp") and (staff or user.id == order.buyer_id) and not pod.get("otp_ok"):
        out["delivery_code"] = pod["otp"]
    if delivered_at is not None:
        out["proof"] = {
            "otp_ok": bool(pod.get("otp_ok")),
            "has_photo": bool(pod.get("photo_ref")),
            "has_signature": bool(pod.get("signature_ref")),
            "recipient_note": pod.get("recipient_note"),
        }
    return out
# --- Shipment milestones --------------------------------------------------

_SHIP_FLOW = {
    "picked_up": S.PICKED_UP,
    "in_transit": S.IN_TRANSIT,
    "out_for_delivery": S.OUT_FOR_DELIVERY,
    "delivered": S.DELIVERED_PENDING_ACCEPTANCE,
    # A failed attempt no longer opens a dispute: the goods go back to the
    # warehouse and wait for the buyer to reschedule or pick up.
    "failed_delivery": S.DELIVERY_FAILED,
}


@router.get("/{order_id}/location-history")
def location_history(order_id: int, limit: int = 500, user=Depends(get_current_user),
                     db: Session = Depends(get_db)):
    """The courier's persisted GPS breadcrumb trail for this order (oldest→newest),
    for replaying the delivery route or checking a 'never arrived' dispute. Visible
    to the order's buyer/seller, the assigned courier, and staff."""
    order = _get_order(order_id, db)
    _require_party(order, user, transport=True)
    shipment = db.scalar(select(Shipment).where(Shipment.order_id == order.id))
    if shipment is None:
        return {"order_id": order.id, "public_id": order.public_id, "points": []}
    limit = max(1, min(limit, 2000))
    rows = list(db.scalars(
        select(ShipmentLocation).where(ShipmentLocation.shipment_id == shipment.id)
        .order_by(ShipmentLocation.id.desc()).limit(limit)))
    rows.reverse()  # return oldest→newest for a drawable path
    return {
        "order_id": order.id,
        "public_id": order.public_id,
        "points": [{"lat": float(p.lat), "lng": float(p.lng),
                    "at": p.at.isoformat() if p.at else None} for p in rows],
    }


class ShipEvent(BaseModel):
    event: str
    evidence_ref: str | None = None


@router.post("/{order_id}/shipment/event")
def shipment_event(
    order_id: int,
    body: ShipEvent,
    user=Depends(require_roles(Role.TRANSPORT, Role.FIELD_LEADER, Role.SUPERADMIN)),
    db: Session = Depends(get_db),
):
    order = _get_order(order_id, db)
    to = _SHIP_FLOW.get(body.event)
    if not to:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Unknown shipment event")

    shipment = db.scalar(select(Shipment).where(Shipment.order_id == order.id))
    if shipment is None:
        shipment = Shipment(public_id=gen_shipment(), order_id=order.id,
                            carrier_id=user.id, status="created")
        db.add(shipment)
        db.flush()
    # A delivery belongs to the first courier who takes it. Another courier must
    # not be able to work (or hijack) someone else's in-flight shipment; staff
    # (leader/superadmin) may still step in.
    if (shipment.carrier_id is not None and shipment.carrier_id != user.id
            and user.role == Role.TRANSPORT):
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "This delivery is already assigned to another courier.")
    # The transport partner who works the milestones is the delivery-payout payee.
    if shipment.carrier_id is None and user.role == Role.TRANSPORT:
        shipment.carrier_id = user.id
    shipment.status = body.event
    if body.event == "out_for_delivery":
        import secrets as _secrets
        otp = f"{_secrets.randbelow(1_000_000):06d}"
        shipment.proof_of_delivery = {**(shipment.proof_of_delivery or {}), "otp": otp, "otp_issued": True}
    db.add(ShipmentEvent(shipment_id=shipment.id, event=body.event, actor_id=user.id,
                         evidence_ref=body.evidence_ref, at=utcnow()))
    _safe_transition(db, order, to, actor_id=user.id, reason_code=f"ship_{body.event}")
    # A plain 'delivered' milestone (no explicit proof-of-delivery) still collects
    # the cash for a cash-on-delivery order.
    if to == S.DELIVERED_PENDING_ACCEPTANCE:
        _collect_cod(db, order)
    db.commit()
    return {"order": _order_json(order, db, user), "shipment_id": shipment.public_id}


class ProofBody(BaseModel):
    otp: str | None = None
    signature_ref: str | None = None
    photo_ref: str | None = None
    recipient_note: str | None = None


@router.post("/{order_id}/shipment/proof-of-delivery")
def proof_of_delivery(
    order_id: int,
    body: ProofBody,
    user=Depends(require_roles(Role.TRANSPORT, Role.FIELD_LEADER, Role.SUPERADMIN, Role.FIELD_AGENT)),
    db: Session = Depends(get_db),
):
    order = _get_order(order_id, db)
    shipment = db.scalar(select(Shipment).where(Shipment.order_id == order.id))
    if not shipment:
        raise HTTPException(status.HTTP_409_CONFLICT, "No shipment yet")
    if (shipment.carrier_id is not None and shipment.carrier_id != user.id
            and user.role == Role.TRANSPORT):
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "This delivery is already assigned to another courier.")
    expected = (shipment.proof_of_delivery or {}).get("otp")
    if expected and body.otp and body.otp != expected:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid delivery OTP")
    shipment.proof_of_delivery = {
        **(shipment.proof_of_delivery or {}),
        "otp_ok": bool(expected and body.otp == expected),
        "signature_ref": body.signature_ref,
        "photo_ref": body.photo_ref,
        "recipient_note": body.recipient_note,
        "captured_by": user.id,
    }
    if order.status == S.OUT_FOR_DELIVERY:
        _safe_transition(db, order, S.DELIVERED_PENDING_ACCEPTANCE, actor_id=user.id, reason_code="pod")

    # Cash-on-delivery: the cash is now collected at the door.
    _collect_cod(db, order)
    db.commit()
    return {"order": _order_json(order, db, user), "proof": shipment.proof_of_delivery}


# --- Failed delivery -> warehouse hold -> reschedule / pickup ------------

class RedeliverBody(BaseModel):
    # Optional corrected delivery destination (the usual reason a delivery failed).
    address_id: int | None = None
    to_mandal_id: int | None = None
    delivery_lat: float | None = None
    delivery_lng: float | None = None


@router.post("/{order_id}/redeliver")
def redeliver(
    order_id: int,
    body: RedeliverBody,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Reschedule a failed delivery held at the warehouse.

    The buyer (or ops/transport) optionally corrects the delivery address, then
    the order goes back out for delivery. The locked quote is kept as-is — a
    re-attempt to a corrected nearby address is not re-priced (Zepto/Swiggi-style
    goodwill re-delivery).
    """
    order = _get_order(order_id, db)
    staff = user.role in (Role.FIELD_LEADER, Role.FIELD_MANAGER, Role.SUPERADMIN, Role.TRANSPORT)
    if not staff and user.id != order.buyer_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the buyer or staff can reschedule delivery")
    if order.status != S.DELIVERY_FAILED:
        raise HTTPException(status.HTTP_409_CONFLICT, "Order is not awaiting re-delivery")

    if any(v is not None for v in (body.address_id, body.to_mandal_id, body.delivery_lat, body.delivery_lng)):
        dest = _resolve_destination(
            db, order, address_id=body.address_id, to_mandal_id=body.to_mandal_id,
            delivery_lat=body.delivery_lat, delivery_lng=body.delivery_lng,
        )
        order.accepted_terms = {**(order.accepted_terms or {}), **dest}

    shipment = db.scalar(select(Shipment).where(Shipment.order_id == order.id))
    _safe_transition(db, order, S.OUT_FOR_DELIVERY, actor_id=user.id, reason_code="redispatch")
    if shipment is not None:
        shipment.status = "out_for_delivery"
        import secrets as _secrets
        otp = f"{_secrets.randbelow(1_000_000):06d}"
        shipment.proof_of_delivery = {
            **(shipment.proof_of_delivery or {}),
            "otp": otp, "otp_issued": True, "nearby_notified": False,
        }
    audit.record(db, actor_id=user.id, action="order.redeliver", object_type="order",
                 object_id=order.public_id)
    db.commit()
    return _order_json(order, db, user)


@router.post("/{order_id}/warehouse-pickup")
def warehouse_pickup(
    order_id: int,
    user=Depends(require_roles(Role.TRANSPORT, Role.FIELD_AGENT, Role.FIELD_LEADER,
                              Role.FIELD_MANAGER, Role.SUPERADMIN)),
    db: Session = Depends(get_db),
):
    """Record that the buyer collected the order from the warehouse after a failed
    delivery. Marks it delivered so the buyer can accept + settle; collects the
    cash for a cash-on-delivery order."""
    order = _get_order(order_id, db)
    if order.status != S.DELIVERY_FAILED:
        raise HTTPException(status.HTTP_409_CONFLICT, "Order is not held at the warehouse")
    shipment = db.scalar(select(Shipment).where(Shipment.order_id == order.id))
    if shipment is not None:
        shipment.status = "delivered"
        shipment.proof_of_delivery = {
            **(shipment.proof_of_delivery or {}),
            "collected_at_warehouse": True, "captured_by": user.id,
        }
    _safe_transition(db, order, S.DELIVERED_PENDING_ACCEPTANCE, actor_id=user.id,
                     reason_code="warehouse_pickup")
    _collect_cod(db, order)
    audit.record(db, actor_id=user.id, action="order.warehouse_pickup", object_type="order",
                 object_id=order.public_id)
    db.commit()
    return _order_json(order, db, user)


# --- Buyer acceptance -> settlement --------------------------------------

@router.post("/{order_id}/acceptance")
def acceptance(order_id: int, user=Depends(get_current_user), db: Session = Depends(get_db)):
    from app.services.order_acceptance import accept_and_settle

    order = _get_order(order_id, db)
    _require_party(order, user, buyer=True)
    if order.status != S.DELIVERED_PENDING_ACCEPTANCE:
        raise HTTPException(status.HTTP_409_CONFLICT, "Order not awaiting acceptance")

    accept_and_settle(db, order, actor_id=user.id, reason_code="buyer_accepted")
    db.commit()
    return _order_json(order, db, user)


# --- Inspect-at-unboxing: report a defect on delivery ---------------------

class DefectReportBody(BaseModel):
    issue_type: str = "defect_on_delivery"
    description: str
    # Must carry a non-empty {"media": [<object_key>, ...]} list of unboxing
    # photos/videos — recorded evidence is mandatory to open a defect claim.
    evidence: dict | None = None


@router.post("/{order_id}/report-defect")
def report_defect(order_id: int, body: DefectReportBody,
                  user=Depends(get_current_user), db: Session = Depends(get_db)):
    """Buyer reports a defect found while opening the package, within the inspect-at-
    unboxing window. Requires recorded evidence. Opens a dispute and freezes the
    order at DISPUTED (so the seller payout is NOT released) until staff review the
    evidence and decide a refund."""
    from datetime import timedelta

    from app.core.config import settings
    from app.core.ids import dispute_id
    from app.models.common import ensure_aware
    from app.models.support import Dispute
    from app.services.order_acceptance import delivered_at, window_hours_for_order

    order = _get_order(order_id, db)
    _require_party(order, user, buyer=True)
    if order.status != S.DELIVERED_PENDING_ACCEPTANCE:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "A defect can only be reported right after delivery, before the order is accepted.",
        )

    # Recorded evidence is mandatory.
    media = (body.evidence or {}).get("media")
    if not isinstance(media, list) or len(media) == 0:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Recorded evidence is required: attach at least one unboxing photo or video of the defect.",
        )
    if not (body.description or "").strip():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Please describe the defect.")

    # Enforce the inspect-at-unboxing window (per-commodity).
    window_h = window_hours_for_order(db, order)
    dvat = delivered_at(db, order)
    now = utcnow()
    if dvat is not None:
        dvat = ensure_aware(dvat)
        if now - dvat > timedelta(hours=window_h):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"The {window_h}-hour inspection window has passed, so this order can no longer "
                "be reported as defective. Please contact support if there is an issue.",
            )

    evidence = dict(body.evidence or {})
    evidence["media"] = media
    evidence["channel"] = "unboxing_defect_report"
    evidence["reported_at"] = now.isoformat()
    evidence["delivered_at"] = dvat.isoformat() if dvat else None
    evidence["window_hours"] = window_h
    evidence["policy_version"] = settings.return_policy_version

    d = Dispute(
        public_id=dispute_id(),
        order_id=order.id,
        opener_id=user.id,
        issue_type=body.issue_type or "defect_on_delivery",
        description=body.description.strip(),
        evidence=evidence,
    )
    db.add(d)
    db.flush()  # assign d.id so a return pickup can reference the dispute
    # DISPUTED freezes the order: the acceptance/auto-accept path requires
    # DELIVERED_PENDING_ACCEPTANCE, so the seller payout cannot release while the
    # claim is open. (The transition alerts both parties; staff see it in the queue.)
    _safe_transition(db, order, S.DISPUTED, actor_id=user.id, reason_code="defect_on_delivery")

    # Reverse logistics: for a return-required (staple) order, open a pickup task so
    # the goods come back before any refund releases. Perishables are refund-only
    # and open no pickup. Ops/transport are alerted.
    from app.services import returns as returns_svc
    rr = returns_svc.open_return_for_dispute(db, order, d, reason_code=body.issue_type)
    if rr is not None:
        from app.core.rbac import Role
        from app.models.user import User as _User
        for staff in db.scalars(select(_User).where(_User.role.in_([
            str(Role.FIELD_MANAGER), str(Role.FIELD_LEADER), str(Role.TRANSPORT)]))):
            try:
                notify.send(db, user_id=staff.id, title="Return pickup needed",
                            body=f"Order {order.public_id}: arrange collection of the returned goods.",
                            object_type="order", object_id=order.public_id)
            except Exception:
                pass

    audit.record(db, actor_id=user.id, action="order.report_defect", object_type="order",
                 object_id=order.public_id, reason=body.issue_type,
                 new_values={"dispute": d.public_id, "media_count": len(media),
                             "return_required": rr is not None})
    db.commit()
    db.refresh(d)
    out = _order_json(order, db, user)
    out["dispute"] = {"public_id": d.public_id, "status": d.status}
    out["return_required"] = rr is not None
    if rr is not None:
        out["return_request"] = {"id": rr.id, "status": rr.status}
    return out


# --- Cancellation ---------------------------------------------------------

class CancelBody(BaseModel):
    reason_code: str = "buyer_cancelled"
    note: str | None = None


@router.post("/{order_id}/cancel")
def cancel(order_id: int, body: CancelBody, user=Depends(get_current_user), db: Session = Depends(get_db)):
    order = _get_order(order_id, db)
    _require_party(order, user)
    try:
        transition(db, order, S.CANCELLED, actor_id=user.id,
                   reason_code=body.reason_code, note=body.note)
    except InvalidTransition:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Cannot cancel from {order.status}")

    # Release reserved quantity back to availability.
    inventory.release_reserved(db, order)
    audit.record(db, actor_id=user.id, action="order.cancel", object_type="order",
                 object_id=order.public_id, reason=body.reason_code)
    db.commit()
    return _order_json(order, db, user)
