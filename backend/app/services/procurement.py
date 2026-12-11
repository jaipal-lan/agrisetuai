"""Agent<->farmer procurement ledger (KissanSetu v2) — the second side of the
two-sided money model.

When an agent takes produce into a godown (an ``Intake``), the platform/hub now
owns the stock and owes the farmer: a procurement payable is posted immediately,
independent of whether a buyer has bought the goods yet. The farmer is paid within
a week through the normal payout batch (``payee_type="farmer"``). The buyer->
platform sale side is unchanged (see ``order_acceptance`` / ``orders``).

Accounts introduced here:
  godown_inventory           asset     — produce held at the hub (relieved as COGS
                                          on sale in a later PR)
  farmer_procurement_payable liability — what the godown owes farmers for intake
  farmer_clearing            liability — approved farmer payouts awaiting disbursement
  cash_clearing                        — platform cash (shared with the sale side)

The disbursement itself reuses the existing payout machinery
(``admin._disburse_payouts`` / ``/admin/payouts/run``), which moves
``farmer_clearing -> cash_clearing`` and keeps the ledger balanced.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.money import money
from app.models.common import LedgerDirection
from app.models.finance import Payout
from app.models.hub import Intake
from app.services import ledger
from app.services.ledger import Leg


def post_intake_payable(db: Session, intake: Intake) -> None:
    """Post the procurement payable for a received intake: the hub gains inventory
    (an asset) and owes the farmer the agreed amount (a liability). Idempotent —
    a no-op if this intake's payable has already been posted. The caller commits."""
    if intake.payable_posted:
        return
    amount = money(intake.procurement_total or 0)
    if amount <= money(0):
        return
    ledger.post(
        db,
        txn_group=f"intake:{intake.public_id}",
        currency=intake.currency or "INR",
        legs=[
            Leg("godown_inventory", LedgerDirection.DEBIT, amount,
                f"stock received {intake.public_id}"),
            Leg("farmer_procurement_payable", LedgerDirection.CREDIT, amount,
                f"owed to farmer {intake.farmer_id}"),
        ],
    )
    intake.payable_posted = True


def approve_farmer_payment(
    db: Session, intake: Intake, *, actor_id: int | None = None
) -> Payout | None:
    """Reclassify this intake's procurement payable to a clearing account and accrue
    a PENDING farmer payout, disbursed later by the payout batch (which enforces a
    verified payout account + identity before paying). Idempotent per intake: a
    second call returns the existing payout and posts nothing. Ensures the payable
    has been posted first. The caller commits."""
    if not intake.payable_posted:
        post_intake_payable(db, intake)
    idem = f"procpay:{intake.public_id}"
    existing = db.scalar(select(Payout).where(Payout.idempotency_key == idem))
    if existing:
        return existing
    amount = money(intake.procurement_total or 0)
    if amount <= money(0):
        return None
    ledger.post(
        db,
        txn_group=f"procpay:{intake.public_id}",
        currency=intake.currency or "INR",
        legs=[
            Leg("farmer_procurement_payable", LedgerDirection.DEBIT, amount,
                "approve farmer payment"),
            Leg("farmer_clearing", LedgerDirection.CREDIT, amount,
                "farmer payout awaiting disbursement"),
        ],
    )
    payout = Payout(
        order_id=None, seller_id=intake.farmer_id, payee_type="farmer",
        amount=amount, status="pending", idempotency_key=idem,
    )
    db.add(payout)
    intake.status = "payment_approved"
    return payout
