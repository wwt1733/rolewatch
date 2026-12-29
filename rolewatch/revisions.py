"""Compare entire valid observations, never incomplete pages of results."""

import json
from dataclasses import dataclass, field
from uuid import uuid4

from .feeds import InvalidFeed, Role


@dataclass
class Delta:
    inserts: list = field(default_factory=list)
    updates: list = field(default_factory=list)
    events: list = field(default_factory=list)
    pending: int = 0

    def flush(self, tx):
        tx.batch(
            """INSERT INTO rw_role
        (id,source_id,reference,current_body,state,version,last_seen_ms,changed_ms)
        VALUES(?,?,?,?,'active',1,?,?)""",
            self.inserts,
        )
        tx.batch(
            """UPDATE rw_role SET current_body=?,state=?,version=?,misses=?,
                 last_seen_ms=?,changed_ms=? WHERE id=?""",
            self.updates,
        )
        tx.batch(
            """INSERT INTO rw_event
            (id,source_id,role_id,version,occurred_ms,poll_no,kind,old_body,new_body)
            VALUES(?,?,?,?,?,?,?,?,?)""",
            [
                tuple(
                    row[k]
                    for k in (
                        "id",
                        "source_id",
                        "role_id",
                        "version",
                        "occurred_ms",
                        "poll_no",
                        "kind",
                        "old_body",
                        "new_body",
                    )
                )
                for row in self.events
            ],
        )


def compare(source, previous, roles: dict[str, Role], now: int) -> Delta:
    if not roles:
        raise InvalidFeed("empty_snapshot")
    active = {row["reference"] for row in previous if row["state"] == "active"}
    if len(active) >= 8 and len(active - roles.keys()) * 5 > len(active) * 3:
        raise InvalidFeed("suspicious_drop")
    delta = Delta()
    prior = {row["reference"]: row for row in previous}

    def note(rid, version, kind, before, after):
        delta.events.append(
            dict(
                id=uuid4().hex,
                source_id=source["id"],
                role_id=rid,
                version=version,
                occurred_ms=now,
                poll_no=source["polls"] + 1,
                kind=kind,
                old_body=before,
                new_body=after,
            )
        )

    for ref, row in roles.items():
        encoded = row.encoded()
        old = prior.get(ref)
        if not old:
            rid = uuid4().hex
            delta.inserts.append((rid, source["id"], ref, encoded, now, now))
            note(rid, 1, "opened" if source["initialized"] else "baseline", None, encoded)
            continue
        version = old["version"]
        changed = old["changed_ms"]
        if old["state"] == "closed" or old["current_body"] != encoded:
            version += 1
            changed = now
            note(
                old["id"],
                version,
                "reopened" if old["state"] == "closed" else "edited",
                old["current_body"],
                encoded,
            )
        delta.updates.append((encoded, "active", version, 0, now, changed, old["id"]))

    for ref in sorted(active - roles.keys()):
        old = prior[ref]
        missed = old["misses"] + 1
        closed = missed >= 2
        version = old["version"] + int(closed)
        if closed:
            note(old["id"], version, "closed", old["current_body"], None)
        else:
            delta.pending += 1
        delta.updates.append(
            (
                old["current_body"],
                "closed" if closed else "active",
                version,
                missed,
                old["last_seen_ms"],
                now if closed else old["changed_ms"],
                old["id"],
            )
        )
    return delta


def expand_event(event):
    """Expose changed field names and a pair of snapshots for side-by-side review."""
    result = dict(event)
    old = json.loads(result.pop("old_body") or "null")
    new = json.loads(result.pop("new_body") or "null")
    fields = sorted(k for k in (old or {}) if new and old[k] != new.get(k))
    return dict(result, before=old, after=new, fields=fields)
