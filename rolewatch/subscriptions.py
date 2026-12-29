"""A searchable tenant inbox doubles as a transactional outbox for approved destinations."""

import asyncio
import json
import secrets
from uuid import uuid4

import httpx

from .feeds import matches, tokens
from .monitor import Rejected, _source
from .net import Refused
from .revisions import expand_event

KINDS = ("opened", "edited", "closed", "reopened")


def rules_for(tx, sid):
    return tx.many(
        """SELECT id,source_id,label,keywords,city,excludes,kinds,hook,enabled
            FROM rw_rule WHERE source_id=? ORDER BY created_ms DESC,id""",
        (sid,),
    )


def publish(tx, source, events):
    # Never fan out the first full import. A filter leaving the match set is also relevant.
    candidates = [e for e in events if e["kind"] != "baseline"]
    if not candidates:
        return
    rules = [r for r in rules_for(tx, source["id"]) if r["enabled"]]
    if not rules:
        return
    records = []
    for raw in candidates:
        event = expand_event(raw)
        for rule in rules:
            if event["kind"] not in rule["kinds"].split(","):
                continue
            spec = dict(rule, exclude=rule["excludes"])
            if not any(v and matches(spec, v) for v in (event["before"], event["after"])):
                continue
            records.append(
                (
                    uuid4().hex,
                    rule["id"],
                    event["id"],
                    event["occurred_ms"],
                    "pending" if rule["hook"] else "inbox",
                    event["occurred_ms"],
                )
            )
    tx.batch(
        """INSERT INTO rw_notice(id,rule_id,event_id,created_ms,stage,available_ms)
        VALUES(?,?,?,?,?,?) ON CONFLICT(rule_id,event_id) DO NOTHING""",
        records,
    )


def _ticket(tx, tenant, nid, lock=True):
    row = tx.one(
        """SELECT * FROM rw_notice n WHERE n.id=? AND EXISTS(
       SELECT 1 FROM rw_rule r JOIN rw_source s ON s.id=r.source_id
       WHERE r.id=n.rule_id AND s.tenant=?)"""
        + (tx.lock() if lock else ""),
        (nid, tenant),
    )
    if row is None:
        raise Rejected("not_found", 404)
    return row


class Subscriptions:
    def __init__(self, db, hooks=None):
        self.db = db
        self.hooks = hooks or {}

    def add(self, tenant, sid, label, keywords="", city="", exclude="", kinds=KINDS, hook=""):
        if not label.strip() or not kinds or not set(kinds) <= set(KINDS):
            raise Rejected("invalid_rule", 422)
        if hook and (tenant, hook) not in self.hooks:
            raise Rejected("unknown_channel", 422)

        def norm(text):
            return sorted(set(tokens(text)))

        names = ",".join(sorted(set(kinds)))
        spec = json.dumps([norm(keywords), norm(city), norm(exclude), names, hook], ensure_ascii=False)
        with self.db.tx() as tx:
            _source(tx, tenant, sid, True)
            current = tx.one(
                "SELECT id,enabled FROM rw_rule WHERE source_id=? AND signature=?", (sid, spec)
            )
            if current:
                if not current["enabled"]:
                    tx.execute("UPDATE rw_rule SET enabled=1 WHERE id=?", (current["id"],))
                return {"id": current["id"], "reused": True}
            if tx.one("SELECT count(*) AS n FROM rw_rule WHERE source_id=?", (sid,))["n"] >= 32:
                raise Rejected("rule_limit", 429)
            rid = uuid4().hex
            tx.execute(
                """INSERT INTO rw_rule
               (id,source_id,label,keywords,city,excludes,kinds,hook,signature,created_ms)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (rid, sid, label.strip(), keywords, city, exclude, names, hook, spec, tx.now()),
            )
            return {"id": rid, "reused": False}

    def enable(self, tenant, sid, rid, enabled):
        with self.db.tx() as tx:
            _source(tx, tenant, sid, True)
            if not tx.one("SELECT id FROM rw_rule WHERE id=? AND source_id=?", (rid, sid)):
                raise Rejected("not_found", 404)
            tx.execute("UPDATE rw_rule SET enabled=? WHERE id=?", (int(enabled), rid))
            if not enabled:
                # Revoke queued sends. In-flight HTTP cannot be retracted.
                tx.execute(
                    """UPDATE rw_notice SET stage='cancelled' WHERE rule_id=?
                        AND stage='pending'""",
                    (rid,),
                )

    def read(self, tenant, nid):
        with self.db.tx() as tx:
            _ticket(tx, tenant, nid)
            tx.execute("UPDATE rw_notice SET read_ms=COALESCE(read_ms,?) WHERE id=?", (tx.now(), nid))

    def retry(self, tenant, nid):
        with self.db.tx() as tx:
            n = _ticket(tx, tenant, nid)
            if n["stage"] != "dead":
                raise Rejected("not_dead")
            if not tx.one("SELECT id FROM rw_rule WHERE id=? AND enabled=1", (n["rule_id"],)):
                raise Rejected("disabled_rule")
            tx.execute(
                """UPDATE rw_notice SET stage='pending',cycle=cycle+1,attempts=0,
                     available_ms=?,last_error=NULL WHERE id=?""",
                (tx.now(), nid),
            )

    def history(self, tenant, nid):
        with self.db.tx(False) as tx:
            _ticket(tx, tenant, nid, False)
            return tx.many("SELECT * FROM rw_delivery WHERE notice_id=? ORDER BY cycle,attempt", (nid,))


class Dispatcher:
    def __init__(self, db, hooks, network, max_attempts=5):
        self.db = db
        self.hooks = hooks
        self.network = network
        self.max_attempts = max_attempts

    def claim(self):
        with self.db.tx() as tx:
            now = tx.now()
            n = tx.one(
                """SELECT * FROM rw_notice WHERE
              (stage='pending' AND available_ms<=?) OR (stage='sending' AND expires_ms<=?)
              ORDER BY available_ms,id LIMIT 1"""
                + tx.lock(skip=True),
                (now, now),
            )
            if not n:
                return None
            info = tx.one(
                """SELECT r.hook,r.enabled,r.label,s.tenant,s.code,e.*
              FROM rw_rule r JOIN rw_source s ON r.source_id=s.id JOIN rw_event e ON e.id=?
              WHERE r.id=?""",
                (n["event_id"], n["rule_id"]),
            )
            if n["stage"] == "sending":
                tx.execute(
                    """UPDATE rw_delivery SET result='expired',finished_ms=?
                 WHERE notice_id=? AND cycle=? AND attempt=?""",
                    (now, n["id"], n["cycle"], n["attempts"]),
                )
            if not info["enabled"] or n["attempts"] >= self.max_attempts:
                tx.execute(
                    """UPDATE rw_notice SET stage=?,lease=NULL,expires_ms=NULL,last_error=?
                 WHERE id=?""",
                    (
                        "dead" if info["enabled"] else "cancelled",
                        "lease_expired" if info["enabled"] else "disabled_rule",
                        n["id"],
                    ),
                )
                return None
            lease = uuid4().hex
            attempt = n["attempts"] + 1
            tx.execute(
                """UPDATE rw_notice SET stage='sending',lease=?,expires_ms=?,attempts=? WHERE id=?""",
                (lease, now + 45000, attempt, n["id"]),
            )
            tx.execute(
                "INSERT INTO rw_delivery(notice_id,cycle,attempt,started_ms) VALUES(?,?,?,?)",
                (n["id"], n["cycle"], attempt, now),
            )
            event = expand_event(info)
            message = {
                "notice_id": n["id"],
                "event_id": event["id"],
                "source": info["code"],
                "subscription": info["label"],
                "at_ms": event["occurred_ms"],
                "kind": event["kind"],
                "fields": event["fields"],
                "role": event["after"] or event["before"],
            }
            return {
                "id": n["id"],
                "lease": lease,
                "body": message,
                "channel": (info["tenant"], info["hook"]),
            }

    def complete(self, ticket, status=None, retry_after=0, error=None):
        with self.db.tx() as tx:
            n = tx.one("SELECT * FROM rw_notice WHERE id=?" + tx.lock(), (ticket["id"],))
            now = tx.now()
            if not n or n["lease"] != ticket["lease"] or n["expires_ms"] <= now:
                raise Rejected("lost_lease")
            success = status is not None and 200 <= status < 300
            transient = status is None or status in (408, 425, 429) or status >= 500
            active = tx.one("SELECT enabled FROM rw_rule WHERE id=?", (n["rule_id"],))["enabled"]
            result = None if success else error or f"http_{status}"
            if success:
                stage = "sent"
            elif not active:
                stage = "cancelled"
            elif transient and n["attempts"] < self.max_attempts and error != "missing_channel":
                stage = "pending"
            else:
                stage = "dead"
            delay = max(retry_after, min(3600, 3 * 2 ** (n["attempts"] - 1)) + secrets.randbelow(3))
            tx.execute(
                """UPDATE rw_notice SET lease=NULL,expires_ms=NULL,stage=?,last_error=?,
                available_ms=? WHERE id=?""",
                (stage, result, now + delay * 1000, n["id"]),
            )
            tx.execute(
                """UPDATE rw_delivery SET result=?,finished_ms=?,status=?
                      WHERE notice_id=? AND cycle=? AND attempt=?""",
                (result or "sent", now, status, n["id"], n["cycle"], n["attempts"]),
            )
            return stage

    async def once(self):
        ticket = await asyncio.to_thread(self.claim)
        if not ticket:
            return None
        hook = self.hooks.get(ticket["channel"])
        if not hook:
            return await asyncio.to_thread(self.complete, ticket, error="missing_channel")
        try:
            reply = await self.network.deliver(hook, ticket["id"], ticket["body"])
        except (OSError, httpx.HTTPError, Refused):
            return await asyncio.to_thread(self.complete, ticket, error="delivery_failed")
        return await asyncio.to_thread(self.complete, ticket, reply.status, reply.retry_after)
