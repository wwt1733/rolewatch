import asyncio

import httpx

from rolewatch.engine import Engine, online
from rolewatch.monitor import Monitor
from rolewatch.net import Network
from rolewatch.settings import Feed


def test_worker_reuses_validators_honors_pause_and_exits_cleanly(db):
    feed = Feed("board", "Board", "snapshot", "https://jobs.example.org/all")
    calls = []

    async def lookup(_):
        return ["93.184.216.34"]

    def handle(request):
        calls.append(request.headers)
        if len(calls) == 1:
            return httpx.Response(
                200,
                headers={"etag": '"abc"'},
                json={
                    "complete": True,
                    "jobs": [
                        {
                            "id": "r1",
                            "title": "Backend",
                            "city": "Hangzhou",
                            "url": "https://jobs.example.org/r1",
                        }
                    ],
                },
            )
        if len(calls) == 2:
            return httpx.Response(304)
        return httpx.Response(429, headers={"Retry-After": "6000"})

    monitor = Monitor(db)
    sid = monitor.follow("alpha", "board", "Board")
    engine = Engine(monitor, {"board": feed}, 2, Network(lookup, httpx.MockTransport(handle)))

    async def exercise():
        for outcome in ("baseline", "not_modified", "error"):
            with db.tx() as tx:
                tx.execute("UPDATE rw_source SET next_ms=0 WHERE id=?", (sid,))
            assert (await engine.poll_once())["result"] == outcome
            assert await engine.poll_once() is None
        assert "if-none-match" not in calls[0] and calls[1]["if-none-match"] == '"abc"'
        with db.tx(False) as tx:
            current = tx.one("SELECT retry_ms,last_ms FROM rw_source WHERE id=?", (sid,))
            assert current["retry_ms"] - current["last_ms"] == 6000000
        await engine.start()
        assert online(db) == {"slots": 2, "nodes": 1}
        await engine.close()
        assert online(db) == {"slots": 0, "nodes": 0}

    asyncio.run(exercise())
