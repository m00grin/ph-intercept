"""A small client for TrueNAS's JSON-RPC 2.0 API over a WebSocket (wss://host/api/current)."""
import contextlib
import itertools
import json
import ssl
import time

from websockets.sync.client import connect


class TrueNAS:
    def __init__(self, url: str, user: str, password: str):
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE   # the VM's own self-signed certificate
        self.stack = contextlib.ExitStack()   # websockets 17.1+ wants connect() used as a context manager
        self.ws = self.stack.enter_context(connect(url, ssl=ctx, open_timeout=30, max_size=2**24))
        self.ids = itertools.count(1)
        assert self.call("auth.login", user, password) is True, "TrueNAS login failed"

    def call(self, method, *params, timeout=120):
        n = next(self.ids)
        self.ws.send(json.dumps({"jsonrpc": "2.0", "id": n, "method": method, "params": list(params)}))
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            msg = json.loads(self.ws.recv(timeout=max(1, end - time.monotonic())))
            if msg.get("id") != n:
                continue   # notifications and other replies
            if "error" in msg:
                raise RuntimeError(f"{method}: {json.dumps(msg['error'])[:2000]}")
            return msg.get("result")
        raise TimeoutError(method)

    def job(self, method, *params, timeout=900):
        """Calls a job method and waits for the job to finish."""
        jid = self.call(method, *params)
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            (j,) = self.call("core.get_jobs", [["id", "=", jid]])
            if j["state"] == "SUCCESS":
                return j["result"]
            if j["state"] in ("FAILED", "ABORTED"):
                raise RuntimeError(f"{method}: {j.get('error')}\n{(j.get('exception') or '')[-2000:]}")
            time.sleep(2)
        raise TimeoutError(method)

    def close(self):
        self.stack.close()
