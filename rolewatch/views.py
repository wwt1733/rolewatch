"""All source, event, and inbox lookups take a tenant from the authenticated request."""

import json

from .monitor import _source
from .revisions import expand_event
from .subscriptions import rules_for


class Views:
    def __init__(self, db):
        self.db = db

    def sources(self, tenant):
        with self.db.tx(False) as tx:
            return tx.many(
                """SELECT id,code,label,manual,enabled,next_ms,last_ms,success_ms,
                last_result,last_error,polls,streak,failures,pending,base_s,ceiling_s,
                (SELECT COUNT(*) FROM rw_role r WHERE r.source_id=s.id AND r.state='active') AS active,
                (SELECT COUNT(*) FROM rw_event e WHERE e.source_id=s.id AND e.kind<>'baseline') AS changes,
                (SELECT COUNT(*) FROM rw_notice n JOIN rw_rule t ON n.rule_id=t.id
                    WHERE t.source_id=s.id AND n.read_ms IS NULL) AS unread
                FROM rw_source s WHERE tenant=? ORDER BY created_ms,id""",
                (tenant,),
            )

    def roles(self, tenant, sid, offset, limit, state):
        with self.db.tx(False) as tx:
            _source(tx, tenant, sid)
            params = [sid]
            clause = " WHERE source_id=?"
            if state != "all":
                clause += " AND state=?"
                params.append(state)
            total = tx.one("SELECT count(*) AS n FROM rw_role" + clause, params)["n"]
            rows = tx.many(
                """SELECT id,reference,current_body,state,version,misses,last_seen_ms,changed_ms
                     FROM rw_role"""
                + clause
                + " ORDER BY changed_ms DESC,reference LIMIT ? OFFSET ?",
                [*params, limit, offset],
            )
            for row in rows:
                row["detail"] = json.loads(row.pop("current_body"))
            return {"total": total, "offset": offset, "items": rows}

    def events(self, tenant, sid, role_id, limit, offset):
        with self.db.tx(False) as tx:
            _source(tx, tenant, sid)
            query = """SELECT e.*,r.reference FROM rw_event e JOIN rw_role r ON r.id=e.role_id
              WHERE e.source_id=?"""
            args = [sid]
            if role_id:
                query += " AND e.role_id=?"
                args.append(role_id)
            else:
                query += " AND e.kind<>'baseline'"
            return [
                expand_event(e)
                for e in tx.many(
                    query + " ORDER BY e.poll_no DESC,r.reference LIMIT ? OFFSET ?",
                    [*args, limit, offset],
                )
            ]

    def overview(self, tenant, sid):
        with self.db.tx(False) as tx:
            _source(tx, tenant, sid)
            polls = tx.many(
                "SELECT * FROM rw_poll WHERE source_id=? ORDER BY seq DESC LIMIT 40", (sid,)
            )
            rules = rules_for(tx, sid)
            return {"polls": polls, "rules": rules}

    def inbox(self, tenant, sid, limit, offset, unread):
        with self.db.tx(False) as tx:
            _source(tx, tenant, sid)
            query = """SELECT n.id,n.read_ms,n.stage,n.created_ms,n.attempts,n.last_error,n.cycle,r.label,
                        r.hook,e.id AS event_id,e.kind,e.role_id,e.old_body,e.new_body
                 FROM rw_rule r JOIN rw_notice n ON r.id=n.rule_id JOIN rw_event e ON n.event_id=e.id
                 WHERE r.source_id=?"""
            if unread:
                query += " AND n.read_ms IS NULL"
            records = tx.many(
                query + " ORDER BY n.created_ms DESC,n.id LIMIT ? OFFSET ?", (sid, limit, offset)
            )
            for row in records:
                old, new = row.pop("old_body"), row.pop("new_body")
                row["title"] = json.loads(new or old)["title"]
            return records
