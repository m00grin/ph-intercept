"""Settings and URLs: the whole of core/config.py re-read under a fuzzed environment, then the URL
helpers alone. Rules: startup never raises, RETURN_URL never becomes a script link (checked against a
separate reading of the WHATWG URL rules, not the app's own), and a password in a URL never reaches a
dashboard link or a log line."""
import importlib
import io
import logging
import re
import sys

import atheris

import _common as C

S, cfg = C.load("core.settings", "core.config")

NAMES = ("PROVIDER", "BLOCKER_URL", "BLOCKER_TYPE", "BLOCKER_PASSWORD", "BLOCKER_TOKEN", "BLOCKER_USERNAME",
         "BLOCKER_VERIFY_SSL", "BLOCKER_DASHBOARD", "BLOCKER2_URL", "BLOCKER2_TYPE", "BLOCKER2_PASSWORD",
         "PIHOLE_URL", "PIHOLE2_URL", "ADGUARD_URL", "ADGUARD2_URL", "TECHNITIUM_URL", "TECHNITIUM2_URL",
         "BLOCKY_URL", "BLOCKY2_URL", "BLOCKY_DASHBOARD", "BLOCKY2_DASHBOARD", "RETURN_URL", "BG_IMAGE",
         "BG_MODE", "SKY_PRESET", "HIDE_DOMAIN", "IGNORE_DOMAINS", "BLOCKER_IGNORE_CLIENTS",
         "BLOCKER_PASSWORD_FILE", "PIHOLE_PASSWORD_FILE", "PIHOLE_VERIFY_SSL", "READ_ONLY")
URL_NAMES = [n for n in NAMES if n.endswith("_URL")]
SECRET = "Pw7xQ9secret"
WORDS = ("http://", "https://", "javascript:", "JaVa\tScRiPt:", "data:", "vbscript:", "blob:", "\x00", " ", "\t",
         "\n", "@", ":", "/", "?", "#", "[", "]", "[::1]", "%40", "CHANGE.ME", ":53", ":8053", "/admin", "/api",
         "/control", "/login.html", "pihole", "adguard", "technitium", "blocky", "telltale", "true", "false", "h.invalid")
SCRIPT = {"javascript", "vbscript", "data", "blob"}

log_buf = io.StringIO()
_h = logging.StreamHandler(log_buf)
logging.getLogger().addHandler(_h)
logging.getLogger("ph-intercept").addHandler(_h)
FAKE_SECRET_FILE = C.SCRATCH / "secret.txt"
FAKE_SECRET_FILE.write_text("fuzz-file-secret\n")


def text(fdp, n=40):
    out = ""
    for _ in range(fdp.ConsumeIntInRange(0, 6)):
        out += WORDS[fdp.ConsumeIntInRange(0, len(WORDS) - 1)] if fdp.ConsumeIntInRange(0, 2) \
            else fdp.ConsumeUnicodeNoSurrogates(fdp.ConsumeIntInRange(0, 8))
    return out[:n * 2]


def browser_scheme(url: str):
    """The scheme a browser gives this URL (WHATWG URL parser, by hand): leading and trailing C0
    controls and spaces are trimmed, tabs and newlines anywhere are removed, then the scheme is an
    ASCII letter followed by letters, digits, +, -, or . up to the first ':'."""
    s = url.strip("".join(chr(c) for c in range(0x21)))
    s = s.replace("\t", "").replace("\n", "").replace("\r", "")
    if not s or not ("a" <= s[0].lower() <= "z"):
        return None
    for i, ch in enumerate(s):
        if ch == ":":
            return s[:i].lower()
        if not (ch.isascii() and (ch.isalnum() or ch in "+-.")):
            return None
    return None


def test_one(data: bytes):
    fdp = atheris.FuzzedDataProvider(data)
    env = {}
    for _ in range(fdp.ConsumeIntInRange(0, 8)):
        name = NAMES[fdp.ConsumeIntInRange(0, len(NAMES) - 1)]
        if name.endswith("_FILE"):
            env[name] = fdp.PickValueInList([str(FAKE_SECRET_FILE), str(C.SCRATCH / "missing"), ""])
        elif name in URL_NAMES and fdp.ConsumeBool():
            env[name] = (fdp.PickValueInList(["http://", "https://", ""]) + "fuzzuser:" + SECRET + "@"
                         + text(fdp, 20) + fdp.PickValueInList(["", "/api", "/control", "/admin/"]))
        else:
            env[name] = text(fdp)
    log_buf.seek(0)
    log_buf.truncate()
    which = fdp.ConsumeIntInRange(0, 2)
    if which == 0:
        # A real environment can't hold a NUL byte.
        C.setup_env({**{k: v.replace("\x00", "") for k, v in env.items()}, "LOG_LEVEL": "debug"})
        try:
            importlib.reload(cfg)   # an exception here is a startup crash: its own finding, by app line
        finally:
            C.setup_env()
        ret = browser_scheme(cfg.RETURN_URL)
        C.check(ret not in SCRIPT, f"RETURN_URL is a {ret} link")
        C.check(cfg.BG_IMAGE == "" or cfg.BG_IMAGE.startswith("/") or browser_scheme(cfg.BG_IMAGE) in ("http", "https"),
                "BG_IMAGE is not http(s) or a path")
        dashboards = [v for k, v in vars(cfg).items() if k.endswith("_DASHBOARD") and isinstance(v, str)]
        # Only URLs a side can use (http or https); BLOCKY*_DASHBOARD is shown as given, by design.
        usable = any(v.startswith(("http://", "https://")) and SECRET in v for k, v in env.items() if k in URL_NAMES)
        if usable and not any(SECRET in env.get(n, "") for n in ("BLOCKY_DASHBOARD", "BLOCKY2_DASHBOARD")):
            for d in dashboards:
                C.check(SECRET not in d, "a URL password in a dashboard link")
        C.check(SECRET not in log_buf.getvalue(), "a URL password in the log")
        for side in cfg.SIDES.values():
            C.check(side.style in ("new", "legacy"), "side style")
            C.check(side.provider in (None, *S.PROVIDERS), "side provider")
    elif which == 1:
        raw = text(fdp, 60)
        out = cfg._return_url(raw)
        C.check(browser_scheme(out) not in SCRIPT, "RETURN_URL is a script link")
        C.check(browser_scheme(raw) not in SCRIPT or out == "", "a script RETURN_URL kept")
        C.check(cfg._browser_url(out) == out, "browser URL not stable")
    else:
        raw = text(fdp, 60)
        try:
            r = S.root_url(raw)
        except ValueError:
            return   # urlsplit refuses it; whether startup copes is the reload branch's rule
        C.check(S.root_url(r) == r, "root_url not stable")
        shown = S.display_url(raw)
        if "@" in raw:
            C.check(shown.count("@") <= raw.count("@"), "display_url added an @")


if __name__ == "__main__":
    C.main(test_one, "settings")
