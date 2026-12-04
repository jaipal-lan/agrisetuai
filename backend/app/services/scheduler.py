"""Sandboxed background job: compile daily notification digests.

compile_digests — for each user who has batched ("digest") alerts waiting, "send"
a single daily-digest summary notification and advance their watermark so the
same alerts aren't summarised twice.

run_scheduled_jobs() runs it and returns a small report. Triggered on demand
(POST /api/admin/scheduler/run) or by the in-process loop
(enabled with SCHEDULER_INTERVAL_SECONDS > 0).
"""
from __future__ import annotations

import asyncio
import logging

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.support import Notification
from app.models.user import User
from app.services import notify

log = logging.getLogger("agrisetu.scheduler")


def compile_digests(db: Session) -> int:
    """Send a daily-digest summary to each user with newly-batched alerts.

    Only alerts newer than the user's watermark are counted, so a repeat run (or
    a user who hasn't opened /digest yet) is never double-notified. Returns the
    number of digest summaries sent."""
    from app.services.notify import MUTEABLE_CATEGORIES, category_for

    labels = dict(MUTEABLE_CATEGORIES)
    rows = db.scalars(
        select(Notification).where(
            Notification.deferred.is_(True),
            Notification.read_at.is_(None),
        )
    )
    by_user: dict[int, list[Notification]] = {}
    for n in rows:
        by_user.setdefault(n.user_id, []).append(n)

    sent = 0
    for user_id, notes in by_user.items():
        user = db.get(User, user_id)
        if user is None:
            continue
        watermark = user.last_digest_id or 0
        fresh = [n for n in notes if n.id > watermark]
        if not fresh:
            continue
        counts: dict[str, int] = {}
        for n in fresh:
            cat = category_for(n.object_type) or "other"
            counts[cat] = counts.get(cat, 0) + 1
        parts = ", ".join(
            f"{labels.get(c, 'Other updates')} ({k})" for c, k in counts.items()
        )
        plural = "s" if len(fresh) != 1 else ""
        notify.send(
            db, user_id=user_id,
            title="📬 Your daily digest",
            body=f"You have {len(fresh)} batched update{plural}: {parts}. Open your digest to review.",
            object_type="digest",
        )
        user.last_digest_id = max(n.id for n in fresh)
        sent += 1
    if sent:
        db.commit()
    return sent


def refresh_market_prices(db: Session, *, force: bool = False) -> int:
    """Refresh live mandi prices if the feed is configured AND due (throttled by
    prices_refresh_hours); no-op otherwise. With force=True the throttle is
    bypassed (used by the daily 6 AM job) but the feed must still be configured.
    Never raises (a transient upstream failure must not break the job run)."""
    from app.services import prices_feed

    if force:
        if not prices_feed.provider_configured():
            return 0
    elif not prices_feed.is_refresh_due(db):
        return 0
    try:
        result = prices_feed.refresh_prices(db)
        db.commit()
        return result.get("upserted", 0)
    except Exception:
        db.rollback()
        log.exception("price feed refresh failed")
        return 0


def raise_meeting_reminders(db: Session) -> int:
    """Notify attendees + organiser of each scheduled meeting starting within the
    reminder window (meeting_reminder_hours) that hasn't been reminded yet. Each
    meeting is reminded once. Returns the number of meetings reminded."""
    from datetime import datetime, timedelta, timezone

    from app.core.config import settings
    from app.models.team import TeamMeeting

    now = datetime.now(timezone.utc)
    horizon = now + timedelta(hours=settings.meeting_reminder_hours)
    sent = 0
    for m in db.scalars(select(TeamMeeting).where(
        TeamMeeting.status == "scheduled", TeamMeeting.reminded.is_(False)
    )):
        try:
            when = datetime.fromisoformat(m.scheduled_at)
        except (TypeError, ValueError):
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        if when < now or when > horizon:
            continue  # already past, or still further out than the window
        pretty = m.scheduled_at.replace("T", " ")[:16]
        recipients = set(m.attendee_ids or []) | {m.organizer_id}
        for uid in recipients:
            notify.send(db, user_id=uid, title="Meeting reminder",
                        body=f"Upcoming: {m.title} — {pretty}"
                             + (f" at {m.location}" if m.location else ""),
                        object_type="meeting", object_id=m.id)
        m.reminded = True
        sent += 1
    if sent:
        db.commit()
    return sent


def escalate_stale_rfqs(db: Session) -> int:
    """Open buyer requests with no accepted offer after rfq_escalation_hours are
    escalated to field agents to source (PO-style follow-up). Each RFQ is
    escalated once. Returns the number escalated."""
    from app.core.config import settings
    from app.models.common import RFQStatus, ensure_aware, utcnow
    from app.models.marketplace import RFQ, RfqComment
    from app.models.user import AgentProfile

    now = utcnow()
    cutoff_hours = settings.rfq_escalation_hours
    agents = list(db.scalars(select(AgentProfile)))
    sent = 0
    for rfq in db.scalars(select(RFQ).where(
        RFQ.status == str(RFQStatus.OPEN), RFQ.escalated.is_(False)
    )):
        created = ensure_aware(rfq.created_at) if rfq.created_at else now
        if (now - created).total_seconds() < cutoff_hours * 3600:
            continue
        areas = set(rfq.source_mandal_ids or ([rfq.destination_mandal_id] if rfq.destination_mandal_id else []))
        for ap in agents:
            svc = set(ap.service_mandals or [])
            if not areas or (svc & areas) or not svc:
                notify.send(db, user_id=ap.user_id, title="Request needs sourcing",
                            body=f"No farmer accepted request #{rfq.id} within {cutoff_hours}h. "
                                 "Please follow up with farmers and source it.",
                            object_type="rfq", object_id=rfq.id)
        db.add(RfqComment(rfq_id=rfq.id, author_id=None, is_system=True,
                          body=f"Escalated to field agents — no farmer accepted within {cutoff_hours}h."))
        rfq.escalated = True
        rfq.escalated_at = now.isoformat()
        sent += 1
    if sent:
        db.commit()
    return sent


def auto_accept_delivered_orders(db: Session) -> int:
    """Auto-accept (complete + settle) orders whose inspect-at-unboxing window has
    elapsed with no defect reported, so sellers aren't left waiting on silent buyers.

    An order that is DISPUTED (a defect was reported) is never here — the report
    moved it out of DELIVERED_PENDING_ACCEPTANCE — so a pending claim is safe.
    Returns the number of orders auto-accepted. Never raises on a single bad order."""
    from datetime import timedelta

    from app.models.common import OrderStatus as S
    from app.models.common import ensure_aware, utcnow
    from app.models.order import Order
    from app.services.order_acceptance import (
        accept_and_settle,
        delivered_at,
        window_hours_for_order,
    )

    now = utcnow()
    accepted = 0
    for order in db.scalars(select(Order).where(Order.status == str(S.DELIVERED_PENDING_ACCEPTANCE))):
        da = delivered_at(db, order)
        if da is None:
            continue
        if now - ensure_aware(da) < timedelta(hours=window_hours_for_order(db, order)):
            continue  # still inside the buyer's (per-commodity) inspection window
        try:
            accept_and_settle(db, order, actor_id=None, reason_code="auto_accepted_window_elapsed")
            db.commit()
            accepted += 1
        except Exception:
            db.rollback()
            log.exception("auto-accept failed for order %s", order.public_id)
    return accepted


def expire_unpaid_orders(db: Session) -> int:
    """Cancel orders that reserve stock but never get paid, and release that stock.

    An order sits in a pre-payment state (provisional / confirmed / payment-pending)
    holding a farmer's reserved quantity. If the buyer goes silent, the reservation
    would never free up. After order_payment_timeout_hours in such a state the order
    is cancelled and the stock returned. Settled/paid/in-fulfilment orders are never
    touched. Returns the number cancelled. Never raises on a single bad order."""
    from datetime import timedelta

    from app.core.config import settings
    from app.models.common import OrderStatus as S
    from app.models.common import ensure_aware, utcnow
    from app.models.order import Order, OrderStatusEvent
    from app.services import audit, inventory
    from app.services.state_machine import transition

    hours = settings.order_payment_timeout_hours
    if not hours or hours <= 0:
        return 0
    pre_payment = [str(s) for s in (S.PROVISIONAL_AGREEMENT, S.CONFIRMED, S.PAYMENT_PENDING)]
    now = utcnow()
    cancelled = 0
    for order in db.scalars(select(Order).where(Order.status.in_(pre_payment))):
        entered = db.scalar(select(func.max(OrderStatusEvent.at)).where(
            OrderStatusEvent.order_id == order.id,
            OrderStatusEvent.to_status == str(order.status),
        ))
        anchor = ensure_aware(entered) or ensure_aware(order.created_at)
        if anchor is None or (now - anchor) < timedelta(hours=hours):
            continue
        try:
            transition(db, order, S.CANCELLED, actor_id=None, reason_code="auto_expired_unpaid")
            inventory.release_reserved(db, order)
            audit.record(db, actor_id=None, action="order.auto_expire", object_type="order",
                         object_id=order.public_id, reason="unpaid_timeout")
            db.commit()
            cancelled += 1
        except Exception:
            db.rollback()
            log.exception("auto-expire failed for order %s", order.public_id)
    return cancelled


def expire_stale_listings(db: Session) -> int:
    """Mark OPEN listings untouched for listing_stale_days as EXPIRED so dormant
    produce drops out of search. Reserved/sold quantity is held by orders, not the
    listing's status, so expiring never strands stock. Returns the number expired."""
    from datetime import timedelta

    from app.core.config import settings
    from app.models.common import ListingStatus, ensure_aware, utcnow
    from app.models.marketplace import Listing

    days = settings.listing_stale_days
    if not days or days <= 0:
        return 0
    cutoff = utcnow() - timedelta(days=days)
    n = 0
    for lst in db.scalars(select(Listing).where(Listing.status == str(ListingStatus.OPEN))):
        ts = ensure_aware(lst.updated_at) or ensure_aware(lst.created_at)
        if ts and ts < cutoff:
            lst.status = str(ListingStatus.EXPIRED)
            n += 1
    if n:
        db.commit()
    return n


def expire_stale_rfqs(db: Session) -> int:
    """Mark OPEN buyer requests older than rfq_stale_days (or past their needed-by
    date) as EXPIRED so they stop soliciting offers. Returns the number expired."""
    from datetime import date, timedelta

    from app.core.config import settings
    from app.models.common import RFQStatus, ensure_aware, utcnow
    from app.models.marketplace import RFQ, RfqComment

    days = settings.rfq_stale_days
    if not days or days <= 0:
        return 0
    now = utcnow()
    cutoff = now - timedelta(days=days)
    n = 0
    for rfq in db.scalars(select(RFQ).where(RFQ.status == str(RFQStatus.OPEN))):
        created = ensure_aware(rfq.created_at)
        past_needed = False
        if rfq.needed_by:
            try:
                past_needed = date.fromisoformat(rfq.needed_by) < now.date()
            except ValueError:
                pass
        if (created and created < cutoff) or past_needed:
            rfq.status = str(RFQStatus.EXPIRED)
            db.add(RfqComment(rfq_id=rfq.id, author_id=None, is_system=True,
                              body="Request expired — no longer open for offers."))
            n += 1
    if n:
        db.commit()
    return n


def expire_stale_offers(db: Session) -> int:
    """Flip OPEN negotiation offers whose latest version has lapsed to EXPIRED, so a
    stale offer never lingers as actionable. (Accept/counter already expire lazily on
    touch; this sweeps the ones nobody touches.) Returns the number expired."""
    from app.models.common import OfferStatus, ensure_aware, utcnow
    from app.models.marketplace import Offer

    now = utcnow()
    n = 0
    for offer in db.scalars(select(Offer).where(Offer.status == str(OfferStatus.OPEN))):
        latest = max(offer.versions, key=lambda v: v.version_no, default=None)
        exp = ensure_aware(latest.expires_at) if latest else None
        if exp and exp < now:
            offer.status = str(OfferStatus.EXPIRED)
            n += 1
    if n:
        db.commit()
    return n


def run_recurring_orders(db: Session) -> int:
    """Fire buyers' standing orders that are due (re-open their negotiations) and
    advance each schedule. Returns the number fired. Never raises."""
    from app.services import recurring

    try:
        return recurring.run_due(db)
    except Exception:
        db.rollback()
        log.exception("recurring order run failed")
        return 0


def reconcile_payments(db: Session) -> int:
    """Reconcile payments & payouts against the ledger and refresh the exception
    queue. Read-only over money. Returns the number of OPEN exceptions after the
    run. Never raises (a reconciliation hiccup must not break the job run)."""
    from app.services import reconcile

    try:
        summary = reconcile.run(db)
        return summary["exceptions"]["open"]
    except Exception:
        db.rollback()
        log.exception("payment reconciliation failed")
        return 0


def run_scheduled_jobs(db: Session, *, force_prices: bool = False) -> dict:
    """Run every scheduled job once and return a report."""
    from app.models.common import utcnow
    digests = compile_digests(db)
    prices = refresh_market_prices(db, force=force_prices)
    meeting_reminders = raise_meeting_reminders(db)
    rfq_escalations = escalate_stale_rfqs(db)
    auto_accepts = auto_accept_delivered_orders(db)
    expired_orders = expire_unpaid_orders(db)
    expired_listings = expire_stale_listings(db)
    expired_rfqs = expire_stale_rfqs(db)
    expired_offers = expire_stale_offers(db)
    recurring_fired = run_recurring_orders(db)
    recon_open = reconcile_payments(db)
    return {"ran_at": utcnow().isoformat(), "digests_sent": digests,
            "prices_refreshed": prices, "meeting_reminders": meeting_reminders,
            "rfq_escalations": rfq_escalations, "auto_accepted_orders": auto_accepts,
            "expired_unpaid_orders": expired_orders, "expired_listings": expired_listings,
            "expired_rfqs": expired_rfqs, "expired_offers": expired_offers,
            "recurring_orders_fired": recurring_fired,
            "reconciliation_open_exceptions": recon_open}


async def _loop(interval: int) -> None:
    from app.core.database import SessionLocal

    def _once() -> dict:
        db = SessionLocal()
        try:
            return run_scheduled_jobs(db)
        finally:
            db.close()

    log.info("digest scheduler started (every %ss)", interval)
    # Run shortly after boot, THEN on the interval. On a free tier that sleeps
    # when idle, the long-interval timer rarely survives to fire; running on each
    # cold start (and throttling the actual price fetch via prices_refresh_hours)
    # means prices refresh whenever the service wakes, without over-fetching.
    first = True
    while True:
        await asyncio.sleep(15 if first else interval)
        first = False
        try:
            result = await asyncio.to_thread(_once)
            if any(v for k, v in result.items() if k != "ran_at"):
                log.info("scheduler: %s", result)
        except Exception:  # never let the loop die on a transient error
            log.exception("scheduled job run failed")


def start_background_loop() -> asyncio.Task | None:
    """Start the in-process timer if SCHEDULER_INTERVAL_SECONDS > 0, else no-op."""
    from app.core.config import settings

    interval = settings.scheduler_interval_seconds
    if interval and interval > 0:
        return asyncio.create_task(_loop(interval))
    return None
