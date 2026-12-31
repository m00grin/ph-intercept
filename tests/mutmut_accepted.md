# Surviving mutants accepted for 1.7.2 (reviewed 2026-12-15)

First real mutmut run of the release: earlier runs never tested a mutant (the mutants/ copy lacked
docs/, and mutmut exits 0 when it can't collect stats). Both are fixed (setup.cfg also_copy, run.py
fails on "failed to collect stats"). 16 survivors were real test gaps and are now killed by new tests in
tests/test_gzip_static.py. The rest, each reviewed with `mutmut show`:

- ResponseHeaderMiddleware.__call__ (12): 10 header-name case changes (MutableHeaders is
  case-insensitive); `started = None` (falsy like False); `receive=None` for the 403/413/500 responses,
  which never read it.
- _GzipStaticFiles._compress (3): compresslevel default/7 and mtime=1: speed only, output still correct
  and repeatable.
- _GzipStaticFiles.get_response (9): 6 header-name case changes; 2 operator swaps in the guard that the
  /static mount can't reach (it only returns 200 FileResponses with a stat_result, other responses have
  no stat_result); Accept-Encoding default "XXXX" (still no gzip).
- core.pihole query_poller / query_p2_poller (5 each), core.adguard _poll_tick (13): defaults for fields
  Pi-hole and AdGuard always send (time, client, reason, cached), in lines unchanged since 1.7.1. Not
  introduced by 1.7.2; for the 2.0 coverage work.
