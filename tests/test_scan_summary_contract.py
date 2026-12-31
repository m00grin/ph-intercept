"""core.scan, exactly: the summary, the redaction, the shared lookups and their expiry.
Written from the mutmut survivors of 2026-11-24."""
import asyncio
import importlib
import sys
from unittest.mock import patch

import pytest


@pytest.fixture
def sc():
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    return importlib.import_module("core.scan")


def test_summary_every_field(sc):
    recs = [
        {"t": 5.0, "kind": "blocked", "client": "tv", "upstream": "z", "ms": 0, "cname": "c4"},
        {"t": 9.0, "kind": "cache", "client": "tv", "upstream": "y", "ms": 1, "cname": "c3"},
        {"t": None, "kind": "upstream", "client": "", "upstream": "y", "ms": -1, "cname": "c3"},
        {"kind": "upstream", "client": "pc", "upstream": "x", "ms": "x", "cname": "c2"},
        {"kind": "upstream", "client": "b", "upstream": "w", "ms": 0.5, "cname": "c1"},
        {"kind": "upstream", "client": "a", "upstream": "w", "cname": "c1"},
        {"kind": "upstream", "client": "e", "upstream": "w", "cname": "c1"},
        {"kind": "upstream", "client": None},
    ]
    out = sc.summarize({"records": recs, "more": 1, "since": 3.0, "matches": [{"label": "L", "allow": 1}, {}]})
    assert out == {
        "queries": {
            "total": 8, "more": True, "since": 3.0, "sampled": 8, "blocked": 1, "cache": 1, "upstream": 6,
            "last": 9.0,
            "upstreams": [["w", 3], ["y", 2], ["z", 1]],
            "reply_ms": 0.5,
            "cnames": [["c1", 3], ["c3", 2], ["c4", 1]],
            "clients": [["tv", 2], ["pc", 1], ["b", 1], ["a", 1]],
            "client_count": 5,
        },
        "matches": [
            {"label": "L", "url": "", "pattern": "", "comment": "", "note": "", "cname": "", "allow": True, "mine": False},
            {"label": "", "url": "", "pattern": "", "comment": "", "note": "", "cname": "", "allow": False, "mine": False},
        ],
    }
    out = sc.summarize({"records": [{"kind": "upstream", "ms": n} for n in (1, 1, 2)], "total": 50})
    assert out["queries"]["reply_ms"] == 1.33 and out["queries"]["total"] == 50 and out["queries"]["more"] is False
    assert out["queries"]["since"] is None
    assert sc.summarize({"records": [{"kind": "upstream", "ms": 0.5}]})["queries"]["reply_ms"] == 0.5
    assert sc.summarize({"records": [{"mine": 1}], "matches": [{"mine": 1}]})["matches"][0]["mine"] is True


def test_redaction(sc):
    with patch.object(sc, "HIDE_DOMAIN", True):
        out = sc.redact({"queries": {"cnames": [["c", 1]]},
                         "matches": [{"pattern": "p", "comment": "c", "cname": "n", "label": "L"}]})
        assert out == {"queries": {"cnames": []}, "matches": [{"pattern": "", "comment": "", "cname": "", "label": "L"}],
                       "hidden": True}
        assert sc.redact({"queries": {}}) == {"queries": {}, "hidden": True}


def test_run_passes_the_client_and_fills_an_empty_answer(sc):
    seen = []

    async def fetch(c, d):
        seen.append((c, d))
        return None
    assert asyncio.run(sc._run(fetch, "C", "a")) == {"error": "no answer"} and seen == [("C", "a")]


def test_lookups_are_shared_case_blind_and_expire_exactly(sc):
    calls = []

    async def fetch(c, d):
        calls.append(d)
        return {"records": []}
    clock = [100.0]

    async def main():
        with patch.object(sc.time, "monotonic", lambda: clock[0]):
            await sc.scan(1, fetch, "C", "A.example")
            await sc.scan(1, fetch, "C", "a.EXAMPLE")
            assert len(calls) == 1
            clock[0] = 100.0 + sc.TTL
            await sc.scan(1, fetch, "C", "a.example")
            assert len(calls) == 2
    asyncio.run(main())


def test_full_cache_drops_only_expired_finished_lookups(sc):
    async def fetch(c, d):
        return {"records": []}
    clock = [1000.0]

    async def main():
        loop = asyncio.get_running_loop()
        pending = loop.create_future()
        done = loop.create_future()
        done.set_result({})
        with patch.object(sc.time, "monotonic", lambda: clock[0]):
            for n in range(sc._MAX_CACHED - 3):
                sc._cache[(1, f"live{n}")] = (2000.0, done)
            sc._cache[(1, "expired-done")] = (1000.0, done)
            sc._cache[(1, "expired-pending")] = (900.0, pending)
            sc._cache[(1, "fresh-done")] = (1000.5, done)
            assert len(sc._cache) == sc._MAX_CACHED
            await sc.scan(1, fetch, "C", "new.example")
            assert (1, "expired-done") not in sc._cache
            assert (1, "expired-pending") in sc._cache and (1, "fresh-done") in sc._cache
            sc._cache.clear()
            for n in range(sc._MAX_CACHED - 1):
                sc._cache[(1, f"x{n}")] = (900.0, done)
            await sc.scan(1, fetch, "C", "other.example")
            assert len(sc._cache) == sc._MAX_CACHED
        pending.cancel()
    asyncio.run(main())


def test_a_failure_evicted_meanwhile_is_left_alone(sc):
    async def fetch(c, d):
        sc._cache.clear()
        return {"error": "down"}
    assert asyncio.run(sc.scan(1, fetch, "C", "a.example")) == {"error": "down"}


def test_hidden_domains_need_a_token(sc):
    with patch.object(sc, "HIDE_DOMAIN", True):
        assert sc.resolve("a.example") is None
