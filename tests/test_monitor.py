from concurrent.futures import ThreadPoolExecutor

import pytest

from rolewatch.feeds import role
from rolewatch.monitor import Monitor, Observation, Rejected
from rolewatch.revisions import expand_event


def sample(*refs, city="南京"):
    return {str(r): role(r, f"Developer {r}", city, f"https://careers.example.org/{r}") for r in refs}


def source(db, sid):
    with db.tx(False) as tx:
        return tx.one("SELECT * FROM rw_source WHERE id=?", (sid,))


def manual(db):
    m = Monitor(db)
    sid = m.follow("a", "test", "example", manual=True)

    def apply(items, **kwargs):
        return m.finish(m.claim(("a", sid)), Observation(items, **kwargs))

    return sid, apply


def test_version_history_after_loss_edit_and_return(db):
    sid, apply = manual(db)
    assert apply(sample(1, 2, 3), etag='"v1"')["result"] == "baseline"
    assert apply(sample(3, 2, 1), etag='"v1"')["emitted"] == 0
    assert apply(None, status=304)["result"] == "not_modified"
    s = source(db, sid)
    assert s["next_ms"] - s["last_ms"] == 600000
    assert apply(sample(1, 3), etag='"v2"')["pending"] == 1
    assert source(db, sid)["etag"] is None
    assert apply(None, status=304)["result"] == "error"
    assert apply(None, status=429, error="rate_limited", retry_after=4800)["result"] == "error"
    s = source(db, sid)
    assert s["retry_ms"] >= s["last_ms"] + 4800000
    assert apply(sample(1, 3))["emitted"] == 1
    assert apply(sample(1, 2, 3, 4))["emitted"] == 2
    snap = sample(1, 2, 3, 4)
    snap.update(sample(2, city="武汉"))
    assert apply(snap)["emitted"] == 1
    with db.tx(False) as tx:
        rows = tx.many("""SELECT e.* FROM rw_event e JOIN rw_role r ON r.id=e.role_id
                         WHERE r.reference='2' ORDER BY e.version""")
        assert [r["kind"] for r in rows] == ["baseline", "closed", "reopened", "edited"]
        event = expand_event(rows[-1])
        assert event["fields"] == ["city"]
        assert event["before"]["city"] == "南京" and event["after"]["city"] == "武汉"
        assert tx.one("SELECT count(*) AS n FROM rw_poll")["n"] == 9
    assert source(db, sid)["failures"] == 0


def test_partial_and_empty_observations_preserve_prior_state(db):
    sid, apply = manual(db)
    apply(sample(*range(12)))
    for _ in range(2):
        assert apply({})["error"] == "empty_snapshot"
        assert apply(sample(2, 4))["error"] == "suspicious_drop"
    assert apply(sample(*range(11)))["pending"] == 1
    assert apply(sample(*range(12)))["emitted"] == 0
    assert source(db, sid)["pending"] == 0
    with db.tx(False) as tx:
        assert tx.one("SELECT count(*) AS n FROM rw_role WHERE state='active' AND misses=0")["n"] == 12
        assert tx.one("SELECT count(*) AS n FROM rw_event")["n"] == 12


def test_conflicting_claims_and_fenced_completion(db):
    monitor = Monitor(db)
    with ThreadPoolExecutor(8) as pool:
        ids = set(pool.map(lambda _: monitor.follow("t", "a", "test"), range(16)))
        assert len(ids) == 1
        sid = ids.pop()
        leases = list(filter(None, pool.map(lambda _: monitor.claim(), range(16))))
    assert len(leases) == 1
    stale = leases[0]
    with db.tx() as tx:
        tx.execute("UPDATE rw_source SET expires_ms=1")
    current = monitor.claim()
    assert current["lease"] != stale["lease"]
    assert monitor.finish(current, Observation(sample(1)))["emitted"] == 1
    with pytest.raises(Rejected, match="lost_lease"):
        monitor.finish(stale, Observation(sample(2)))
    assert monitor.claim() is None
    assert monitor.schedule("t", sid)["due_ms"] >= source(db, sid)["last_ms"] + 300000
    with db.tx(False) as tx:
        assert tx.one("SELECT reference FROM rw_role")["reference"] == "1"
        assert tx.one("SELECT outcome FROM rw_poll WHERE seq=1")["outcome"] == "expired"


def test_pause_revokes_inflight_ticket_and_respects_retry_after(db):
    m = Monitor(db)
    sid = m.follow("red", "board", "Board")
    with pytest.raises(Rejected, match="not_found"):
        m.enable("blue", sid, False)
    ticket = m.claim()
    m.enable("red", sid, False)
    with pytest.raises(Rejected, match="lost_lease"):
        m.finish(ticket, Observation(sample(2)))
    assert m.claim() is None
    m.enable("red", sid, True)
    current = m.claim()
    bad = m.finish(current, Observation(status=429, error="rate_limited", retry_after=4900))
    m.enable("red", sid, False)
    m.enable("red", sid, True)
    assert m.schedule("red", sid)["due_ms"] == bad["next_ms"]
    assert m.claim() is None


def test_failed_publication_rolls_back_every_change(db):
    def fail(*_):
        raise RuntimeError("rollback")

    m = Monitor(db, on_events=fail)
    sid = m.follow("red", "board", "Board")
    ticket = m.claim()
    with pytest.raises(RuntimeError, match="rollback"):
        m.finish(ticket, Observation(sample(1, 2)))
    assert source(db, sid)["polls"] == 0
    with db.tx(False) as tx:
        for table in ("rw_role", "rw_event", "rw_poll"):
            assert tx.one("SELECT count(*) AS n FROM " + table)["n"] == 0
    assert Monitor(db).finish(ticket, Observation(sample(1, 2)))["emitted"] == 2
