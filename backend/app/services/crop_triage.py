"""Crop-image triage — indicative signals for an uploaded produce photo.

Two layers:

1. A dependency-free, always-on check: exact-duplicate detection using the sha256
   checksum the media layer already stores — flagging photos reused across
   listings (a quality / fraud smell).
2. A gated vision model (`vision_provider="claude"` + `vision_api_key`): sends the
   image to a Claude multimodal model and maps its output to conservative,
   uncertainty-aware likelihoods. Fails open — any error returns no likelihoods
   rather than breaking triage.

Results are ALWAYS framed as indicative, never a diagnosis, and the model is
instructed never to recommend pesticides or doses (label-sourced advice only,
per the ROADMAP's AI-advisory guardrail).
"""
import base64
import json
import logging
import os
import re

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.support import MediaObject

log = logging.getLogger("agrisetu.crop_triage")

DISCLAIMER = ("Indicative only — not a diagnosis. Confirm on physical inspection.")

_VISION_PROMPT = (
    "You are assisting a farm-produce marketplace with INDICATIVE crop-photo triage. "
    "Look at the image and return conservative, uncertainty-aware signals about the "
    "likely produce type and visible condition/quality. This is NOT a diagnosis: never "
    "state a definitive disease, and never recommend pesticides, chemicals, or doses. "
    "Respond with ONLY compact JSON of this exact shape:\n"
    '{"likelihoods":[{"label":"<short visible condition or quality signal>",'
    '"probability":<number 0..1>,"uncertainty":<number 0..1>}],'
    '"note":"<one short caution or next-step line>"}\n'
    "Include at most 4 likelihoods, ordered most to least likely. If the image is not "
    "produce or is too unclear to assess, return an empty likelihoods list with a note."
)


def configured() -> bool:
    """True when a real vision model is wired (returns likelihoods)."""
    return bool(settings.vision_provider and settings.vision_api_key)


def _read_image_bytes(media: MediaObject) -> bytes | None:
    """Fetch the stored image bytes for a MediaObject, or None if unavailable.

    Local files live under MEDIA_DIR/<object_key>; Cloudinary-hosted files store a
    full https URL as the object_key; `sample/...` keys are generated placeholder
    art with no real photo to assess."""
    key = media.object_key or ""
    if not key or key.startswith("sample/"):
        return None
    try:
        if key.startswith("http"):
            import httpx
            r = httpx.get(key, timeout=settings.vision_timeout_seconds)
            return r.content if r.status_code == 200 else None
        root = os.path.abspath(settings.media_dir)
        dest = os.path.abspath(os.path.join(root, key.replace("/", os.sep)))
        if not dest.startswith(root) or not os.path.isfile(dest):
            return None
        with open(dest, "rb") as f:
            return f.read()
    except Exception:
        log.exception("crop triage: could not read image bytes for %s", key)
        return None


def _clamp01(v) -> float:
    try:
        return max(0.0, min(1.0, float(v)))
    except (TypeError, ValueError):
        return 0.0


def _parse_vision_json(text: str) -> dict | None:
    """Parse the model's reply into {"signals": [...], "note": str|None}, tolerating
    surrounding prose/code fences. Returns None if nothing usable is found."""
    if not text:
        return None
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return None
    raw = data.get("likelihoods")
    if not isinstance(raw, list):
        return None
    signals = []
    for item in raw[:4]:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label", "")).strip()[:80]
        if not label:
            continue
        signals.append({
            "label": label,
            "probability": _clamp01(item.get("probability")),
            "uncertainty": _clamp01(item.get("uncertainty")),
        })
    note = (str(data.get("note", "")).strip()[:300]) or None
    return {"signals": signals, "note": note}


def _vision_likelihoods(media: MediaObject) -> dict | None:
    """Call the configured Claude vision model and return
    {"signals": [{"label","probability","uncertainty"}...], "note": str|None},
    or None on any failure (fail-open — triage must never break on this)."""
    if settings.vision_provider != "claude":
        return None
    raw = _read_image_bytes(media)
    if not raw:
        return None
    try:
        import httpx
        b64 = base64.standard_b64encode(raw).decode()
        media_type = media.content_type if (media.content_type or "").startswith("image/") else "image/jpeg"
        body = {
            "model": settings.vision_model,
            "max_tokens": 512,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "image",
                     "source": {"type": "base64", "media_type": media_type, "data": b64}},
                    {"type": "text", "text": _VISION_PROMPT},
                ],
            }],
        }
        url = (settings.vision_base_url or "https://api.anthropic.com").rstrip("/") + "/v1/messages"
        r = httpx.post(url, json=body, timeout=settings.vision_timeout_seconds, headers={
            "x-api-key": settings.vision_api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        })
        if r.status_code != 200:
            log.warning("vision provider returned %s: %s", r.status_code, r.text[:200])
            return None
        text = "".join(b.get("text", "") for b in r.json().get("content", [])
                       if b.get("type") == "text")
        return _parse_vision_json(text)
    except Exception:
        log.exception("vision triage call failed")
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
        "vision_note": None,
        "disclaimer": DISCLAIMER,
    }
    if configured() and media.media_type == "image":
        vision = _vision_likelihoods(media)
        if vision is not None:
            result["likelihoods"] = vision.get("signals")
            result["vision_note"] = vision.get("note")
    return result
