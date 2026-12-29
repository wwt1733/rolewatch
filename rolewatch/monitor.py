"""Source leases, adaptive scheduling and atomic publication of observations."""

import secrets
from dataclasses import dataclass
from uuid import uuid4

from .database import Database
from .feeds import InvalidFeed, Role
from .revisions import compare


class Rejected(Exception):
    def __init__(self, code, status=409):
        super().__init__(code)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class Observation:
    roles: dict[str, Role] | None = None
    status: int | None = 200
    error: str | None = None
    retry_after: int = 0
    latency: int = 0
    etag: str | None = None
    modified: str | None = None


def _source(tx, tenant, sid, lock=False):
    row = tx.one(
        "SELECT * FROM rw_source WHERE id=? AND tenant=?" + (tx.lock() if lock else ""), (sid, tenant)
    )
    if not row:
        raise Rejected("not_found", 404)
    return row


def _log(tx, s, now, result, obs, emitted, due, detail=None, observed=None):
    tx.execute(
        """INSERT INTO rw_poll
        (source_id,seq,at_ms,outcome,detail,latency_ms,status,observed,emitted,next_ms)
        VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (s["id"], s["polls"] + 1, now, result, detail, obs.latency, obs.status, observed, emitted, due),
    )


class Monitor:
    def __init__(self, db: Database, lease_ms=45000, on_events=None):
        if lease_ms < 1000:
            raise ValueError("lease too short")
        self.db = db
        self.lease_ms = lease_ms
        self.on_events = on_events

    def follow(self, tenant, code, label, base_s=300, ceiling_s=3600, manual=False):
        if not 30 <= base_s <= ceiling_s <= 86400:
            raise Rejected("invalid_schedule", 422)
        with self.db.tx() as tx:
            now = tx.now()
            tx.execute(
                """INSERT INTO rw_source(id,tenant,code,label,manual,base_s,ceiling_s,created_ms,next_ms)
                VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(tenant,code) DO NOTHING""",
                (uuid4().hex, tenant, code, label, int(manual), base_s, ceiling_s, now, now),
            )
            return tx.one("SELECT id FROM rw_source WHERE tenant=? AND code=?", (tenant, code))["id"]

    def enable(self, tenant, sid, enabled):
        with self.db.tx() as tx:
            s = _source(tx, tenant, sid, True)
            if enabled == bool(s["enabled"]):
                return
            # Revocation also fences responses already in flight. Preserve the provider's pause.
            due = max(tx.now(), s["retry_ms"], (s["last_ms"] or 0) + 1000 * s["base_s"])
            tx.execute(
                "UPDATE rw_source SET lease=NULL,expires_ms=NULL,enabled=?,next_ms=? WHERE id=?",
                (int(enabled), due, sid),
            )

    def schedule(self, tenant, sid):
        with self.db.tx() as tx:
            s = _source(tx, tenant, sid, True)
            if s["manual"] or not s["enabled"]:
                raise Rejected("not_schedulable")
            now = tx.now()
            if (s["expires_ms"] or 0) > now:
                raise Rejected("busy")
            floor = (s["last_ms"] or 0) + s["base_s"] * 1000
            due = max(now, s["retry_ms"], floor)
            tx.execute("UPDATE rw_source SET next_ms=? WHERE id=?", (due, sid))
            return {"due_ms": due}

    def claim(self, manual=None):
        """Manual claims are limited to the signed-in tenant's synthetic source."""
        with self.db.tx() as tx:
            now = tx.now()
            if manual:
                s = _source(tx, *manual, True)
                if not s["manual"] or not s["enabled"]:
                    raise Rejected("not_manual")
                if (s["expires_ms"] or 0) > now:
                    raise Rejected("busy")
            else:
                s = tx.one(
                    """SELECT * FROM rw_source WHERE enabled=1 AND manual=0
                    AND next_ms<=? AND (lease IS NULL OR expires_ms<=?)
                    ORDER BY next_ms,id LIMIT 1"""
                    + tx.lock(skip=True),
                    (now, now),
                )
                if s is None:
                    return None
            if s["lease"]:
                _log(tx, s, now, "expired", Observation(status=None), 0, now, "lease_expired")
                s["polls"] += 1
            lease = uuid4().hex
            tx.execute(
                """UPDATE rw_source SET lease=?,expires_ms=?,polls=? WHERE id=?""",
                (lease, now + self.lease_ms, s["polls"], s["id"]),
            )
            return dict(s, lease=lease, expires_ms=now + self.lease_ms)

    def finish(self, ticket, obs: Observation):
        with self.db.tx() as tx:
            s = _source(tx, ticket["tenant"], ticket["id"], True)
            now = tx.now()
            if not s["lease"] or s["lease"] != ticket["lease"] or s["expires_ms"] <= now:
                raise Rejected("lost_lease")
            error = obs.error
            delta = None
            if not error:
                if obs.status == 304:
                    if not s["initialized"] or s["pending"] or not (s["etag"] or s["modified"]):
                        error = "unexpected_not_modified"
                elif obs.status != 200:
                    error = "unexpected_status"
                else:
                    rows = tx.many("SELECT * FROM rw_role WHERE source_id=?", (s["id"],))
                    try:
                        delta = compare(s, rows, obs.roles or {}, now)
                    except InvalidFeed as exc:
                        error = str(exc)
            if error:
                failures = s["failures"] + 1
                backoff = min(s["ceiling_s"], s["base_s"] * 2 ** min(failures, 10))
                delay = max(backoff + secrets.randbelow(1 + backoff // 10), max(0, obs.retry_after))
                due = now + delay * 1000
                tx.execute(
                    """UPDATE rw_source SET last_result='error',last_error=?,last_ms=?,
                   failures=?,streak=0,polls=polls+1,next_ms=?,retry_ms=?,lease=NULL,expires_ms=NULL
                   WHERE id=?""",
                    (error, now, failures, due, due, s["id"]),
                )
                _log(tx, s, now, "error", obs, 0, due, error)
                return {"result": "error", "error": error, "emitted": 0, "next_ms": due}

            if delta:
                delta.flush(tx)
                if self.on_events:
                    self.on_events(tx, s, delta.events)
            count = len(delta.events) if delta else 0
            pending = delta.pending if delta else 0
            result = (
                "not_modified"
                if obs.status == 304
                else "baseline"
                if not s["initialized"]
                else "changed"
                if count
                else "confirming"
                if pending
                else "unchanged"
            )
            streak = 0 if count or pending else s["streak"] + 1
            interval = min(s["ceiling_s"], s["base_s"] * 2 ** min(12, streak // 2))
            due = now + interval * 1000
            # A 304 is not a second observation of absence. Suppress validators until confirmed.
            etag = obs.etag if obs.status == 200 else obs.etag or s["etag"]
            modified = obs.modified if obs.status == 200 else obs.modified or s["modified"]
            tx.execute(
                """UPDATE rw_source SET last_result=?,last_error=NULL,last_ms=?,success_ms=?,
                polls=polls+1,initialized=1,failures=0,retry_ms=0,streak=?,next_ms=?,pending=?,
                lease=NULL,expires_ms=NULL,etag=?,modified=? WHERE id=?""",
                (
                    result,
                    now,
                    now,
                    streak,
                    due,
                    pending,
                    None if pending else etag,
                    None if pending else modified,
                    s["id"],
                ),
            )
            _log(tx, s, now, result, obs, count, due, observed=len(obs.roles) if obs.roles else None)
            return {"result": result, "emitted": count, "pending": pending, "next_ms": due}
