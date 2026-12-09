"""#627: at most `limit` requests inside the app; the rest wait, and get 503 + Retry-After only after the wait."""
import asyncio

from app.core.admission import AdmissionControl


def _call(mw, path="/x"):
    sent = []

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "http.request"}

    return mw({"type": "http", "path": path, "method": "GET"}, receive, send), sent


def test_waits_its_turn_then_busy_after_the_wait():
    release = asyncio.Event()

    async def app(scope, receive, send):
        await release.wait()
        await send({"type": "http.response.start", "status": 200, "headers": []})

    async def scenario():
        mw = AdmissionControl(app, limit=1, wait_seconds=0.2)
        first, sent1 = _call(mw)
        second, sent2 = _call(mw)
        health, sent3 = _call(mw, "/health")
        t1 = asyncio.create_task(first)
        await asyncio.sleep(0.01)
        t3 = asyncio.create_task(health)  # /health is never held back
        await second  # waits 0.2 s, then 503
        assert sent2[0]["status"] == 503 and (b"retry-after", b"3") in sent2[0]["headers"]
        release.set()
        await t1
        await t3
        assert sent1[0]["status"] == 200 and sent3[0]["status"] == 200
        third, sent4 = _call(mw)  # the slot is free again
        await third
        assert sent4[0]["status"] == 200

    asyncio.run(scenario())
