import hashlib
import hmac
import secrets
from collections import OrderedDict

from .config import HIDE_DOMAIN

# Fresh key per start: tokens can't be matched against a list of hashed
# common domains, and they don't carry over between restarts.
_DOMAIN_KEY = secrets.token_bytes(32)

# Recent token -> domain, so a scan can name the ship's domain to the ad-blocker
# without the browser ever holding it. Bounded: old ships drop off.
_RECENT_MAX = 2048
_recent: OrderedDict[str, str] = OrderedDict()


def public_domain(domain: str) -> str:
    """The domain as sent to the browser: as-is, or an opaque token with HIDE_DOMAIN."""
    if not HIDE_DOMAIN:
        return domain
    token = hmac.new(_DOMAIN_KEY, domain.lower().encode(), hashlib.sha256).hexdigest()[:16]
    _recent[token] = domain
    _recent.move_to_end(token)
    if len(_recent) > _RECENT_MAX:
        _recent.popitem(last=False)
    return token


def real_domain(token: str) -> str | None:
    return _recent.get(token)
