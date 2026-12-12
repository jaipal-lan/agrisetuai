"""Buyer shopping cart (KissanSetu v2, agent-hub model).

A buyer collects shelf ``StockItem`` from one or more godowns in a cart, then
checks out. Checkout splits the cart into one shelf order per item, so shipment
responsibility falls to each item's own hub/agent (and same-destination orders
pool their delivery downstream). There is no cart header row — a buyer's cart is
simply their set of ``CartItem`` rows (one per stock item)."""
from sqlalchemy import ForeignKey, Numeric, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.common import TimestampMixin


class CartItem(Base, TimestampMixin):
    __tablename__ = "cart_items"
    __table_args__ = (
        UniqueConstraint("buyer_id", "stock_item_id", name="uq_cart_buyer_item"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    buyer_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    stock_item_id: Mapped[int] = mapped_column(ForeignKey("stock_items.id"), index=True)
    quantity: Mapped[float] = mapped_column(Numeric(14, 3))
