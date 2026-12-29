"""Loopback HTTP supply + webhook sink. No real site, credentials, or third-party messages."""

import asyncio
import json
import os
import time
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request, Response

from rolewatch.database import Database
from rolewatch.engine import Engine
from rolewatch.monitor import Monitor
from rolewatch.net import Network
from rolewatch.settings import Feed, Hook
from rolewatch.subscriptions import Dispatcher, Subscriptions, publish

from .server import serve


class Scenario:
    """A synthetic hiring board. A failed response can follow a successful inbox write."""

    def __init__(self):
        self.app = FastAPI()
        self.app.get("/feed")(self.feed)
        self.app.post("/receiver")(self.receiver)
        self.fetches = 0
        self.requests = Counter()
        self.accepted = {}
        self.conditional = 0

    async def feed(self, request: Request):
        self.fetches += 1
        i = self.fetches
        if request.headers.get("if-none-match"):
            self.conditional += 1
        if i == 2:
            assert request.headers["if-none-match"] == '"first"'
            return Response(status_code=304)
        if i == 4:
            return Response(status_code=429, headers={"Retry-After": "1800"})
        if i == 6:
            return {"complete": True, "jobs": []}
        if i in (6, 7, 8):
            assert "if-none-match" not in request.headers
        total = 40 if i == 7 else 1020 if i >= 5 else 1000
        rows = [
            {
                "id": f"dev-{n:04d}",
                "title": f"Backend {'  ' if i == 3 else ''}Intern {n}",
                "city": "Hangzhou" if i >= 5 and n < 30 else "Shanghai",
                "url": f"https://careers.example.org/roles/{n}?utm_source={i}",
                "updated_at": str(i),
            }
            for n in range(total)
            if not (5 <= i <= 8 and 40 <= n < 50)
        ]
        if i == 3:
            rows.reverse()
        return Response(
            json.dumps({"complete": True, "jobs": rows}),
            media_type="application/json",
            headers={"ETag": '"first"' if i == 1 else f'"batch-{i}"'},
        )

    async def receiver(self, request: Request):
        data = await request.json()
        key = request.headers["idempotency-key"]
        assert key == data["notice_id"]
        self.requests[key] += 1
        if key not in self.accepted:
            self.accepted[key] = data
            if len(self.accepted) % 7 == 0:
                # Downstream already committed. The first reply reports a failure.
                return Response(status_code=503)
        else:
            assert self.accepted[key] == data
        return Response(status_code=204)


class LocalOnly(httpx.AsyncBaseTransport):
    """Only the test harness replaces the final connection with a real localhost socket."""

    def __init__(self, base):
        self.base = base

    async def handle_async_request(self, request):
        assert request.url.path in ("/feed", "/receiver")
        headers = {
            k: request.headers[k]
            for k in ("if-none-match", "idempotency-key", "content-type")
            if k in request.headers
        }
        async with httpx.AsyncClient(trust_env=False, timeout=12) as local:
            res = await local.request(
                request.method,
                self.base + request.url.path,
                content=await request.aread(),
                headers=headers,
            )
            return httpx.Response(res.status_code, content=res.content, headers=res.headers)


async def simulate(db, server, base):
    async def lookup(host):
        assert host == "jobs.example.org"
        return ["93.184.216.34"]

    feed = Feed("campus", "Synthetic", "snapshot", "https://jobs.example.org/feed")
    hooks = {("team", "sink"): Hook("sink", "team", "https://jobs.example.org/receiver")}
    network = Network(lookup, LocalOnly(base))
    m = Monitor(db, on_events=publish)
    sid = m.follow("team", feed.code, feed.label, feed.base_s, feed.ceiling_s)
    Subscriptions(db, hooks).add("team", sid, "Engineering", keywords="backend", hook="sink")
    engine = Engine(m, {feed.code: feed}, network=network)
    timings = []
    marks = []
    for i in range(1, 10):
        # Advance the scheduler clock without waiting for the minimum production interval.
        with db.tx() as tx:
            tx.execute("UPDATE rw_source SET next_ms=0 WHERE id=?", (sid,))
        start = time.monotonic()
        results = await asyncio.gather(*(engine.poll_once() for _ in range(12)))
        timings.append(round(1000 * (time.monotonic() - start), 1))
        done = [result for result in results if result]
        assert len(done) == 1 and server.fetches == i, done
        result = done[0]
        marks.append(result.get("error", result["result"]))
        if i == 4:
            assert m.schedule("team", sid)["due_ms"] == result["next_ms"]
        if i in (2, 3, 4, 6, 7):
            assert result["emitted"] == 0
        if i == 5:
            assert result["pending"] == 10
    assert marks == [
        "baseline",
        "not_modified",
        "unchanged",
        "rate_limited",
        "changed",
        "empty_snapshot",
        "suspicious_drop",
        "changed",
        "changed",
    ], marks
    with db.tx(False) as tx:
        events = {
            r["kind"]: r["n"] for r in tx.many("SELECT kind,count(*) AS n FROM rw_event GROUP BY kind")
        }
        assert events == {"baseline": 1000, "opened": 20, "edited": 30, "closed": 10, "reopened": 10}
        assert tx.one("SELECT count(*) AS n FROM rw_notice")["n"] == 70
        assert tx.one("SELECT count(*) AS n FROM rw_role WHERE state='active'")["n"] == 1020

    dispatcher = Dispatcher(db, hooks, network)
    deadline = time.monotonic() + 100
    while time.monotonic() < deadline:
        attempts = await asyncio.gather(*(dispatcher.once() for _ in range(6)))
        if not any(attempts):
            with db.tx(False) as tx:
                if tx.one("SELECT count(*) AS n FROM rw_notice WHERE stage='sent'")["n"] == 70:
                    break
            await asyncio.sleep(0.2)
    else:
        raise AssertionError("unsent notices")
    assert len(server.accepted) == 70 and sum(server.requests.values()) == 80
    assert len({n["event_id"] for n in server.accepted.values()}) == 70
    assert sum(v == 2 for v in server.requests.values()) == 10
    return {
        "scope": "two loopback HTTP endpoints, synthetic board, accelerated polling clock",
        "database": "PostgreSQL" if db.pg else "SQLite",
        "contenders_per_round": 12,
        "outbound_feed_requests": server.fetches,
        "conditional_requests": server.conditional,
        "outcomes": marks,
        "round_ms": timings,
        "versions": dict(sorted(events.items())),
        "active_at_end": 1020,
        "notices": 70,
        "webhook_attempts": sum(server.requests.values()),
        "ambiguous_503_after_downstream_commit": 10,
        "distinct_downstream_writes": len(server.accepted),
    }


def main():
    dsn = os.getenv("TEST_DATABASE_URL", "")
    if dsn and urlsplit(dsn).path != "/roles_test":
        raise ValueError("Use an isolated roles_test database")
    with TemporaryDirectory() as root:
        db = Database(dsn, Path(root))
        try:
            with db.tx() as tx:
                tx.execute("DELETE FROM rw_source")
            server = Scenario()
            with serve(server.app) as url:
                report = asyncio.run(simulate(db, server, url))
        finally:
            db.close()
    out = Path(os.getenv("REPORT", "runs/workload.json"))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    print(report)


if __name__ == "__main__":
    main()
