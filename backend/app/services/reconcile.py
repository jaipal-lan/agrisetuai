"""Payment & settlement reconciliation (ROADMAP Phase C).

Cross-checks the money records — Payments, Payouts — against the double-entry
ledger, which is the financial source of truth, and records anything that does
not tie out as a `ReconException` for staff review.

This is **read-only over money**: it never moves funds, so it is safe to run
against the current mock provider and is exactly the safety net to have in place
before a real payment provider is switched on. It is wired into the scheduler and
exposed at `POST /admin/payments/reconcile`.

Each run is idempotent. Findings are deduped on a stable key: an issue still
present updates its existing row, an open issue no longer found is auto-`cleared`,
and a `resolved` issue that recurs is reopened.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.ids import public_id
from app.core.money import money
from app.models.common import LedgerDirection
from app.models.common import OrderStatus as S
from app.models.common import ensure_aware, utcnow
from app.models.finance import CreditLine, LedgerEntry, Payment, Payout, ReconException
from app.models.order import Order
from app.services import ledger

# A payment that represents money captured (cash in hand or a booked COD
# receivable) — both post the `pay:` capture ledger and move the order to PAID.
_CAPTURED_PAYMENT = ("paid", "pending_collection")

# Order states at or beyond PAID: each must have a captured payment behind it.
_PAID_OR_BEYOND = [str(s) for s in (
    S.PAID, S.PACKING, S.READY_FOR_PICKUP, S.PICKED_UP, S.IN_TRANSIT,
    S.OUT_FOR_DELIVERY, S.DELIVERED_PENDING_ACCEPTANCE, S.COMPLETED, S.SETTLED)]

# Clearing accounts hold money set aside to pay out (credited when a payout is
# accrued at settlement, debited when it is disbursed), so their balance is
# accrued-minus-disbursed and must never go negative.
_CLEARING_ACCOUNTS = ("seller_clearing", "transport_clearing", "farmer_clearing")


@dataclass
class Finding:
    kind: str
    severity: str  # "critical" | "warning"
    detail: str
    dedupe_key: str
    order_id: int | None = None
    reference: str | None = None
    amount: Decimal | None = None


def _sum_debits(legs: list[LedgerEntry]) -> Decimal:
    return sum((money(l.amount) for l in legs if l.direction == LedgerDirection.DEBIT), money(0))


def _sum_credits(legs: list[LedgerEntry]) -> Decimal:
    return sum((money(l.amount) for l in legs if l.direction == LedgerDirection.CREDIT), money(0))


def scan(db: Session) -> list[Finding]:
    """Compute the current set of reconciliation findings (no writes)."""
    findings: list[Finding] = []

    # Load the ledger once, grouped by transaction, and index order coverage.
    groups: dict[str, list[LedgerEntry]] = {}
    ledger_order_ids: set[int] = set()
    disbursed_order_ids: set[int] = set()
    for e in db.scalars(select(LedgerEntry)):
        groups.setdefault(e.txn_group, []).append(e)
        if e.order_id is not None:
            ledger_order_ids.add(e.order_id)
            if e.txn_group.startswith("payout_batch:"):
                disbursed_order_ids.add(e.order_id)

    # 1) Every ledger transaction must balance (debits == credits). post() enforces
    #    this on write, so a failure here means an out-of-band mutation or a bug.
    for txn, legs in groups.items():
        debits, credits = _sum_debits(legs), _sum_credits(legs)
        if debits != credits:
            findings.append(Finding(
                "unbalanced_txn", "critical",
                f"Ledger transaction '{txn}' is unbalanced: debits {debits} ≠ credits {credits}.",
                f"unbalanced_txn:{txn}",
                order_id=next((l.order_id for l in legs if l.order_id is not None), None),
                reference=txn, amount=abs(debits - credits)))

    # 2) Captured payment integrity: it must point at a real order, have a capture
    #    ledger, and the captured amount must match that immutable ledger.
    for p in db.scalars(select(Payment).where(Payment.status.in_(_CAPTURED_PAYMENT))):
        ref = p.provider_ref or p.idempotency_key
        order = db.get(Order, p.order_id)
        if order is None:
            findings.append(Finding(
                "orphan_payment", "critical",
                f"Payment '{ref}' references order id {p.order_id}, which does not exist.",
                f"orphan_payment:{p.id}", reference=ref, amount=money(p.amount)))
            continue
        pay_legs = groups.get(f"pay:{order.public_id}", [])
        if p.order_id not in ledger_order_ids:
            findings.append(Finding(
                "payment_no_ledger", "critical",
                f"Captured payment '{ref}' for order {order.public_id} has no ledger entries.",
                f"payment_no_ledger:{p.id}", order_id=p.order_id, reference=ref,
                amount=money(p.amount)))
        elif pay_legs:
            # Compare against the immutable capture leg (the single cash/receivable
            # debit = amount charged), not the mutable order.buyer_total.
            charged = _sum_debits(pay_legs)
            if money(p.amount) != charged:
                findings.append(Finding(
                    "payment_amount_mismatch", "warning",
                    f"Payment '{ref}' is {money(p.amount)} but the capture ledger for "
                    f"order {order.public_id} charged {charged}.",
                    f"payment_amount_mismatch:{p.id}", order_id=p.order_id, reference=ref,
                    amount=abs(money(p.amount) - charged)))

    # 3) Every paid-or-beyond order with financial activity must have a captured
    #    payment behind it. Orders with no ledger footprint at all are non-financial
    #    records (e.g. demo/cosmetic fixtures), not a payment-reconciliation concern;
    #    the real anomaly is money booked in the ledger with no payment record.
    captured_order_ids = {
        p.order_id for p in db.scalars(
            select(Payment).where(Payment.status.in_(_CAPTURED_PAYMENT)))}
    for order in db.scalars(select(Order).where(Order.status.in_(_PAID_OR_BEYOND))):
        if order.id in captured_order_ids or order.id not in ledger_order_ids:
            continue
        findings.append(Finding(
            "order_paid_no_payment", "critical",
            f"Order {order.public_id} is in a paid state ({order.status}) with ledger "
            f"activity but no captured payment record.",
            f"order_paid_no_payment:{order.id}", order_id=order.id, reference=order.public_id,
            amount=money(order.buyer_total) if order.buyer_total is not None else None))

    # 4) Every disbursed payout must point at a real order and have a disbursement
    #    ledger transaction for it.
    for po in db.scalars(select(Payout).where(Payout.status == "processed")):
        if po.order_id is None:
            continue
        order = db.get(Order, po.order_id)
        if order is None:
            findings.append(Finding(
                "orphan_payout", "critical",
                f"Processed payout '{po.idempotency_key}' references order id {po.order_id}, "
                f"which does not exist.",
                f"orphan_payout:{po.id}", reference=po.idempotency_key, amount=money(po.amount)))
            continue
        if po.order_id not in disbursed_order_ids:
            findings.append(Finding(
                "payout_no_ledger", "critical",
                f"Processed payout '{po.idempotency_key}' for order {order.public_id} has no "
                f"disbursement ledger entry.",
                f"payout_no_ledger:{po.id}", order_id=po.order_id, reference=po.idempotency_key,
                amount=money(po.amount)))

    # 5) Clearing accounts must never go negative (would mean more was disbursed
    #    than was ever accrued).
    for acct in _CLEARING_ACCOUNTS:
        bal = ledger.account_balance(db, acct)
        if bal < money(0):
            findings.append(Finding(
                "negative_clearing", "critical",
                f"Clearing account '{acct}' has a negative balance ({bal}): more has been "
                f"disbursed than accrued.",
                f"negative_clearing:{acct}", reference=acct, amount=abs(bal)))

    # 6) Trade-credit (pay-later) receivables that are past their due date. These
    #    are a collections concern, not a ledger error, so they are warnings.
    now = utcnow()
    credit_owed: dict[int, Decimal] = {}  # buyer_id -> outstanding, for check 7
    for p in db.scalars(select(Payment).where(
            Payment.provider == "credit", Payment.status == "pending_collection")):
        order = db.get(Order, p.order_id)
        if order is not None:
            credit_owed[order.buyer_id] = credit_owed.get(order.buyer_id, money(0)) + money(p.amount)
        if p.due_at is None:
            continue
        due = ensure_aware(p.due_at)
        if due < now:
            ref = order.public_id if order else (p.provider_ref or p.idempotency_key)
            days = (now - due).days
            findings.append(Finding(
                "credit_overdue", "warning",
                f"Credit invoice for order {ref} is {days} day(s) overdue "
                f"(₹{money(p.amount)} was due {due.date()}).",
                f"credit_overdue:{p.id}", order_id=p.order_id, reference=ref,
                amount=money(p.amount)))

    # 7) A credit line whose outstanding exceeds its granted limit (should be
    #    prevented at checkout, so this catches limit cuts or any drift).
    for line in db.scalars(select(CreditLine)):
        used = credit_owed.get(line.buyer_id, money(0))
        if used > money(line.limit_amount):
            findings.append(Finding(
                "credit_over_limit", "warning",
                f"Buyer {line.buyer_id} owes {used} on credit, over their "
                f"{money(line.limit_amount)} limit.",
                f"credit_over_limit:{line.id}", reference=f"buyer:{line.buyer_id}",
                amount=used - money(line.limit_amount)))

    return findings


def ledger_totals(db: Session) -> dict:
    """Whole-ledger debit/credit totals and whether they balance."""
    td = db.scalar(select(func.coalesce(func.sum(LedgerEntry.amount), 0)).where(
        LedgerEntry.direction == LedgerDirection.DEBIT)) or 0
    tc = db.scalar(select(func.coalesce(func.sum(LedgerEntry.amount), 0)).where(
        LedgerEntry.direction == LedgerDirection.CREDIT)) or 0
    td, tc = money(td), money(tc)
    return {"total_debit": str(td), "total_credit": str(tc), "balanced": td == tc}


def run(db: Session, *, run_id: str | None = None) -> dict:
    """Run reconciliation and refresh the exception queue. Commits. Returns a
    summary. Safe to call repeatedly (idempotent per underlying issue)."""
    run_id = run_id or public_id("RC", 8)
    now = utcnow()
    findings = scan(db)
    seen: set[str] = set()
    new = reopened = 0

    for f in findings:
        seen.add(f.dedupe_key)
        row = db.scalar(select(ReconException).where(ReconException.dedupe_key == f.dedupe_key))
        if row is None:
            db.add(ReconException(
                dedupe_key=f.dedupe_key, kind=f.kind, severity=f.severity,
                order_id=f.order_id, reference=f.reference, detail=f.detail,
                amount=f.amount, status="open", run_id=run_id))
            new += 1
            continue
        # Refresh the live details and mark it seen by this run.
        row.kind, row.severity = f.kind, f.severity
        row.order_id, row.reference = f.order_id, f.reference
        row.detail, row.amount = f.detail, f.amount
        row.run_id = run_id
        if row.status in ("cleared", "resolved"):
            # The issue is back: reopen it (even if an operator had resolved it).
            row.status = "open"
            row.resolved_by = row.resolved_at = row.resolution_note = None
            reopened += 1

    # Any open exception not seen this run has gone away — auto-clear it.
    cleared = 0
    for row in db.scalars(select(ReconException).where(ReconException.status == "open")):
        if row.dedupe_key not in seen:
            row.status = "cleared"
            row.resolved_at = now
            cleared += 1

    db.commit()

    open_rows = list(db.scalars(select(ReconException).where(ReconException.status == "open")))
    return {
        "run_id": run_id,
        "ran_at": now.isoformat(),
        "ledger": ledger_totals(db),
        "exceptions": {
            "open": len(open_rows),
            "critical": sum(1 for r in open_rows if r.severity == "critical"),
            "warning": sum(1 for r in open_rows if r.severity == "warning"),
        },
        "new": new,
        "reopened": reopened,
        "cleared": cleared,
    }


def to_json(db: Session, e: ReconException) -> dict:
    order = db.get(Order, e.order_id) if e.order_id else None
    return {
        "id": e.id,
        "kind": e.kind,
        "severity": e.severity,
        "status": e.status,
        "detail": e.detail,
        "reference": e.reference,
        "amount": str(money(e.amount)) if e.amount is not None else None,
        "order_public_id": order.public_id if order else None,
        "run_id": e.run_id,
        "first_seen": e.created_at.isoformat() if e.created_at else None,
        "last_seen": e.updated_at.isoformat() if e.updated_at else None,
        "resolved_at": e.resolved_at.isoformat() if e.resolved_at else None,
        "resolution_note": e.resolution_note,
    }
