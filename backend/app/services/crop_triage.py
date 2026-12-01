"""Crop-image triage — indicative signals for an uploaded produce photo.

Real disease/quality/variety identification needs a vision model, which is gated
behind `vision_provider` (+ `vision_api_key`) and intentionally not wired to a paid
API yet. Until a provider is configured, triage still returns a useful,
dependency-free signal: exact-duplicate detection using the sha256 checksum the
media layer already stores — flagging photos reused across listings (a quality /
fraud smell). Results are always framed as indicative, never a diagnosis.
"""
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.support import MediaObject

DISCLAIMER = ("Indicative only — not a diagnosis. Confirm on physical inspection.")


def configured() -> bool:
    """True when a real vision model is wired (returns likelihoods)."""
    return bool(settings.vision_provider and settings.vision_api_key)


def _vision_likelihoods(media: MediaObject):
    """Placeholder for a gated vision provider. Returns likelihoods-with-uncertainty
    when a model is configured. Not implemented until a provider/key is chosen (see
    config.vision_provider) — kept as the single seam a real integration plugs into."""
    # Future: call settings.vision_provider with the image bytes/URL and map its
    # output to [{"label": str, "probability": float, "uncertainty": float}, ...].
    return None


def triage(db: Session, media: MediaObject) -> dict:
    """Triage a stored crop image. `media` is the MediaObject to assess."""
    dup_count = 0
    if media.checksum:
        total = db.scalar(
            select(func.count(MediaObject.id)).where(MediaObject.checksum == media.checksum)
        ) or 0
        dup_count = max(total - 1, 0)  # exclude this one
    result = {
        "object_key": media.object_key,
        "configured": configured(),
        "checks": {
            "duplicate": dup_count > 0,
            "duplicate_count": dup_count,
            "is_image": (media.media_type == "image"),
        },
        "likelihoods": None,
        "disclaimer": DISCLAIMER,
    }
    if configured() and media.media_type == "image":
        result["likelihoods"] = _vision_likelihoods(media)
    return result
