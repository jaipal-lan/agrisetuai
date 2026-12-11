from datetime import datetime

from sqlalchemy import BigInteger, JSON, DateTime, ForeignKey, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.common import TimestampMixin


class Payment(Base, TimestampMixin):
    __tablename__ = "payments"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    provider: Mapped[str] = mapped_column(String(32), default="mock")
    provider_ref: Mapped[str | None] = mapped_column(String(120))
    idempotency_key: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    amount: Mapped[float] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(4), default="INR")
    status: Mapped[str] = mapped_column(String(16), default="created")  # created|paid|failed|refunded
    # For a credit (pay-later) capture, when the receivable falls due. The money
    # is booked at capture and cleared when the buyer settles within this window;
    # overdue is flagged by reconciliation. NULL for cash/online/COD payments.
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    raw: Mapped[dict | None] = mapped_column(JSON)


class LedgerEntry(Base):
    """Append-only, double-entry-friendly ledger.

    The ledger — not the mutable Order.status — is the financial source of truth.
    Each economic event writes balanced debit/credit rows sharing a `txn_group`.
    """

    __tablename__ = "ledger_entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    txn_group: Mapped[str] = mapped_column(String(64), index=True)
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"), index=True)
    account: Mapped[str] = mapped_column(String(40), index=True)
    # account examples: buyer_receivable, platform_revenue, seller_payable,
    #   transport_payable, agent_fee, tax_payable, refunds, payment_fees
    direction: Mapped[str] = mapped_column(String(8))  # debit | credit
    amount: Mapped[float] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(4), default="INR")
    memo: Mapped[str | None] = mapped_column(Text)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Payout(Base, TimestampMixin):
    __tablename__ = "payouts"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"), index=True)
    seller_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    # Who this payout is for: a produce seller (legacy farmer-direct), the
    # transport partner, or a farmer paid for a godown intake (v2 procurement).
    payee_type: Mapped[str] = mapped_column(String(16), default="seller")  # seller|transport|farmer
    amount: Mapped[float] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(4), default="INR")
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending|processed|failed
    provider_ref: Mapped[str | None] = mapped_column(String(120))
    idempotency_key: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    # Set when a scheduled payout batch disburses this accrued payout.
    batch_id: Mapped[int | None] = mapped_column(
        ForeignKey("payout_batches.id", name="fk_payouts_batch_id_payout_batches"), index=True
    )


class WithdrawalRequest(Base, TimestampMixin):
    """A farmer-initiated cash-out of their accrued (pending) payout balance.
    Finance approves (which disburses the farmer's pending payouts via the normal
    ledger path) or rejects. The money itself always moves through Payout/ledger —
    this is just the request + audit trail."""

    __tablename__ = "withdrawal_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    farmer_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    amount: Mapped[float] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(4), default="INR")
    method: Mapped[str | None] = mapped_column(String(8))   # upi | bank (snapshot)
    account_masked: Mapped[str | None] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(16), default="requested", index=True)  # requested|paid|rejected
    note: Mapped[str | None] = mapped_column(Text)
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[str | None] = mapped_column(String(40))
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("payout_batches.id"))


class PayoutBatch(Base, TimestampMixin):
    """A scheduled disbursement run that sweeps accrued (pending) seller payouts."""

    __tablename__ = "payout_batches"

    id: Mapped[int] = mapped_column(primary_key=True)
    public_id: Mapped[str] = mapped_column(String(24), unique=True, index=True)
    status: Mapped[str] = mapped_column(String(16), default="processed")
    payout_count: Mapped[int] = mapped_column(default=0)
    total_amount: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    currency: Mapped[str] = mapped_column(String(4), default="INR")
    provider_ref: Mapped[str | None] = mapped_column(String(120))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    note: Mapped[str | None] = mapped_column(Text)


class InvoiceCounter(Base):
    """Single-row, gap-free sequence for invoice numbers.

    One continuous series shared by every document type (key="ALL"), so numbers
    are globally unique and never reused. `last_seq` holds the last allocated
    value; the next invoice gets `last_seq + 1`. Allocated under a row lock
    (SELECT ... FOR UPDATE on Postgres; a no-op but safe on SQLite/tests).
    """

    __tablename__ = "invoice_counters"

    key: Mapped[str] = mapped_column(String(16), primary_key=True)
    last_seq: Mapped[int] = mapped_column(BigInteger, nullable=False)


class Invoice(Base, TimestampMixin):
    """A finalised, immutable invoice/receipt record.

    The number (e.g. KS/LAN/2026-27/200000000001) is assigned once, on finalise
    (payment), and never changes. One invoice per order for order receipts
    (order_id is unique); `kind` leaves room for service-fee / transport /
    value-pack documents on the same series.
    """

    __tablename__ = "invoices"

    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    seq: Mapped[int] = mapped_column(BigInteger, index=True)
    fy: Mapped[str] = mapped_column(String(9))  # Indian financial year, e.g. 2026-27
    kind: Mapped[str] = mapped_column(String(24), default="order")  # order|service_fee|transport|value_pack
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"), unique=True, index=True)
    buyer_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    amount: Mapped[float | None] = mapped_column(Numeric(14, 2))
    meta: Mapped[dict | None] = mapped_column(JSON)


class Refund(Base, TimestampMixin):
    """Append-only refund record. Amounts also post to the ledger."""

    __tablename__ = "refunds"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    amount: Mapped[float] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(4), default="INR")
    reason_code: Mapped[str] = mapped_column(String(40))
    note: Mapped[str | None] = mapped_column(Text)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    idempotency_key: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    status: Mapped[str] = mapped_column(String(16), default="posted")


class CreditLine(Base, TimestampMixin):
    """A business buyer's trade-credit facility: they may take delivery now and
    settle within `net_days`, up to `limit_amount` outstanding at any time.

    Superadmin-granted and audited. The money mechanics reuse the COD receivable
    path — a credit order books a `credit_receivable` (an asset: the buyer owes
    us), the order proceeds to PAID so fulfilment runs, and the receivable clears
    to cash when the buyer settles. Outstanding is NOT stored here (it would
    drift); it is computed from unsettled credit payments, so the ledger stays the
    source of truth. One line per buyer (`buyer_id` unique).

    status: active (can charge to credit) | suspended (grant kept, charging off).
    """

    __tablename__ = "credit_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    buyer_id: Mapped[int] = mapped_column(ForeignKey("users.id"), unique=True, index=True)
    limit_amount: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    net_days: Mapped[int] = mapped_column(default=15)  # 7 | 15 | 30
    status: Mapped[str] = mapped_column(String(12), default="active", index=True)  # active|suspended
    granted_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    note: Mapped[str | None] = mapped_column(Text)


class ReconException(Base, TimestampMixin):
    """A money record that did not reconcile against the double-entry ledger.

    Written by `services/reconcile.py` for staff review. Reconciliation is
    read-only over money (it moves no funds), so it is safe to run against the
    current mock provider and is exactly the safety net to have in place before a
    real payment provider is switched on.

    `dedupe_key` is stable per underlying issue, so re-running reconciliation
    updates the same row instead of piling up duplicates. `created_at` is when the
    issue was first seen and `updated_at` when a run last saw it. An open issue
    that is no longer found is auto-marked `cleared`; a `resolved` issue that
    recurs is reopened.
    """

    __tablename__ = "recon_exceptions"

    id: Mapped[int] = mapped_column(primary_key=True)
    dedupe_key: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    kind: Mapped[str] = mapped_column(String(40), index=True)
    # unbalanced_txn | payment_no_ledger | payment_amount_mismatch |
    # order_paid_no_payment | orphan_payment | payout_no_ledger |
    # orphan_payout | negative_clearing | credit_overdue | credit_over_limit
    severity: Mapped[str] = mapped_column(String(12), default="warning")  # critical|warning
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"), index=True)
    reference: Mapped[str | None] = mapped_column(String(120))  # txn_group / provider_ref / account
    detail: Mapped[str] = mapped_column(Text)
    amount: Mapped[float | None] = mapped_column(Numeric(14, 2))
    status: Mapped[str] = mapped_column(String(12), default="open", index=True)  # open|resolved|cleared
    run_id: Mapped[str | None] = mapped_column(String(24))
    resolved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolution_note: Mapped[str | None] = mapped_column(Text)
