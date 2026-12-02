"""Optional malware scanning via a ClamAV daemon (clamd), dependency-free.

Enabled only when CLAMAV_HOST is set. Uses the clamd INSTREAM protocol over a
raw socket (no extra package), so nothing new is added to requirements and it
no-ops cleanly in dev / on hosts without a scanner.

scan() returns (clean: bool, detail: str). It fails OPEN — allows the upload and
logs — when clamd is unreachable, so a flaky/down scanner never blocks uploads;
the magic-byte sniff in media.py is the always-on content gate. A *positive*
detection (signature FOUND) always rejects.
"""
import logging
import socket
import struct

from app.core.config import settings

log = logging.getLogger("agrisetu.antivirus")

_CHUNK = 64 * 1024


def configured() -> bool:
    return bool(settings.clamav_host)


def scan(data: bytes):
    """Stream `data` to clamd and return (clean, detail)."""
    if not configured():
        return True, "av-disabled"
    try:
        s = socket.create_connection((settings.clamav_host, settings.clamav_port), timeout=10)
        try:
            s.sendall(b"zINSTREAM\0")
            mv = memoryview(data)
            for i in range(0, len(data), _CHUNK):
                chunk = mv[i:i + _CHUNK]
                s.sendall(struct.pack("!I", len(chunk)) + bytes(chunk))
            s.sendall(struct.pack("!I", 0))            # zero-length chunk = end of stream
            resp = b""
            while b"\0" not in resp:
                part = s.recv(4096)
                if not part:
                    break
                resp += part
        finally:
            s.close()
        r = resp.decode(errors="ignore").replace("\0", "").strip()
        if r.endswith("OK"):
            return True, r
        return False, r                                # e.g. "stream: Eicar-Test-Signature FOUND"
    except Exception as e:  # noqa: BLE001 — clamd down/unreachable: fail open, log
        log.warning("clamd scan skipped (unreachable): %s", e)
        return True, f"av-error:{e}"
