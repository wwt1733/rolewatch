CREATE TABLE rw_source(
 id TEXT PRIMARY KEY,
 tenant TEXT NOT NULL,
 code TEXT NOT NULL,
 label TEXT NOT NULL,
 manual INTEGER NOT NULL CHECK(manual IN (0,1)),
 enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
 base_s INTEGER NOT NULL,
 ceiling_s INTEGER NOT NULL,
 created_ms BIGINT NOT NULL,
 next_ms BIGINT NOT NULL,
 last_ms BIGINT,
 success_ms BIGINT,
 retry_ms BIGINT NOT NULL DEFAULT 0,
 last_result TEXT,
 last_error TEXT,
 polls INTEGER NOT NULL DEFAULT 0,
 initialized INTEGER NOT NULL DEFAULT 0,
 streak INTEGER NOT NULL DEFAULT 0,
 failures INTEGER NOT NULL DEFAULT 0,
 pending INTEGER NOT NULL DEFAULT 0,
 etag TEXT,
 modified TEXT,
 lease TEXT,
 expires_ms BIGINT,
 UNIQUE(tenant,code)
);
CREATE INDEX rw_due ON rw_source(enabled,manual,next_ms,expires_ms);
CREATE TABLE rw_poll(
 source_id TEXT NOT NULL REFERENCES rw_source(id) ON DELETE CASCADE,
 seq INTEGER NOT NULL,
 at_ms BIGINT NOT NULL,
 outcome TEXT NOT NULL,
 detail TEXT,
 latency_ms INTEGER NOT NULL DEFAULT 0,
 status INTEGER,
 observed INTEGER,
 emitted INTEGER NOT NULL DEFAULT 0,
 next_ms BIGINT NOT NULL,
 PRIMARY KEY(source_id,seq)
);
CREATE TABLE rw_role(
 id TEXT PRIMARY KEY,
 source_id TEXT NOT NULL REFERENCES rw_source(id) ON DELETE CASCADE,
 reference TEXT NOT NULL,
 current_body TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('active','closed')),
 version INTEGER NOT NULL,
 misses INTEGER NOT NULL DEFAULT 0,
 last_seen_ms BIGINT NOT NULL,
 changed_ms BIGINT NOT NULL,
 UNIQUE(source_id,reference)
);
CREATE INDEX rw_role_state ON rw_role(source_id,state,changed_ms);
CREATE TABLE rw_event(
 id TEXT PRIMARY KEY,
 source_id TEXT NOT NULL REFERENCES rw_source(id) ON DELETE CASCADE,
 role_id TEXT NOT NULL REFERENCES rw_role(id) ON DELETE CASCADE,
 version INTEGER NOT NULL,
 occurred_ms BIGINT NOT NULL,
 poll_no INTEGER NOT NULL,
 kind TEXT NOT NULL CHECK(kind IN ('baseline','opened','edited','closed','reopened')),
 old_body TEXT,
 new_body TEXT,
 UNIQUE(role_id,version)
);
CREATE INDEX rw_event_time ON rw_event(source_id,occurred_ms DESC,id);
