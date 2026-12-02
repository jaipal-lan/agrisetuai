from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.deps import get_current_user
from app.models.support import PushSubscription
from app.services import webpush

router = APIRouter(prefix="/push", tags=["push"])


class SubKeys(BaseModel):
    p256dh: str
    auth: str


class SubBody(BaseModel):
    endpoint: str
    keys: SubKeys
    ua: str | None = None


class UnsubBody(BaseModel):
    endpoint: str


@router.get("/vapid-key")
def vapid_key():
    """Public VAPID key the browser needs to subscribe, plus whether push is on.
    Public key only — never the private key. Returns enabled=false when unconfigured."""
    return {"key": settings.vapid_public_key, "enabled": webpush.configured()}


@router.post("/subscribe")
def subscribe(body: SubBody, user=Depends(get_current_user), db: Session = Depends(get_db)):
    """Register (or re-point) this browser's push subscription for the current user."""
    existing = db.scalar(select(PushSubscription).where(PushSubscription.endpoint == body.endpoint))
    if existing:
        existing.user_id = user.id
        existing.p256dh = body.keys.p256dh
        existing.auth = body.keys.auth
        existing.ua = body.ua
    else:
        db.add(PushSubscription(user_id=user.id, endpoint=body.endpoint,
                                p256dh=body.keys.p256dh, auth=body.keys.auth, ua=body.ua))
    db.commit()
    return {"ok": True, "enabled": webpush.configured()}


@router.post("/unsubscribe")
def unsubscribe(body: UnsubBody, user=Depends(get_current_user), db: Session = Depends(get_db)):
    """Remove this browser's subscription (only the caller's own)."""
    sub = db.scalar(select(PushSubscription).where(
        PushSubscription.endpoint == body.endpoint, PushSubscription.user_id == user.id))
    if sub:
        db.delete(sub)
        db.commit()
    return {"ok": True}
