"""Agent-hub inventory model (KissanSetu v2).

A Mandal Kendra godown (``Hub``) is the agent-run warehouse at the centre of the
v2 model: agents buy produce from farmers (an ``Intake``), grade and weigh it
once at the godown, and hold it as shelf ``StockItem`` sold by the kilo. Buyers
purchase from shelf stock at the nearest hub; the farmer is paid within a week of
intake (a procurement payable), independent of whether the goods have sold yet.

These tables are additive — they stand alongside the legacy farmer-direct
``Listing``/``Offer``/``RFQ`` tables during the migration and replace them once
the cutover PRs land. See the Hub Model Migration Plan.
"""
from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.core.ids import public_id
from app.models.common import TimestampMixin


class Hub(Base, TimestampMixin):
    """A Mandal Kendra godown — the agent-run warehouse that buys from farmers,
    grades/stocks produce, and fulfils buyer orders from shelf stock."""

    __tablename__ = "hubs"

    id: Mapped[int] = mapped_column(primary_key=True)
    public_id: Mapped[str] = mapped_column(
        String(24), unique=True, index=True, default=lambda: public_id("HUB")
    )
    name: Mapped[str] = mapped_column(String(120))
    mandal_id: Mapped[int | None] = mapped_column(ForeignKey("mandals.id"), index=True)
    address: Mapped[str | None] = mapped_column(Text)
    # Godown coordinates (WGS84) for nearest-hub discovery and delivery distance.
    latitude: Mapped[float | None] = mapped_column(Numeric(9, 6))
    longitude: Mapped[float | None] = mapped_column(Numeric(9, 6))
    # How far this hub delivers (km); discovery widens beyond this in steps.
    serviceable_radius_km: Mapped[float] = mapped_column(Numeric(6, 2), default=100)
    # The agent who leads the godown; further staff are listed in hub_agents.
    lead_agent_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(
        String(16), default="active", index=True
    )  # active | inactive

    agents: Mapped[list["HubAgent"]] = relationship(back_populates="hub")


class HubAgent(Base, TimestampMixin):
    """Which agents staff a hub (several agents may work one godown)."""

    __tablename__ = "hub_agents"
    __table_args__ = (UniqueConstraint("hub_id", "agent_id", name="uq_hub_agent"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    hub_id: Mapped[int] = mapped_column(ForeignKey("hubs.id"), index=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    role: Mapped[str] = mapped_column(String(24), default="agent")  # lead | agent

    hub: Mapped[Hub] = relationship(back_populates="agents")


class StockItem(Base, TimestampMixin):
    """Godown shelf stock: a quantity of one commodity/grade held at a hub and
    sold by the kilo. The sellable unit in the v2 model (replacing farmer
    Listings). Agents update quantity manually; it goes out_of_stock at zero.

    The total/reserved/sold split mirrors the legacy Listing so the existing
    reservation and release logic transfers directly."""

    __tablename__ = "stock_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    public_id: Mapped[str] = mapped_column(
        String(24), unique=True, index=True, default=lambda: public_id("STK")
    )
    hub_id: Mapped[int] = mapped_column(ForeignKey("hubs.id"), index=True)
    commodity_id: Mapped[int] = mapped_column(
        ForeignKey("commodities.id"), index=True
    )
    variety_id: Mapped[int | None] = mapped_column(ForeignKey("varieties.id"))
    grade_spec_id: Mapped[int | None] = mapped_column(ForeignKey("grade_specs.id"))
    # Verified grade assigned at intake (A | B | C) — not farmer self-declared.
    quality_grade: Mapped[str | None] = mapped_column(String(16))

    unit: Mapped[str] = mapped_column(String(8), default="kg")
    total_qty: Mapped[float] = mapped_column(Numeric(14, 3), default=0)
    reserved_qty: Mapped[float] = mapped_column(Numeric(14, 3), default=0)
    sold_qty: Mapped[float] = mapped_column(Numeric(14, 3), default=0)
    min_order_qty: Mapped[float] = mapped_column(Numeric(14, 3), default=0)

    # Shelf sale price per unit, set by the agent (mandi-guardrailed, admin-capped).
    shelf_price: Mapped[float] = mapped_column(Numeric(12, 2))
    # Weighted-average procurement cost per unit of the goods on the shelf (the
    # COGS basis relieved from godown_inventory when a sale settles). Set when
    # intake goods are stocked; null/0 means no cost basis recorded yet.
    avg_cost_per_unit: Mapped[float | None] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(8), default="INR")
    # B2B lots may be negotiable; household shelf price is fixed.
    negotiable: Mapped[bool] = mapped_column(Boolean, default=False)

    status: Mapped[str] = mapped_column(
        String(16), default="active", index=True
    )  # active | out_of_stock | paused
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))

    @property
    def available_qty(self):
        return (
            (self.total_qty or 0) - (self.reserved_qty or 0) - (self.sold_qty or 0)
        )


class Intake(Base, TimestampMixin):
    """A lot of produce an agent receives from a farmer into the godown. Weighed
    and graded once here (replacing per-order field inspection). It records the
    agent->farmer procurement payable (paid within a week) and, once stocked,
    links to the shelf StockItem its goods were added to."""

    __tablename__ = "intakes"

    id: Mapped[int] = mapped_column(primary_key=True)
    public_id: Mapped[str] = mapped_column(
        String(24), unique=True, index=True, default=lambda: public_id("INT")
    )
    hub_id: Mapped[int] = mapped_column(ForeignKey("hubs.id"), index=True)
    farmer_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    commodity_id: Mapped[int] = mapped_column(
        ForeignKey("commodities.id"), index=True
    )
    variety_id: Mapped[int | None] = mapped_column(ForeignKey("varieties.id"))

    gross_weight: Mapped[float | None] = mapped_column(Numeric(14, 3))
    tare_weight: Mapped[float | None] = mapped_column(Numeric(14, 3))
    net_weight: Mapped[float] = mapped_column(Numeric(14, 3))
    # Verified grade + quality signals captured at the weigh-in.
    quality_grade: Mapped[str | None] = mapped_column(String(16))  # A | B | C
    moisture_pct: Mapped[float | None] = mapped_column(Numeric(5, 2))
    foreign_matter_pct: Mapped[float | None] = mapped_column(Numeric(5, 2))
    damaged_pct: Mapped[float | None] = mapped_column(Numeric(5, 2))
    photos: Mapped[list | None] = mapped_column(JSON, default=list)

    # Agreed procurement economics (what the godown owes the farmer).
    procurement_price_per_kg: Mapped[float] = mapped_column(Numeric(12, 2))
    procurement_total: Mapped[float] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(8), default="INR")

    # received -> graded -> stocked -> paid
    status: Mapped[str] = mapped_column(String(16), default="received", index=True)
    # Set once the procurement payable has been posted to the ledger (PR 2).
    payable_posted: Mapped[bool] = mapped_column(Boolean, default=False)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Which shelf item this intake's goods were added to (null until stocked).
    stock_item_id: Mapped[int | None] = mapped_column(
        ForeignKey("stock_items.id"), index=True
    )
    note: Mapped[str | None] = mapped_column(Text)
