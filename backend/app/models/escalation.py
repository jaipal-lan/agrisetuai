"""App-wide escalation matrix (KissanSetu v2).

Any stuck issue — a dispute, a support ticket, a return, a delayed order, an
unpaid intake — can be raised as an ``Escalation`` and routed up a fixed role
ladder (field agent -> field leader -> field manager -> superadmin) with an SLA
clock per priority. One generic record type covers every object, so the matrix
is truly app-wide: a flow or the UI opens one with an (object_type, object_id)
and the service handles routing, escalation and resolution.
"""
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.core.ids import public_id
from app.models.common import TimestampMixin


class Escalation(Base, TimestampMixin):
    __tablename__ = "escalations"

    id: Mapped[int] = mapped_column(primary_key=True)
    public_id: Mapped[str] = mapped_column(
        String(24), unique=True, index=True, default=lambda: public_id("ESC")
    )
    # What's escalated: a free-text type + the object's id (string so it fits a
    # public_id or a numeric id). Generic by design — any flow can escalate.
    object_type: Mapped[str] = mapped_column(String(32), index=True)
    object_id: Mapped[str] = mapped_column(String(40), index=True)
    category: Mapped[str] = mapped_column(String(40), default="other")
    subject: Mapped[str | None] = mapped_column(Text)

    opened_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    # Ladder position: 1 agent, 2 leader, 3 manager, 4 superadmin.
    level: Mapped[int] = mapped_column(default=1)
    # The role currently responsible (snapshot of the ladder at this level).
    assignee_role: Mapped[str] = mapped_column(String(24), index=True)
    # A specific person on the hook, if assigned.
    assignee_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))

    priority: Mapped[str] = mapped_column(String(12), default="normal")  # low|normal|high|urgent
    status: Mapped[str] = mapped_column(String(16), default="open", index=True)  # open|escalated|resolved|cancelled
    sla_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolution: Mapped[str | None] = mapped_column(Text)
