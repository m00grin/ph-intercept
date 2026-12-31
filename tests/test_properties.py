"""Rules that hold for every input, checked with Hypothesis.
The fast profile runs 60 fixed-seed examples per rule; PH_HYPOTHESIS=deep runs 3,000 random ones."""
import asyncio
import importlib
import json
import os
import re
import string
import sys
from unittest.mock import patch

import httpx
from hypothesis import assume, example, given, strategies as st


def _load(*names):
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    env = {"RETURN_URL": "", "BG_IMAGE": "", "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle",
           "PIHOLE2_URL": "http://p2/api", "ADGUARD2_URL": "http://a2/control"}
    with patch.dict(os.environ, env, clear=True):
        return [importlib.import_module(n) for n in names]


ph, ag, tc, bl, sc, rd, cfg, S, banner, fo = _load(
    "core.pihole", "core.adguard", "core.technitium", "core.blocky", "core.scan", "core.redact",
    "core.config", "core.settings", "core.banner", "core.fanout")

# JSON-like values, the shapes an ad-blocker (or something pretending to be one) can send.
json_values = st.recursive(
    st.none() | st.booleans() | st.integers(-2**40, 2**40) | st.floats(allow_nan=False) | st.text(max_size=30),
    lambda kids: st.lists(kids, max_size=4) | st.dictionaries(st.text(max_size=12), kids, max_size=5),
    max_leaves=20)
EVENT_KEYS = {"domain", "status", "source", "client"}


def check_event(e, hide_client=False):
    if e is None:
        return
    assert set(e) == EVENT_KEYS
    assert e["status"] in ("blocked", "allowed") and e["source"] in ("blocked", "cache", "upstream")
    assert (e["status"] == "blocked") == (e["source"] == "blocked")
    assert isinstance(e["domain"], str) and e["domain"]
    assert isinstance(e["client"], str)
    if hide_client:
        assert e["client"] == ""


# ── Events from every provider ────────────────────────────────────────────────

pihole_rows = st.fixed_dictionaries({}, optional={
    "time": st.floats(0, 2e9, allow_nan=False), "domain": st.text(max_size=40) | st.none(),
    "name": st.text(max_size=20), "status": st.integers(-5, 30) | st.text(max_size=12) | st.none(),
    "client": json_values})


# Finding 1 (see the xfail test below) is kept out of the general rule.
_real_pihole_rows = pihole_rows.filter(lambda r: r.get("domain") or r.get("name", "unknown"))


@given(st.lists(_real_pihole_rows, max_size=30))
def test_pihole_poller_events_are_well_formed(rows):
    sent = []

    async def bcast(events):
        sent.extend(events)
    ticks = []
    real_sleep = asyncio.sleep

    async def sleep(d):
        ticks.append(d)
        if len(ticks) > 2:
            raise asyncio.CancelledError
        await real_sleep(0)

    class C:
        async def get(self, *a, **k):
            return httpx.Response(200, json={"queries": rows})

    async def ok(c):
        return True

    async def main():
        ph._pihole_last_q_time = 1e-9
        ph._pihole_ws_clients.add("w")
        try:
            with patch.object(ph, "_pihole_ensure_auth", ok), patch.object(ph, "_broadcast", bcast), \
                    patch("asyncio.sleep", sleep):
                try:
                    await ph.query_poller(C())
                except asyncio.CancelledError:
                    pass
        finally:
            ph._pihole_ws_clients.clear()
    asyncio.run(main())
    assert len(sent) <= 20
    for e in sent:
        check_event(e)


adguard_rows = st.fixed_dictionaries({}, optional={
    "time": st.just("2026-11-23T05:00:00.5Z") | st.text(max_size=30),
    "question": st.fixed_dictionaries({}, optional={"name": st.text(min_size=1, max_size=40)}),
    "reason": st.sampled_from(sorted(ag._BLOCKED_REASONS) + ["NotFilteredNotFound", ""]) | st.text(max_size=10),
    "cached": st.booleans(), "client": st.text(max_size=15),
    "client_info": st.fixed_dictionaries({}, optional={"name": st.text(max_size=10) | st.none()})})


@given(st.lists(adguard_rows, max_size=30))
def test_adguard_poll_events_are_well_formed(rows):
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"data": rows})))
    wm, events = asyncio.run(ag._poll_tick(client, "http://ag/control", None, 1.0))
    assert isinstance(wm, float) and wm >= 1.0 or wm == 1.0
    for e in events or []:
        check_event(e)
    assert events is None or len(events) <= 20


@given(st.fixed_dictionaries({}, optional={
    "qname": st.text(max_size=40) | st.none(), "clientIpAddress": st.text(max_size=15) | st.none(),
    "responseType": json_values, "timestamp": json_values, "answer": json_values}))
def test_technitium_events_are_well_formed(entry):
    check_event(tc._entry_to_event(entry, tc._p1))


blocky_lines = st.binary(max_size=400) | st.lists(
    st.text(st.characters(blacklist_characters="\t\n\r"), max_size=15), min_size=8, max_size=11).map(
    lambda cols: "\t".join(cols).encode("utf-8", "surrogatepass"))


@example(b"t\t10.0.0.1\tpc\t1\tr\ta.example.\tA\tNOERROR\tRESOLVED")
@given(blocky_lines)
def test_blocky_any_log_line_parses_or_is_skipped(line):
    row = bl._row(line)
    assert row is None or len(row) >= bl._MIN_COLS
    if row is not None:
        check_event(bl._row_to_event(row, bl._p1))


# ── Times ─────────────────────────────────────────────────────────────────────

@given(st.text(max_size=40) | st.none() | st.integers())
def test_time_parsers_never_raise(s):
    assert isinstance(ag._parse_time(s if isinstance(s, str) else ""), float)
    t = tc._iso_time(s)
    assert t is None or isinstance(t, float)
    if isinstance(s, str):
        n = bl._naive_time(s)
        assert n is None or isinstance(n, int)


@given(st.floats(0, 10**7, allow_nan=False))
def test_elapsed_reads_like_a_duration(seconds):
    out = banner.elapsed(seconds)
    assert re.fullmatch(r"\d+ s|\d+ min( \d+ s)?", out)


# ── Privacy and safety ────────────────────────────────────────────────────────

domains = st.from_regex(r"[a-z0-9][a-z0-9.-]{0,20}[g-z][a-z0-9.-]{0,20}", fullmatch=True)


@given(domains)
def test_hidden_domains_become_opaque_tokens(d):
    with patch.object(rd, "HIDE_DOMAIN", True), patch.object(sc, "HIDE_DOMAIN", True):
        token = rd.public_domain(d)
        assert re.fullmatch(r"[0-9a-f]{16}", token) and d not in token
        assert rd.public_domain(d.upper()) == token and rd.real_domain(token) == d.upper()
        assert sc.resolve(token) == d.upper()
        assert sc.resolve(d) is None


userinfo_chars = string.ascii_letters + string.digits + "!$&'()*+,;=%-._~@:"


@given(st.text(userinfo_chars, min_size=1, max_size=12), st.text(userinfo_chars, min_size=6, max_size=20),
       st.from_regex(r"[a-z]{1,10}(\.[a-z]{2,5})?(:\d{2,5})?", fullmatch=True), st.sampled_from(["", "/api", "/control"]))
def test_display_url_never_shows_a_password(user, password, host, path):
    assume(password not in host + path and "@" not in user and ":" not in user)
    shown = S.display_url(f"http://{user}:{password}@{host}{path}")
    assert password not in shown and shown == f"http://{host}{path}"


script_word = st.sampled_from(["javascript", "vbscript", "data", "blob"])   # written out, not read from the code
noise = st.text("\t\n\r", max_size=2)


@given(script_word, st.lists(noise, min_size=10, max_size=10), st.text("\x00\x01\x1f ", max_size=3),
       st.lists(st.booleans(), min_size=10, max_size=10), st.text(max_size=20))
def test_return_url_never_lets_a_script_through(word, gaps, lead, upper, rest):
    mixed = "".join((c.upper() if u else c) + g for c, u, g in zip(word, upper, gaps))
    assert cfg._return_url(f"{lead}{mixed}:{rest}") == ""


@given(st.text(max_size=60))
def test_return_url_output_is_never_a_script_scheme(raw):
    out = cfg._return_url(raw)
    m = re.match(r"([A-Za-z][A-Za-z0-9+.-]*):", cfg._browser_url(out))
    assert not (m and m.group(1).lower() in ("javascript", "vbscript", "data", "blob"))
    assert cfg._browser_url(out) == out


@given(st.text(max_size=60), st.text(string.digits + string.ascii_letters + string.punctuation, max_size=60))
def test_url_clean_up_is_stable(raw, typed):
    once = cfg._browser_url(raw)
    assert cfg._browser_url(once) == once
    assert not any(c in once for c in "\t\n\r")
    # typed has no whitespace: a space inside a URL is finding 3 below
    r = S.root_url(typed)
    assert S.root_url(r) == r


# ── Scan summary ──────────────────────────────────────────────────────────────

records = st.lists(st.fixed_dictionaries({}, optional={
    "t": st.floats(0, 2e9, allow_nan=False) | st.none(), "kind": st.sampled_from(["blocked", "cache", "upstream", "x"]),
    "client": st.sampled_from("abcdefg") | st.text(max_size=6) | st.none(),
    "upstream": st.sampled_from("abcde") | st.text(max_size=6), "cname": st.sampled_from("abcde") | st.text(max_size=6),
    "ms": st.floats(-10, 1e5, allow_nan=False) | st.none() | st.text(max_size=3)}), max_size=40)


@example([{"client": c, "upstream": c, "cname": c} for c in "abcdef"], None, False, False)
@given(records, st.integers(0, 10**6) | st.none(), st.booleans(), st.booleans())
def test_scan_summary_is_consistent(recs, total, hide_client, hide_domain):
    with patch.object(sc, "HIDE_CLIENT", hide_client), patch.object(sc, "HIDE_DOMAIN", hide_domain):
        full = sc.summarize({"records": recs, "total": total, "matches": [{"pattern": "p", "cname": "c"}]})
        before = json.dumps(full, sort_keys=True)
        out = sc.view(full)
        # The cached full result is shared by every tab: a locked browser's copy never changes it,
        # and an unlocked one gets it whole.
        assert json.dumps(full, sort_keys=True) == before and sc.view(full, admin=True) is full
    q = out["queries"]
    assert q["sampled"] == len(recs) and q["total"] == (len(recs) if total is None else total)
    assert q["blocked"] + q["cache"] + q["upstream"] <= q["sampled"]
    assert q["client_count"] <= q["sampled"]
    distinct = lambda key: len({r.get(key) for r in recs if r.get(key)})
    assert len(q["clients"]) == (0 if hide_client else min(4, distinct("client")))
    assert len(q["upstreams"]) == min(3, distinct("upstream"))
    assert len(q["cnames"]) == (0 if hide_domain else min(3, distinct("cname")))
    good = [r["ms"] for r in recs if r.get("kind") == "upstream" and isinstance(r.get("ms"), (int, float)) and r["ms"] >= 0]
    if good:
        assert min(good) - 0.01 <= q["reply_ms"] <= max(good) + 0.01
    else:
        assert q["reply_ms"] is None
    if hide_client:
        assert q["clients"] == []
    if hide_domain:
        assert q["cnames"] == [] and out["hidden"] is True and out["matches"][0]["pattern"] == ""


# ── Live events stay one frame each ───────────────────────────────────────────

@given(st.lists(st.fixed_dictionaries({"domain": st.text(max_size=30), "client": st.text(max_size=10)}),
                min_size=1, max_size=5))
def test_live_event_payloads_never_break_a_frame(events):
    inst = bl._Instance("Blocky", "BLOCKY", "http://b", "/x")
    q = asyncio.Queue()
    inst.ws_clients.add(q)
    asyncio.run(bl._broadcast(inst, events))
    payload = q.get_nowait()
    frame = f"data: {payload}\n\n"
    assert "\n" not in payload and "\r" not in payload and frame.count("\n\n") == 1
    assert json.loads(payload) == events


# ── HIDE_CLIENT / HIDE_DOMAIN per browser (ADMIN_KEY) ─────────────────────────

live_events = st.lists(st.fixed_dictionaries({
    "domain": st.text(max_size=30), "client": st.text(max_size=12),
    "status": st.sampled_from(["blocked", "allowed"]), "source": st.sampled_from(["blocked", "cache", "upstream"])}),
    min_size=1, max_size=8)


@given(live_events, st.booleans(), st.booleans())
def test_a_locked_tab_never_gets_what_the_compose_hides(events, hide_client, hide_domain):
    locked, unlocked = asyncio.Queue(), asyncio.Queue()
    clients = {locked, unlocked}
    with patch.object(fo, "HIDE_CLIENT", hide_client), patch.object(fo, "HIDE_DOMAIN", hide_domain), \
            patch.object(rd, "HIDE_DOMAIN", hide_domain):
        fo.ADMIN_QUEUES.add(unlocked)
        try:
            fo.send(clients, events)
        finally:
            fo.ADMIN_QUEUES.discard(unlocked)
    assert json.loads(unlocked.get_nowait()) == events
    got = json.loads(locked.get_nowait())
    assert len(got) == len(events)
    for sent, real in zip(got, events):
        assert set(sent) == set(real)
        assert (sent["status"], sent["source"]) == (real["status"], real["source"])
        assert sent["client"] == ("" if hide_client else real["client"])
        if hide_domain:
            assert re.fullmatch(r"[0-9a-f]{16}", sent["domain"]) and rd.real_domain(sent["domain"]) == real["domain"]
        else:
            assert sent["domain"] == real["domain"]
    assert clients == {locked, unlocked} and not fo.ADMIN_QUEUES


@given(live_events, st.booleans(), st.booleans(), st.integers(1, 6), st.integers(0, 6))
def test_every_tab_gets_one_copy_packed_once_per_version(events, hide_client, hide_domain, n_locked, n_unlocked):
    tabs = [asyncio.Queue() for _ in range(n_locked + n_unlocked)]
    with patch.object(fo, "HIDE_CLIENT", hide_client), patch.object(fo, "HIDE_DOMAIN", hide_domain), \
            patch.object(rd, "HIDE_DOMAIN", hide_domain), patch.object(fo.json, "dumps", wraps=json.dumps) as dumps:
        fo.ADMIN_QUEUES.update(tabs[n_locked:])
        try:
            fo.send(set(tabs), events)
        finally:
            fo.ADMIN_QUEUES.clear()
    payloads = [t.get_nowait() for t in tabs]
    assert all(t.empty() for t in tabs)
    assert len(set(payloads[:n_locked])) == 1 and len(set(payloads[n_locked:])) <= 1
    hiding = hide_client or hide_domain
    assert dumps.call_count == (2 if hiding and n_unlocked else 1)


# ── Settings ──────────────────────────────────────────────────────────────────

setting_names = st.sampled_from([
    "PROVIDER", "BLOCKER_URL", "BLOCKER_TYPE", "BLOCKER_PASSWORD", "BLOCKER_TOKEN", "BLOCKER_USERNAME",
    "BLOCKER2_URL", "BLOCKER2_TYPE", "PIHOLE_URL", "ADGUARD_URL", "TECHNITIUM_URL", "BLOCKY_URL",
    "PIHOLE2_URL", "BLOCKER_VERIFY_SSL", "BLOCKER_DASHBOARD"])


@given(st.dictionaries(setting_names, st.text(max_size=30), max_size=8))
def test_any_settings_resolve_without_crashing(env):
    r = S.resolve(env)
    assert set(r.sides) == {1, 2}
    for side in r.sides.values():
        assert side.style in ("new", "legacy")
        assert side.provider in (None, *S.PROVIDERS)
        assert side.error is None or isinstance(side.error, str)


# ── Findings from Hypothesis (fixed 2026-11-24) ──────────────────────────────

import pytest  # noqa: E402


# Fixed 2026-11-24. Finding 1: a Pi-hole row without a domain and an empty name gives a ship with no name
def test_finding_pihole_empty_name_falls_back_to_unknown():
    rows = [{"time": 1.0, "name": ""}]
    sent = []

    async def bcast(events):
        sent.extend(events)
    ticks = []
    real_sleep = asyncio.sleep

    async def sleep(d):
        ticks.append(d)
        if len(ticks) > 2:
            raise asyncio.CancelledError
        await real_sleep(0)

    class C:
        async def get(self, *a, **k):
            return httpx.Response(200, json={"queries": rows})

    async def ok(c):
        return True

    async def main():
        ph._pihole_last_q_time = 1e-9
        ph._pihole_ws_clients.add("w")
        try:
            with patch.object(ph, "_pihole_ensure_auth", ok), patch.object(ph, "_broadcast", bcast), \
                    patch("asyncio.sleep", sleep):
                try:
                    await ph.query_poller(C())
                except asyncio.CancelledError:
                    pass
        finally:
            ph._pihole_ws_clients.clear()
    asyncio.run(main())
    assert sent[0]["domain"] == "unknown"


# Fixed 2026-11-24. Finding 2: a Technitium entry whose qname isn't text passes it on unchanged
def test_finding_technitium_non_text_name():
    e = tc._entry_to_event({"qname": [None]}, tc._p1)
    assert isinstance(e["domain"], str)


# Fixed 2026-11-24. Finding 1b: an AdGuard row with an empty question name gives a ship with no name
def test_finding_adguard_empty_name():
    rows = [{"time": "2026-11-23T05:00:00.5Z", "question": {"name": ""}}]
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"data": rows})))
    _, events = asyncio.run(ag._poll_tick(client, "http://ag/control", None, 1.0))
    assert events[0]["domain"] == "unknown"


# Fixed 2026-11-24. Finding 3 (cosmetic): root_url leaves a space that sits before a trailing slash
def test_finding_root_url_space_before_slash():
    assert S.root_url("http://h/a /") == "http://h/a"
