from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.common import OrderStatus, TimestampMixin


class Order(Base, TimestampMixin):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    public_id: Mapped[str] = mapped_column(String(20), unique=True, index=True)
    buyer_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    seller_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    offer_id: Mapped[int | None] = mapped_column(ForeignKey("offers.id"))
    assigned_agent_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)

    status: Mapped[str] = mapped_column(
        String(32), default=OrderStatus.PROVISIONAL_AGREEMENT, index=True
    )

    # Immutable snapshot of accepted terms (price/qty/grade/delivery/inspection).
    accepted_terms: Mapped[dict] = mapped_column(JSON)
    # Full server-computed price quote snapshot + the fee-rule versions it used.
    quote: Mapped[dict | None] = mapped_column(JSON)
    pricing_rule_version: Mapped[int | None] = mapped_column()
    cancellation_policy_version: Mapped[int] = mapped_column(default=1)

    buyer_total: Mapped[float | None] = mapped_column(Numeric(14, 2))
    seller_payable: Mapped[float | None] = mapped_column(Numeric(14, 2))

    # A short packing video (object key) captured when the lot is sealed, before
    # dispatch — proof of what was packed for the buyer who paid.
    packing_video: Mapped[str | None] = mapped_column(String(200))

    # Idempotency key supplied at confirmation to prevent duplicate orders.
    idempotency_key: Mapped[str | None] = mapped_column(String(64), unique=True)

    lines: Mapped[list["OrderLine"]] = relationship(back_populates="order")
    status_events: Mapped[list["OrderStatusEvent"]] = relationship(
        back_populates="order", order_by="OrderStatusEvent.id"
    )


class RecurringOrder(Base, TimestampMixin):
    """A buyer's standing order: re-open the same negotiation on a cadence.

    References the source order whose terms (product, price, grade, seller) are
    reused; the scheduler fires it when `next_run_at` passes, creating a fresh
    negotiation offer (reusing the one-shot reorder path), then advances the
    schedule. The buyer still reviews/confirms each resulting order — this
    automates the ask, not the purchase.

    status: active (fires on schedule) | paused | cancelled.
    """

    __tablename__ = "recurring_orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    buyer_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    source_order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    # Snapshot for display + sourcing fallback when the original listing is gone.
    commodity_id: Mapped[int | None] = mapped_column(ForeignKey("commodities.id"))
    # None = reuse the source order's quantity.
    quantity: Mapped[float | None] = mapped_column(Numeric(14, 3))
    interval_days: Mapped[int] = mapped_column(default=14)  # 7 | 14 | 30
    status: Mapped[str] = mapped_column(String(12), default="active", index=True)
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_result: Mapped[str | None] = mapped_column(String(200))


class DeliveryRun(Base, TimestampMixin):
    """A pooled delivery: several paid orders headed to the same destination
    mandal share one trip. Each order was quoted (and paid) a full transport
    charge; pooling splits one trip's cost across them pro-rata by billable
    weight, refunds each buyer the difference, and pays the transport partner the
    shared (pooled) amount at settlement instead of a full trip each.

    status: open (formed) | dispatched | completed.
    """

    __tablename__ = "delivery_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    public_id: Mapped[str] = mapped_column(String(24), unique=True, index=True)
    destination_mandal_id: Mapped[int | None] = mapped_column(ForeignKey("mandals.id"), index=True)
    status: Mapped[str] = mapped_column(String(12), default="open", index=True)
    pooled_trip_cost: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    total_billable_kg: Mapped[float] = mapped_column(Numeric(14, 3), default=0)
    order_count: Mapped[int] = mapped_column(default=0)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))

    members: Mapped[list["DeliveryRunOrder"]] = relationship(back_populates="run")


class DeliveryRunOrder(Base):
    """One order's membership in a pooled delivery run, with the per-order split:
    its billable weight, the original transport charge it paid, the pooled
    `fair_share` (what transport is paid for it) and the `rebate` refunded to the
    buyer (= transport_charge - fair_share)."""

    __tablename__ = "delivery_run_orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("delivery_runs.id"), index=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), unique=True, index=True)
    billable_kg: Mapped[float] = mapped_column(Numeric(14, 3))
    transport_charge: Mapped[float] = mapped_column(Numeric(14, 2))
    fair_share: Mapped[float] = mapped_column(Numeric(14, 2))
    rebate: Mapped[float] = mapped_column(Numeric(14, 2))

    run: Mapped[DeliveryRun] = relationship(back_populates="members")


class OrderLine(Base):
    __tablename__ = "order_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    listing_id: Mapped[int | None] = mapped_column(ForeignKey("listings.id"))
    # v2 hub model: the shelf item this line draws from (replaces listing_id).
    stock_item_id: Mapped[int | None] = mapped_column(ForeignKey("stock_items.id"), index=True)
    lot_id: Mapped[int | None] = mapped_column(ForeignKey("lots.id"))

    quantity: Mapped[float] = mapped_column(Numeric(14, 3))
    accepted_quantity: Mapped[float | None] = mapped_column(Numeric(14, 3))
    price_per_unit: Mapped[float] = mapped_column(Numeric(12, 2))
    unit: Mapped[str] = mapped_column(String(8), default="kg")
    grade_spec_id: Mapped[int | None] = mapped_column(ForeignKey("grade_specs.id"))
    allocation_status: Mapped[str] = mapped_column(String(16), default="reserved")

    order: Mapped[Order] = relationship(back_populates="lines")


class OrderStatusEvent(Base):
    """Append-only log of every order state transition (who, why, when)."""

    __tablename__ = "order_status_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    from_status: Mapped[str | None] = mapped_column(String(32))
    to_status: Mapped[str] = mapped_column(String(32))
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    reason_code: Mapped[str | None] = mapped_column(String(40))
    note: Mapped[str | None] = mapped_column(Text)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    order: Mapped[Order] = relationship(back_populates="status_events")


class ReturnRequest(Base, TimestampMixin):
    """A reverse-logistics pickup raised when a defect is reported on an order whose
    commodity requires the goods back before a refund releases (dry staples). For
    perishables the policy is refund-only and no ReturnRequest is created.

    status: requested -> pickup_scheduled -> picked_up -> received -> closed
    (or `waived` when ops decide the goods needn't come back). The refund on a
    return_required order releases only once status reaches `received`."""

    __tablename__ = "return_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    dispute_id: Mapped[int | None] = mapped_column(ForeignKey("disputes.id"))
    buyer_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    reason_code: Mapped[str | None] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(20), default="requested", index=True)
    pickup_address: Mapped[dict | None] = mapped_column(JSON)
    carrier_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    evidence: Mapped[dict | None] = mapped_column(JSON)
    note: Mapped[str | None] = mapped_column(Text)
    picked_up_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Inspection(Base, TimestampMixin):
    __tablename__ = "inspections"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    lot_id: Mapped[int | None] = mapped_column(ForeignKey("lots.id"))
    agent_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)

    declared_qty: Mapped[float | None] = mapped_column(Numeric(14, 3))
    gross_weight: Mapped[float | None] = mapped_column(Numeric(14, 3))
    tare_weight: Mapped[float | None] = mapped_column(Numeric(14, 3))
    net_qty: Mapped[float | None] = mapped_column(Numeric(14, 3))
    scale_ref: Mapped[str | None] = mapped_column(String(80))

    checklist: Mapped[dict | None] = mapped_column(JSON)
    measurements: Mapped[dict | None] = mapped_column(JSON)
    evidence: Mapped[dict | None] = mapped_column(JSON)  # list of media refs

    outcome: Mapped[str | None] = mapped_column(String(24))
    reason_codes: Mapped[dict | None] = mapped_column(JSON)
    reviewer_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    # Local draft id for offline-first sync dedupe.
    client_draft_id: Mapped[str | None] = mapped_column(String(64), unique=True)


class Lot(Base, TimestampMixin):
    __tablename__ = "lots"

    id: Mapped[int] = mapped_column(primary_key=True)
    public_id: Mapped[str] = mapped_column(String(20), unique=True, index=True)
    parent_lot_id: Mapped[int | None] = mapped_column(ForeignKey("lots.id"))
    source_listing_id: Mapped[int | None] = mapped_column(ForeignKey("listings.id"))
    seller_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    commodity_id: Mapped[int] = mapped_column(ForeignKey("commodities.id"))
    quantity: Mapped[float] = mapped_column(Numeric(14, 3))
    grade_spec_id: Mapped[int | None] = mapped_column(ForeignKey("grade_specs.id"))
    seal_ref: Mapped[str | None] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(24), default="created")


class LotEvent(Base):
    __tablename__ = "lot_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    lot_id: Mapped[int] = mapped_column(ForeignKey("lots.id"), index=True)
    event_type: Mapped[str] = mapped_column(String(40))
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    payload: Mapped[dict | None] = mapped_column(JSON)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Package(Base, TimestampMixin):
    __tablename__ = "packages"

    id: Mapped[int] = mapped_column(primary_key=True)
    lot_id: Mapped[int] = mapped_column(ForeignKey("lots.id"), index=True)
    qr_code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    net_weight: Mapped[float] = mapped_column(Numeric(14, 3))
    package_count: Mapped[int] = mapped_column(default=1)
    label_data: Mapped[dict | None] = mapped_column(JSON)
    packing_status: Mapped[str] = mapped_column(String(16), default="packed")


class Shipment(Base, TimestampMixin):
    __tablename__ = "shipments"

    id: Mapped[int] = mapped_column(primary_key=True)
    public_id: Mapped[str] = mapped_column(String(20), unique=True, index=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    carrier_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    # Assigned transport courier (a company we tie up with) + snapshot of its name.
    courier_id: Mapped[int | None] = mapped_column(ForeignKey("carriers.id"))
    courier_name: Mapped[str | None] = mapped_column(String(120))
    route: Mapped[dict | None] = mapped_column(JSON)
    vehicle_class: Mapped[str | None] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(24), default="created")
    eta_source: Mapped[str | None] = mapped_column(String(40))
    proof_of_delivery: Mapped[dict | None] = mapped_column(JSON)
    idempotency_key: Mapped[str | None] = mapped_column(String(64), unique=True)
    # Courier's last-reported live GPS position (for buyer live tracking).
    last_lat: Mapped[float | None] = mapped_column(Numeric(9, 6))
    last_lng: Mapped[float | None] = mapped_column(Numeric(9, 6))
    last_location_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    events: Mapped[list["ShipmentEvent"]] = relationship(back_populates="shipment")


class ShipmentEvent(Base):
    __tablename__ = "shipment_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    shipment_id: Mapped[int] = mapped_column(ForeignKey("shipments.id"), index=True)
    event: Mapped[str] = mapped_column(String(40))
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    location_precision: Mapped[str | None] = mapped_column(String(24))
    evidence_ref: Mapped[str | None] = mapped_column(String(300))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    shipment: Mapped[Shipment] = relationship(back_populates="events")


class ShipmentLocation(Base):
    """A single courier GPS breadcrumb for an in-flight shipment.

    Shipment.last_lat/last_lng always hold the latest position (for live view);
    this table keeps the ordered trail behind it, so a delivery's route can be
    replayed and disputes ("it never arrived") can be checked against history.
    Writes are throttled (see transport.post_location) so the trail stays bounded.
    """

    __tablename__ = "shipment_locations"

    id: Mapped[int] = mapped_column(primary_key=True)
    shipment_id: Mapped[int] = mapped_column(ForeignKey("shipments.id"), index=True)
    lat: Mapped[float] = mapped_column(Numeric(9, 6))
    lng: Mapped[float] = mapped_column(Numeric(9, 6))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
