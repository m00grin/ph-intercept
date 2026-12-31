"""Frontend output safety, statically: every place the page could turn text into
markup or code is listed here, and nothing else may exist.

Domains, clients, and stats are drawn on the canvas, which can't run markup, so
the DOM sinks are few. Each allowed one is pinned by its exact line, with why
it's safe; a new sink, or an edit to an allowed one, fails until it's reviewed.
The browser-tier companion (test_browser_output_safety) feeds hostile data
through the real page.
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FILES = sorted([*ROOT.glob("static/js/**/*.js"), *ROOT.glob("templates/*.html")])

SINKS = re.compile(
    r"\.innerHTML\s*[+]?=|\.outerHTML\s*=|insertAdjacentHTML|document\.write|\beval\s*\(|new\s+Function\b"
    r"|set(?:Timeout|Interval)\s*\(\s*['\"`]|\.srcdoc\b|setAttribute\(\s*['\"](?:on\w+|href|src)['\"]"
    r"|\blocation(?:\.href)?\s*=|\.src\s*=|\.href\s*=|window\.open\s*\(|\.cssText\s*=|backgroundImage\s*="
)

ALLOWED = {
    ("static/js/sound/sound.js", "const s = document.createElement('script'); s.src = src; s.onload = res; s.onerror = rej; document.head.appendChild(s);"):
        "called only with the sound engine's own fixed same-origin files plus the URL-encoded version",
    ("static/js/settings.js", "s.src = SOUND_SRC;"):
        "fixed same-origin path to sound.js; only the template's version number varies, URL-encoded",
    ("static/js/ships.js", "const css = document.createElement('link'); css.rel = 'stylesheet'; css.href = '/static/css/hangar.css?v=' + HANGAR_V;"):
        "fixed same-origin path to hangar.css; only the template's version number varies, URL-encoded",
    ("static/js/ships.js", "const add = src => new Promise((ok, no) => { const el = document.createElement('script'); el.src = src; el.onload = ok; el.onerror = no; document.head.appendChild(el); });"):
        "called only with the fixed same-origin hangar-store.js and hangar.js paths plus the URL-encoded version",
    ("static/js/hangar.js", "const a = h('a'); a.href = URL.createObjectURL(blob);"):
        "hangar EXPORT: a blob: URL the page made itself from the ship's JSON, revoked a second later",
    ("static/js/game.js", "if (PROVIDER_ICON) _phIcon.src = PROVIDER_ICON;"): "icon from a fixed per-provider table",
    ("static/js/scan.js", "img.src = source.icon; img.alt = ''; img.draggable = false;"):
        "scan panel icon: game.js passes PROVIDER_ICON / P2_PROVIDER_ICON from the fixed per-provider table",
    ("static/js/game.js", "if (_p2Icon !== _phIcon && P2_PROVIDER_ICON) _p2Icon.src = P2_PROVIDER_ICON;"):
        "icon from a fixed per-provider table",
    ("static/js/game.js", "if (url && /^https?:\\/\\//i.test(url)) window.open(url, '_blank', 'noopener,noreferrer');"):
        "dashboard link: http(s) only, no opener",
    ("static/js/game.js", "if (url2 && /^https?:\\/\\//i.test(url2)) window.open(url2, '_blank', 'noopener,noreferrer');"):
        "player 2 dashboard link: http(s) only, no opener",
    ("static/js/game.js", "veil.style.cssText = 'position:fixed;inset:0;background:#000;opacity:0;transition:opacity 180ms linear;z-index:9999;pointer-events:none;';"):
        "fixed style",
    ("static/js/splash.js", "el.style.cssText = 'position:fixed;inset:0;width:100%;height:100%;z-index:200;pointer-events:none;';"):
        "fixed style",
    ("static/js/game.js", "veil.addEventListener('transitionend', () => { window.location.href = ret; }, { once: true });"):
        "RETURN_URL: script schemes refused by the server and again just above",
    ("templates/index.html", "document.getElementById('bg-image').style.backgroundImage = 'url(\"' + _img.replace(/[\"'\\\\]/g, encodeURIComponent) + '\")';"):
        "BG_IMAGE: http(s) or a path only, quotes and backslashes encoded",
    ("templates/index.html", "l.rel = 'preload'; l.href = '/static/stars-lite.json'; l.as = 'fetch'; l.type = 'application/json'; l.crossOrigin = 'anonymous';"):
        "fixed same-origin path to the star data, preloaded only when the page opens on the starfield",
}


def found() -> dict:
    out = {}
    for f in FILES:
        rel = f.relative_to(ROOT).as_posix()
        for n, line in enumerate(f.read_text().splitlines(), 1):
            if SINKS.search(line) and not line.strip().startswith("//"):
                out.setdefault((rel, line.strip()), []).append(n)
    return out


def test_no_unreviewed_sinks():
    new = {f"{k[0]}:{v[0]}: {k[1][:140]}" for k, v in found().items() if k not in ALLOWED}
    assert not new, "new DOM sink(s); review and add to ALLOWED with the reason it's safe:\n" + "\n".join(sorted(new))


def test_every_allowed_sink_still_exists():
    gone = [k for k in ALLOWED if k not in found()]
    assert not gone, f"allowed sink(s) no longer in the code; drop them from ALLOWED: {gone}"


def test_the_scanner_catches_sinks():
    for line in ["el.innerHTML = x;", "el.innerHTML += x;", "document.write(x)", "eval(s)", "new Function(s)",
                 "setTimeout('go()', 1)", "a.setAttribute('onclick', s)", "location = u", "img.src = u",
                 "el.insertAdjacentHTML('beforeend', s)", "f.srcdoc = s", "window.open(u)"]:
        assert SINKS.search(line), line


def test_2p_error_is_set_as_text():
    # The server's 2-player error is shown with textContent (settings.js builds the window with
    # createElement only), so it can never become markup.
    src = (ROOT / "static/js/settings.js").read_text()
    assert "error.textContent = err;" in src
    assert "innerHTML" not in src and "insertAdjacentHTML" not in src


@pytest.mark.parametrize("path", [p for p in FILES if p.suffix == ".html"], ids=lambda p: p.name)
def test_templates_never_switch_escaping_off(path):
    text = path.read_text()
    assert "|safe" not in text.replace(" ", "") and "autoescape false" not in text and "Markup(" not in text


def test_jinja_autoescapes_the_page():
    from starlette.templating import Jinja2Templates
    t = Jinja2Templates(directory=ROOT / "templates")
    assert t.env.autoescape is True or t.env.autoescape("index.html")


def test_canvas_text_is_shortened_before_drawing():
    # Domains and clients reach the canvas and the explosion fragments only through these cuts.
    js = (ROOT / "static/js/game.js").read_text()
    for cut in ("e.domain.length > 32 ? '…' + e.domain.slice(-30)", "e.domain.length > 26 ? '…' + e.domain.slice(-24)",
                "e.client.length > 32 ? '…' + e.client.slice(-30)", "domain.length > 32 ? '…' + domain.slice(-30)"):
        assert cut in js, cut
    uncut = re.findall(r"fillText\((?:e\.)?(?:domain|client)\b", js)
    assert not uncut, uncut
