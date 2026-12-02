"""Always-on content sniffing: verify a file's real bytes match its declared type.

The browser-supplied Content-Type is attacker-controlled, so the allowlist alone
is not a real gate — a script renamed to .png sails through. This checks the
leading magic bytes against the claimed type and is the always-on companion to the
(optional, gated) malware scan in services/antivirus.py.
"""


def sniff_ok(ctype: str, raw: bytes) -> bool:
    """True when `raw`'s magic bytes are consistent with declared MIME `ctype`.

    Unknown/unlisted types return False (callers already gate on an allowlist, so
    reaching here with an unlisted type is itself a mismatch). Empty files fail.
    """
    if not raw:
        return False
    ct = (ctype or "").lower()

    if ct == "image/jpeg":
        return raw[:3] == b"\xff\xd8\xff"
    if ct == "image/png":
        return raw[:8] == b"\x89PNG\r\n\x1a\n"
    if ct == "image/webp":
        return raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
    if ct == "application/pdf":
        return raw[:5] == b"%PDF-"
    if ct == "video/webm":
        return raw[:4] == b"\x1aE\xdf\xa3"            # EBML header (also Matroska)
    if ct in ("video/mp4", "video/quicktime"):
        # ISO base-media (MP4/MOV): a top-level atom whose type is one of these,
        # found at bytes 4..8 (the 4 bytes before it are the atom size).
        return raw[4:8] in (b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide")
    return False
