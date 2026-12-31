"""Live events out to the open tabs. Providers hand over events with the real domain and client;
each tab gets them as its browser is allowed to see them. Unless ADMIN_KEY has unlocked a tab,
HIDE_CLIENT blanks the client and HIDE_DOMAIN swaps the domain for a token here, so neither
ever reaches a locked browser."""

import asyncio
import json

from .config import HIDE_CLIENT, HIDE_DOMAIN
from .redact import public_domain

# Queues of tabs that typed ADMIN_KEY; added and removed by the event stream that owns them.
ADMIN_QUEUES: set = set()


def hidden(events: list[dict]) -> list[dict]:
    if not (HIDE_CLIENT or HIDE_DOMAIN):
        return events
    out = []
    for e in events:
        e = dict(e)
        if HIDE_CLIENT:
            e["client"] = ""
        if HIDE_DOMAIN and "domain" in e:
            e["domain"] = public_domain(e["domain"])
        out.append(e)
    return out


def send(clients: set, events: list[dict]) -> None:
    """Each version is packed once, and only if some open tab gets it."""
    if not events or not clients:
        return
    packed: dict[bool, str] = {}
    for q in list(clients):
        admin = (HIDE_CLIENT or HIDE_DOMAIN) and q in ADMIN_QUEUES
        payload = packed.get(admin)
        if payload is None:
            payload = packed[admin] = json.dumps(events if admin else hidden(events))
        try:
            q.put_nowait(payload)
        except asyncio.QueueFull:
            q.get_nowait()   # full: make room, so the close sentinel always lands
            q.put_nowait(None)
            clients.discard(q)
