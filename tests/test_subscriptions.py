import asyncio
import json
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from rolewatch.feeds import role
from rolewatch.monitor import Monitor, Observation, Rejected
from rolewatch.net import Network
from rolewatch.settings import Hook
from rolewatch.subscriptions import Dispatcher, Subscriptions, publish


def snap(city="杭州", include=True):
    rows = {"0": role("0", "Marketing", "上海", "https://careers.example.org/0")}
    if include:
        rows["py"] = role("py", "Python 数据实习", city, "https://careers.example.org/py")
    return Observation(rows)


def query(db, table="rw_notice"):
    with db.tx(False) as tx:
        return tx.many("SELECT * FROM " + table)


def setup(db, hook=False):
    m = Monitor(db, on_events=publish)
    sid = m.follow("a", "feed", "Tech", manual=True)

    def run(obs):
        return m.finish(m.claim(("a", sid)), obs)

    hooks = {("a", "ops"): Hook("ops", "a", "https://notify.example.org/inbox")}
    sub = Subscriptions(db, hooks)
    rid = sub.add("a", sid, "SWE", "Python,Java", "杭州", hook="ops" if hook else "")["id"]
    run(snap(include=False))
    assert not query(db)
    run(snap())
    return sub, sid, rid, run, hooks


def test_inbox_filter_matches_old_or_new_no_first_import_spam(db):
    sub, sid, rid, run, _ = setup(db)
    assert sub.add("a", sid, "Copy", "JAVA python", "杭州") == {"id": rid, "reused": True}
    first = query(db)[0]
    assert first["stage"] == "inbox"
    run(snap())
    run(snap("苏州"))
    run(snap("广州"))
    assert len(query(db)) == 2
    with pytest.raises(Rejected, match="not_found"):
        sub.read("b", first["id"])
    with pytest.raises(Rejected, match="unknown_channel"):
        sub.add("a", sid, "X", hook="untrusted")
    sub.read("a", first["id"])
    sub.read("a", first["id"])
    assert sum(n["read_ms"] is not None for n in query(db)) == 1
    sub.enable("a", sid, rid, False)
    run(snap())
    assert len(query(db)) == 2
    assert sub.add("a", sid, "Again", "java python", "杭州")["reused"]
    run(snap(include=False))
    run(snap(include=False))
    run(snap())
    assert len(query(db)) == 4


def test_delivery_and_replay_use_same_idempotency_key(db):
    sub, _, _, _, hooks = setup(db, True)
    attempts = []

    async def resolve(_):
        return ["93.184.216.34"]

    def sink(r):
        body = json.loads(r.content)
        assert r.method == "POST" and body["kind"] == "opened" and "tenant" not in body
        assert body["notice_id"] == r.headers["idempotency-key"]
        attempts.append(body["notice_id"])
        return httpx.Response([429, 503, 204][len(attempts) - 1], headers={"Retry-After": "60"})

    d = Dispatcher(db, hooks, Network(resolve, httpx.MockTransport(sink)), max_attempts=2)
    assert asyncio.run(d.once()) == "pending"
    assert asyncio.run(d.once()) is None
    with db.tx() as tx:
        assert query_time(tx) >= 50000
        tx.execute("UPDATE rw_notice SET available_ms=1")
    assert asyncio.run(d.once()) == "dead"
    nid = attempts[0]

    def replay(_):
        try:
            sub.retry("a", nid)
            return True
        except Rejected:
            return False

    with ThreadPoolExecutor(6) as pool:
        assert sum(pool.map(replay, range(12))) == 1
    assert asyncio.run(d.once()) == "sent"
    assert len(set(attempts)) == 1
    assert [item["status"] for item in sub.history("a", nid)] == [429, 503, 204]
    with pytest.raises(Rejected, match="not_found"):
        sub.history("b", nid)


def query_time(tx):
    return tx.one("SELECT available_ms FROM rw_notice")["available_ms"] - tx.now()


def test_fenced_delivery_and_disabled_rule(db):
    sub, sid, rid, run, hooks = setup(db, True)
    d = Dispatcher(db, hooks, Network())
    first = d.claim()
    assert d.claim() is None
    with db.tx() as tx:
        tx.execute("UPDATE rw_notice SET expires_ms=0")
    current = d.claim()
    assert first["id"] == current["id"] and current["lease"] != first["lease"]
    with pytest.raises(Rejected, match="lost_lease"):
        d.complete(first, 204)
    assert d.complete(current, 200) == "sent"
    assert sub.history("a", first["id"])[0]["result"] == "expired"
    run(snap("宁波"))
    sub.enable("a", sid, rid, False)
    assert d.claim() is None
    assert {n["stage"] for n in query(db)} == {"sent", "cancelled"}


def test_same_event_routed_once_and_baseline_ignored(db):
    sub, sid, _, _, _ = setup(db)
    events = query(db, "rw_event")
    with db.tx() as tx:
        publish(tx, {"id": sid}, events)
    assert len(query(db)) == 1
