"""Web-Push delivery to a user's subscribed browsers (gated on VAPID keys).

No-op unless VAPID keys are configured, so the app runs fine without push. Sends
are best-effort: a failing endpoint never breaks the caller, and a dead
subscription (404/410 from the push service) is pruned. pywebpush is imported
lazily so the module loads even where the dependency isn't installed.
"""
import json
import logging

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.support import PushSubscription

log = logging.getLogger("agrisetu.webpush")


def configured() -> bool:
    return bool(settings.vapid_private_key and settings.vapid_public_key)


def send_to_user(db: Session, user_id: int, title: str, body: str, url: str = "/dashboard") -> None:
    if not configured():
        return
    try:
        from pywebpush import WebPushException, webpush
    except Exception:  # noqa: BLE001 — dependency missing: skip quietly
        log.warning("pywebpush not installed; skipping web-push")
        return

    subs = list(db.scalars(select(PushSubscription).where(PushSubscription.user_id == user_id)))
    if not subs:
        return
    payload = json.dumps({"title": title, "body": body, "url": url})
    dead: list[int] = []
    for s in subs:
        try:
            webpush(
                subscription_info={"endpoint": s.endpoint,
                                   "keys": {"p256dh": s.p256dh, "auth": s.auth}},
                data=payload,
                vapid_private_key=settings.vapid_private_key,
                vapid_claims={"sub": settings.vapid_subject},
                timeout=10,
            )
        except WebPushException as e:
            code = getattr(getattr(e, "response", None), "status_code", None)
            if code in (404, 410):      # subscription expired/gone — prune it
                dead.append(s.id)
            else:
                log.warning("web-push failed (%s)", code)
        except Exception as e:  # noqa: BLE001 — never break the caller
            log.warning("web-push error: %s", e)
    if dead:
        db.execute(delete(PushSubscription).where(PushSubscription.id.in_(dead)))
