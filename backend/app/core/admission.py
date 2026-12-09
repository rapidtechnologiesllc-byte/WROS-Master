"""Admission control (#627, 2026-12-09).

Each request holds one database connection from its sign-in check to its response, but hops between worker threads
on the way. With more requests inside than connections, requests holding a connection wait for a thread while the
threads wait for a connection: under load everything stalls (measured: 100 users, 30 s pool timeouts, 500s).

So at most `limit` requests are inside the app at once (the size of the connection pool, which is also the thread
pool); the rest wait their turn here at almost no cost. One that waits longer than `wait_seconds` gets 503 with
Retry-After, never a silent 60 s hang. /health is always let through so a busy server is not restarted.
"""
import asyncio
import json
import time

from app.core.logging import logger

ALWAYS_IN = ("/health", "/api/health")


class AdmissionControl:
    def __init__(self, app, limit: int, wait_seconds: float):
        self.app, self.limit, self.wait_seconds = app, limit, wait_seconds
        self._slots = None  # created on the server's own event loop
        self.waiting = 0

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path", "") in ALWAYS_IN:
            await self.app(scope, receive, send)
            return
        if self._slots is None:
            self._slots = asyncio.Semaphore(self.limit)
        started = time.monotonic()
        self.waiting += 1
        try:
            await asyncio.wait_for(self._slots.acquire(), timeout=self.wait_seconds)
        except asyncio.TimeoutError:
            logger.warning(f"[Admission] busy: {self.limit} requests in flight, {self.waiting} waiting; "
                           f"503 for {scope.get('method')} {scope.get('path')}")
            await self._busy(send)
            return
        finally:
            self.waiting -= 1
        try:
            waited = time.monotonic() - started
            if waited > 2:
                logger.info(f"[Admission] {scope.get('path')} waited {waited:.1f}s for a slot")
            await self.app(scope, receive, send)
        finally:
            self._slots.release()

    async def _busy(self, send):
        body = json.dumps({"detail": "The server is busy; please retry in a few seconds."}).encode()
        await send({"type": "http.response.start", "status": 503,
                    "headers": [(b"content-type", b"application/json"), (b"retry-after", b"3"),
                                (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})
