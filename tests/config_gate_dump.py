"""Dump how a given env resolves: every config value plus what app.py wires up.

Run as: python config_gate_dump.py <repo_root> <cases.json>  -> JSON on stdout.
Used by test_config_gate.py to compare a branch against develop."""
import importlib, inspect, json, os, re, sys
from unittest.mock import patch

root, cases_path = sys.argv[1], sys.argv[2]
sys.path.insert(0, root)
os.chdir(root)
cases = json.load(open(cases_path))
WIRED = ["get_stats", "toggle_blocking", "trigger_filter_update", "query_poller", "add_ws_client",
         "remove_ws_client", "reset_watermark", "drop_session", "get_p2_stats", "toggle_p2_blocking",
         "trigger_p2_gravity_update", "query_p2_poller", "add_p2_ws_client", "remove_p2_ws_client",
         "reset_p2_watermark", "drop_p2_session", "_DASHBOARD", "_VERIFY_SSL", "PROVIDER",
         "TWO_PLAYER_LOCAL_CONFIGURED", "P2_DASHBOARD", "P2_VERIFY_SSL"]


def norm(v):
    if isinstance(v, re.Pattern):
        return ["re", v.pattern, v.flags]
    if callable(v):
        fetch = getattr(getattr(v, "__self__", None), "_fetch", None)   # shared stats wraps the provider's fetch
        v = inspect.unwrap(fetch or v)
        return ["fn", getattr(v, "__module__", "?"), getattr(v, "__qualname__", "?")]
    if isinstance(v, (set, frozenset)):
        return ["set", sorted(norm(x) if not isinstance(x, str) else x for x in v)]
    if isinstance(v, (list, tuple)):
        return [norm(x) for x in v]
    if isinstance(v, dict):
        return {str(k): norm(x) for k, x in v.items()}
    return v if isinstance(v, (str, int, float, bool, type(None))) else repr(v)


out = {}
for name, env in cases.items():
    for m in [k for k in sys.modules if k == "app" or k == "core" or k.startswith("core.")]:
        del sys.modules[m]
    with patch.dict(os.environ, env, clear=True):
        cfg = importlib.import_module("core.config")
        app = importlib.import_module("app")
    out[name] = {
        "config": {k: norm(getattr(cfg, k)) for k in dir(cfg) if k.isupper() or (k.startswith("_") and k[1:].isupper())},
        "app": {k: norm(getattr(app, k)) for k in WIRED if hasattr(app, k)},
        "routes": sorted(f"{r.path}:{sorted(getattr(r, 'methods', None) or [])}" for r in app.app.routes),
    }
print(json.dumps(out, sort_keys=True))
