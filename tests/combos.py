"""Pairwise settings combinations from tests/combos.yaml, and how each becomes an environment.

Deterministic: the same yaml always gives the same list. Greedy pairwise: each new
combination is the candidate (from a fixed-seed pool) that covers the most pairs not
yet covered, until every allowed pair is covered once."""
import itertools
import random
from pathlib import Path

import yaml

SPEC = yaml.safe_load((Path(__file__).parent / "combos.yaml").read_text())
DIMS = SPEC["dimensions"]
NAMES = list(DIMS)

CREDS = {
    "pihole": {"plain", "file"},
    "adguard": {"plain", "file", "userpass"},
    "technitium": {"token", "userpass", "totp", "file"},
    "blocky": {"none"},
    "telltale": {"token", "file"},
}


def allowed(c: dict) -> bool:
    """Combinations that can't exist are never generated (a partial combination is checked too)."""
    p1, p2, style, creds = c.get("p1"), c.get("p2"), c.get("style"), c.get("creds")
    if p1 and creds and creds not in CREDS[p1]:
        return False
    if style == "legacy" and p1 and p2 and p2 not in ("none", p1):
        return False   # the older names mirror PROVIDER on side 2
    if style == "mixed" and p1 and p2 and p2 != p1:
        return False   # the older side-2 names follow side 1's type (finding 4 in tests/test_combos.py)
    if style == "mixed" and p2 == "none":
        return False   # mixed needs a side 2
    return True


def _pairs(c):
    return {((a, c[a]), (b, c[b])) for a, b in itertools.combinations(NAMES, 2)}


def pairwise() -> list[dict]:
    rng = random.Random(SPEC["seed"])
    need = set()
    for a, b in itertools.combinations(NAMES, 2):
        for va in DIMS[a]:
            for vb in DIMS[b]:
                if allowed({a: va, b: vb}):
                    need.add(((a, va), (b, vb)))
    out = []
    while need:
        best, gain = None, -1
        for _ in range(300):
            seed_pair = rng.choice(sorted(need))
            c = {k: v for k, v in seed_pair}
            for name in NAMES:
                if name not in c:
                    opts = [v for v in DIMS[name] if allowed({**c, name: v})]
                    c[name] = rng.choice(opts)
            if not allowed(c):
                continue
            g = len(_pairs(c) & need)
            if g > gain:
                best, gain = c, g
        out.append(best)
        need -= _pairs(best)
    return out


def all_combos() -> list[tuple[str, dict]]:
    named = [(k, v) for k, v in SPEC["named"].items()]
    return named + [(f"pairwise-{i:02d}", c) for i, c in enumerate(pairwise())]


# ── Turning a combination into environment variables ─────────────────────────

LEGACY = {"pihole": "PIHOLE", "adguard": "ADGUARD", "technitium": "TECHNITIUM", "blocky": "BLOCKY",
          "telltale": "TELLTALE"}
PATH = {"pihole": "/api", "adguard": "/control", "technitium": "", "blocky": "", "telltale": ""}
PORT = {"pihole": 8053, "adguard": 3000, "technitium": 5380, "blocky": 4000, "telltale": 8053}
SECRET = "Sw0rdfish-{side}-{what}"   # recognisable, so the secret canary can look for it


def _creds(provider, form, side):
    pw, tok = SECRET.format(side=side, what="pw"), SECRET.format(side=side, what="tok")
    if provider == "blocky":
        return {}
    if provider == "telltale":
        return {"token": {"token": tok}, "file": {"token_file": tok}}[form]
    if provider == "technitium":
        return {"token": {"token": tok}, "file": {"token_file": tok}, "userpass": {"user": "admin", "password": pw},
                "totp": {"user": "admin", "password": pw, "totp": "123456"}}[form]
    if form == "userpass" or provider == "adguard":
        base = {"user": "admin"}
    else:
        base = {}
    return {**base, **({"password_file": pw} if form == "file" else {"password": pw})}


def env_for(c: dict, secret_dir: Path) -> dict:
    env = {"LOG_LEVEL": c["log_level"], "READ_ONLY": str(c["read_only"]).lower(),
           "HIDE_CLIENT": str(c["hide_client"]).lower(), "HIDE_DOMAIN": str(c["hide_domain"]).lower(),
           "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle", "BG_IMAGE": "", "RETURN_URL": ""}
    if c["background"] == "image_url":
        env["BG_IMAGE"] = "https://img.example/sky.jpg"
    elif c["background"] == "image_path":
        env["BG_IMAGE"] = "/bg/sky.jpg"
    env["RETURN_URL"] = {"none": "", "https": "https://home.example/", "script": "javascript:alert(1)"}[c["return_url"]]
    if c["ignore"] == "shared":
        env["IGNORE_DOMAINS"] = r"\.lan$"
    scheme = "http" if c["tls"] == "http" else "https"
    sides = [(1, c["p1"], c["creds"])]
    if c["p2"] != "none":
        sides.append((2, c["p2"], "plain" if c["p2"] in ("pihole", "adguard") else
                      ("token" if c["p2"] in ("technitium", "telltale") else "none")))
    for slot, provider, form in sides:
        host = f"{provider}{slot}.test"
        new = c["style"] == "new" or (c["style"] == "mixed" and slot == 1)
        cred = _creds(provider, form, slot)
        if new:
            pre = "BLOCKER" if slot == 1 else "BLOCKER2"
            env[f"{pre}_URL"] = f"{scheme}://{host}:{PORT[provider]}"
            env[f"{pre}_TYPE"] = provider
            for k, v in cred.items():
                if k == "totp":
                    env[f"TECHNITIUM{'' if slot == 1 else '2'}_TOTP"] = v
                elif k.endswith("_file"):
                    f = secret_dir / f"{pre}-{k}"
                    f.write_text(v)
                    env[f"{pre}_{'TOKEN' if k.startswith('token') else 'PASSWORD'}_FILE"] = str(f)
                else:
                    env[f"{pre}_{ {'user': 'USERNAME', 'password': 'PASSWORD', 'token': 'TOKEN'}[k] }"] = v
            if c["tls"] == "https_noverify":
                env[f"{pre}_VERIFY_SSL"] = "false"
            if c["dashboard"] == "set":
                env[f"{pre}_DASHBOARD"] = f"https://dash{slot}.example/"
            if c["ignore"] == "per_side":
                env[f"{pre}_IGNORE_CLIENTS"] = rf"^10\.0\.0\.{slot}$"
        else:
            pre = LEGACY[provider] + ("" if slot == 1 else "2")
            if slot == 1:
                env["PROVIDER"] = provider
            env[f"{pre}_URL"] = f"{scheme}://{host}:{PORT[provider]}{PATH[provider]}"
            for k, v in cred.items():
                name = {"user": "USER" if provider == "technitium" else "USERNAME", "password": "PASSWORD",
                        "token": "TOKEN", "totp": "TOTP"}.get(k)
                if k.endswith("_file"):
                    f = secret_dir / f"{pre}-{k}"
                    f.write_text(v)
                    env[f"{pre}_{'TOKEN' if k.startswith('token') else 'PASSWORD'}_FILE"] = str(f)
                else:
                    env[f"{pre}_{name}"] = v
            if c["tls"] == "https_noverify":
                env[f"{pre}_VERIFY_SSL"] = "false"
    return env
