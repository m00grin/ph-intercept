"""Problems that persist are logged once, and once more when they clear.

Provider messages start with their label ("Pi-hole", "AdGuard 2", "Technitium 2
query log", ...); they are reshaped to the startup report's form, for example
"  P2  AdGuard Home: login rejected ...".
"""
import logging
import re
import ssl

from . import banner

logger = logging.getLogger("ph-intercept")

_active: dict[str, str] = {}
_LABEL = re.compile(r"^(Pi-hole|AdGuard|Technitium|Blocky|TelltaleDNS)( 2)?( query log)?: ")
_NAMES = {"Pi-hole": "Pi-hole", "AdGuard": "AdGuard Home", "Technitium": "Technitium", "Blocky": "Blocky",
          "TelltaleDNS": "TelltaleDNS"}


def shape(message: str, style: str = "problem") -> str:
    """style: problem (amber), ok (green), or info (plain)."""
    m = _LABEL.match(message)
    if not m:
        return message
    slot, text = 2 if m[2] else 1, f"{_NAMES[m[1]]}{m[3] or ''}: {message[m.end():]}"
    if style == "info":
        return banner.side(slot, text, color=banner.COLOR)
    return (banner.ok if style == "ok" else banner.problem)(slot, text, banner.COLOR)


def certificate_problem(exc: BaseException | None) -> str | None:
    """Why HTTPS certificate verification failed ("self-signed certificate", "certificate has
    expired", ...) when exc or anything it wraps is that failure; None for any other error."""
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, ssl.SSLCertVerificationError):
            return exc.verify_message or "not trusted"
        if "CERTIFICATE_VERIFY_FAILED" in str(exc):
            m = re.search(r"CERTIFICATE_VERIFY_FAILED\]\s*certificate verify failed:\s*([^(]+)", str(exc))
            return m.group(1).strip() if m else "not trusted"
        exc = exc.__cause__ or exc.__context__
    return None


def unreachable(label: str, url: str, env: str, exc: BaseException | None, hint: str = "") -> str:
    """The "could not reach" message, or, when the real cause is an untrusted HTTPS certificate,
    one that names the certificate and {env}_VERIFY_SSL instead of sending people to the URL."""
    reason = certificate_problem(exc)
    if reason:
        return (f"{label}: the HTTPS certificate at {url} isn't trusted ({reason}). "
                f"If it's self-signed, set {env}_VERIFY_SSL to false")
    return f"{label}: could not reach {url}. Check {env}_URL{hint}"


def warn_once(key: str, message: str) -> None:
    if _active.get(key) == message:
        return
    _active[key] = message
    logger.warning(shape(message))


def clear(key: str) -> None:
    if _active.pop(key, None) is not None:
        logger.warning(shape(f"{key}: connection OK again", "ok"))
