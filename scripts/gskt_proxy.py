"""Front proxy for zero-downtime deploys.

It owns the public port (the one cloudflared points at) for good and forwards every request, streamed both ways, to the
active app instance ("blue" or "green", each a uvicorn on its own 127.0.0.1 port). scripts/deploy.sh switches the
upstream through a unix control socket; a request keeps going to the instance it started on, later ones go to the new
one, and the proxy itself closes its idle connections to the old instance, so cloudflared's connections are never cut.
Connection failures before any request byte was sent (instance restarting) are retried for up to RETRY_S.

  serve:  python scripts/gskt_proxy.py serve --port 8820 --run-dir run   (waits until the port is free, then binds it)
  ctl:    python scripts/gskt_proxy.py ctl --run-dir run status | switch <port> <color> [release] | wait-idle <port> [timeout]
"""
import argparse
import asyncio
import errno
import json
import logging
import os
import socket
import sys
import time
from pathlib import Path

log = logging.getLogger("gskt.proxy")
HOP = {b"connection", b"keep-alive", b"proxy-authenticate", b"proxy-authorization", b"proxy-connection", b"te", b"trailer",
       b"transfer-encoding", b"upgrade"}
IDEMPOTENT = {"GET", "HEAD", "OPTIONS"}
RETRY_S = float(os.getenv("GSKT_PROXY_RETRY_S", "20"))
# shorter than the app's --timeout-keep-alive (75 s), so the proxy, not the app, closes idle upstream connections
UPSTREAM_KEEPALIVE = 20.0


class Upstream:
    def __init__(self, port: int):
        import httpx
        self.port = port
        self.inflight = 0
        self.client = httpx.AsyncClient(
            trust_env=False,
            timeout=httpx.Timeout(connect=5.0, read=None, write=None, pool=None),
            limits=httpx.Limits(max_connections=None, max_keepalive_connections=64, keepalive_expiry=UPSTREAM_KEEPALIVE),
        )


class Proxy:
    def __init__(self, run_dir: Path):
        self.run_dir = run_dir
        self.state_file = run_dir / "upstream.json"
        self.state = json.loads(self.state_file.read_text())
        self.upstreams: dict = {}
        self.stats = {"requests": 0, "errors": 0, "retried": 0, "started": time.time(), "switched": None}

    def upstream(self, port: int) -> Upstream:
        if port not in self.upstreams:
            self.upstreams[port] = Upstream(port)
        return self.upstreams[port]

    # ---------- control ----------

    def status(self) -> dict:
        return {"active": self.state, "inflight": {str(p): u.inflight for p, u in self.upstreams.items()}, **self.stats,
                "pid": os.getpid()}

    def switch(self, port: int, color: str, release: str = "") -> dict:
        old = self.state
        self.state = {"port": port, "color": color, "release": release, "at": time.time()}
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state))
        tmp.replace(self.state_file)
        self.stats["switched"] = time.time()
        log.info("switched upstream %s:%s -> %s:%s (%s)", old.get("color"), old.get("port"), color, port, release)
        return self.status()

    async def wait_idle(self, port: int, timeout: float) -> dict:
        start = time.monotonic()
        up = self.upstreams.get(port)
        while up and up.inflight and time.monotonic() - start < timeout:
            await asyncio.sleep(0.05)
        return {"idle": not (up and up.inflight), "inflight": up.inflight if up else 0, "waited": round(time.monotonic() - start, 3)}

    async def control(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            req = json.loads(await reader.readline())
            cmd = req.get("cmd")
            if cmd == "status":
                out = self.status()
            elif cmd == "switch":
                out = self.switch(int(req["port"]), str(req["color"]), str(req.get("release", "")))
            elif cmd == "wait-idle":
                out = await self.wait_idle(int(req["port"]), float(req.get("timeout", 900)))
            else:
                out = {"error": f"unknown command {cmd!r}"}
        except Exception as exc:
            out = {"error": f"{type(exc).__name__}: {exc}"}
        writer.write((json.dumps(out) + "\n").encode())
        await writer.drain()
        writer.close()

    async def reaper(self) -> None:
        """Close the connection pools of instances that are no longer active once their last request finished."""
        while True:
            await asyncio.sleep(2)
            for port, up in list(self.upstreams.items()):
                if port != self.state["port"] and not up.inflight:
                    del self.upstreams[port]
                    await up.client.aclose()
                    log.info("closed connections to old upstream :%s", port)

    # ---------- ASGI ----------

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.lifespan(receive, send)
        if scope["type"] != "http":
            return  # the app has no websockets; uvicorn rejects the handshake
        await self.forward(scope, receive, send)

    async def lifespan(self, receive, send):
        tasks = []
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                sock = self.run_dir / "proxy.sock"
                sock.unlink(missing_ok=True)
                server = await asyncio.start_unix_server(self.control, path=str(sock))
                os.chmod(sock, 0o600)
                tasks = [server, asyncio.ensure_future(self.reaper())]
                log.info("proxy up, upstream %s:%s", self.state.get("color"), self.state.get("port"))
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                tasks[0].close()
                tasks[1].cancel()
                for up in self.upstreams.values():
                    await up.client.aclose()
                await send({"type": "lifespan.shutdown.complete"})
                return

    async def forward(self, scope, receive, send):
        import httpx
        self.stats["requests"] += 1
        method = scope["method"]
        headers = [(k, v) for k, v in scope["headers"] if k not in HOP]
        raw = dict(scope["headers"])
        has_body = raw.get(b"content-length", b"0") not in (b"", b"0") or b"transfer-encoding" in raw
        path = scope.get("raw_path") or scope["path"].encode()
        query = scope.get("query_string") or b""
        target = path.decode("latin-1") + ("?" + query.decode("latin-1") if query else "")
        sent = {"any": False}

        async def body():
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    raise ConnectionAbortedError("client went away during upload")
                sent["any"] = True
                if message.get("body"):
                    yield message["body"]
                if not message.get("more_body"):
                    return

        deadline = time.monotonic() + RETRY_S
        while True:
            color = self.state["color"]
            up = self.upstream(self.state["port"])
            request = httpx.Request(method, f"http://127.0.0.1:{up.port}{target}", headers=headers, content=body() if has_body else None)
            up.inflight += 1
            try:
                response = await up.client.send(request, stream=True)
                break
            except httpx.TransportError as exc:
                up.inflight -= 1
                # nothing reached the app when the connection could not be made; a dropped pooled connection (app
                # restarting) may have, so only requests that are safe to repeat are retried then
                connect = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))
                retry = not sent["any"] and (connect or method in IDEMPOTENT)
                if not retry or time.monotonic() > deadline:
                    return await self.fail(send, f"{type(exc).__name__} to :{up.port}: {exc}")
                self.stats["retried"] += 1
                await asyncio.sleep(0.1)
            except ConnectionAbortedError:
                up.inflight -= 1
                return
            except Exception as exc:
                up.inflight -= 1
                return await self.fail(send, f"{type(exc).__name__} to :{up.port}: {exc}")
        try:
            out = [(k, v) for k, v in response.headers.raw if k.lower() not in HOP]
            out.append((b"x-gskt-upstream", color.encode()))
            await send({"type": "http.response.start", "status": response.status_code, "headers": out})
            async for chunk in response.aiter_raw():
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
            await send({"type": "http.response.body", "body": b"", "more_body": False})
        except Exception:
            self.stats["errors"] += 1
            log.warning("response from :%s broke off (%s %s)", up.port, method, scope["path"], exc_info=True)
            raise
        finally:
            await response.aclose()
            up.inflight -= 1

    async def fail(self, send, why: str):
        self.stats["errors"] += 1
        log.warning("upstream unavailable: %s", why)
        body = json.dumps({"detail": "Máy chủ đang khởi động lại, thử lại sau giây lát"}, ensure_ascii=False).encode()
        await send({"type": "http.response.start", "status": 502,
                    "headers": [(b"content-type", b"application/json; charset=utf-8"), (b"content-length", str(len(body)).encode()),
                                (b"cache-control", b"no-store")]})
        await send({"type": "http.response.body", "body": body})


