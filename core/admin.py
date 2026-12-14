"""ADMIN_KEY: a browser that has typed the key sees and does what HIDE_CLIENT, HIDE_DOMAIN, and
READ_ONLY keep from everyone else. Every other browser is unchanged.

The key never leaves this module. The browser keeps a cookie holding a token derived from the key
with scrypt, so a copied cookie can't practically be worked back to the key, and changing the key
turns every old cookie away. Nothing is stored: the token comes from the key alone, so unlocks
survive restarts and need no writable disk."""

import hashlib
import hmac
import time
from collections import deque

from .config import ADMIN_KEY, HIDE_CLIENT, HIDE_DOMAIN, READ_ONLY

ENABLED = bool(ADMIN_KEY)

# scrypt at 16 MB and 2**14 rounds: about a second once at startup on a Pi Zero, and far too slow
# per guess to work a cookie back to a key offline.
_TOKEN = (hashlib.scrypt(ADMIN_KEY.encode(), salt=b"ph-intercept admin cookie v1", n=2**14, r=8, p=1,
                         dklen=32, maxmem=64 * 1024 * 1024).hex() if ENABLED else "")
_KEY_DIGEST = hashlib.sha256(ADMIN_KEY.encode()).digest() if ENABLED else b""

# Browsers share cookies across ports on one host, so two copies of ph-intercept (say :4653 and
# :4663) would overwrite each other's unlock under one name. The name comes from the token instead.
COOKIE = "phi_admin_" + hashlib.sha256(_TOKEN.encode()).hexdigest()[:10] if ENABLED else ""
COOKIE_MAX_AGE = 400 * 24 * 3600   # browsers cap cookie lifetimes at about 400 days

# Wrong keys: a few per address, and a ceiling for everyone together, per window. Behind a reverse
# proxy every browser shares one address, so that limit becomes the shared one.
WINDOW = 600.0
PER_ADDRESS = 10
OVERALL = 50
_misses: dict[str, deque] = {}
_all_misses: deque = deque()


def is_admin(cookies) -> bool:
    if not ENABLED:
        return False
    got = cookies.get(COOKIE, "")
    return bool(got) and hmac.compare_digest(got.encode(), _TOKEN.encode())


def _prune(q: deque, now: float) -> None:
    while q and now - q[0] > WINDOW:
        q.popleft()


def blocked(address: str, now: float | None = None) -> bool:
    now = time.monotonic() if now is None else now
    _prune(_all_misses, now)
    q = _misses.get(address)
    if q is not None:
        _prune(q, now)
        if not q:
            del _misses[address]
            q = None
    return len(_all_misses) >= OVERALL or (q is not None and len(q) >= PER_ADDRESS)


def check(address: str, key, now: float | None = None) -> str | None:
    """The cookie token for a right key, None for a wrong one. Call blocked() first."""
    now = time.monotonic() if now is None else now
    if isinstance(key, str) and key.strip() and hmac.compare_digest(
            hashlib.sha256(key.strip().encode()).digest(), _KEY_DIGEST):
        return _TOKEN
    if len(_misses) > 4096:   # many addresses at once: forget the oldest rather than grow
        for a in list(_misses)[:1024]:
            del _misses[a]
    _misses.setdefault(address, deque()).append(now)
    _all_misses.append(now)
    return None


def view(admin: bool) -> dict:
    """What this browser is held to."""
    return {
        "read_only": READ_ONLY and not admin,
        "hide_client": HIDE_CLIENT and not admin,
        "hide_domain": HIDE_DOMAIN and not admin,
    }
