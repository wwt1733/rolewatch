CREATE TABLE rw_rule (
 id TEXT PRIMARY KEY,
 source_id TEXT NOT NULL REFERENCES rw_source(id) ON DELETE CASCADE,
 label TEXT NOT NULL,
 keywords TEXT NOT NULL,
 city TEXT NOT NULL,
 excludes TEXT NOT NULL,
 kinds TEXT NOT NULL,
 hook TEXT NOT NULL,
 signature TEXT NOT NULL,
 created_ms BIGINT NOT NULL,
 enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
 UNIQUE(source_id,signature)
);
CREATE TABLE rw_notice(
 id TEXT PRIMARY KEY,
 rule_id TEXT NOT NULL REFERENCES rw_rule(id) ON DELETE CASCADE,
 event_id TEXT NOT NULL REFERENCES rw_event(id) ON DELETE CASCADE,
 created_ms BIGINT NOT NULL,
 read_ms BIGINT,
 stage TEXT NOT NULL CHECK(stage IN ('inbox','pending','sending','sent','dead','cancelled')),
 available_ms BIGINT NOT NULL,
 attempts INTEGER NOT NULL DEFAULT 0,
 cycle INTEGER NOT NULL DEFAULT 0,
 lease TEXT,
 expires_ms BIGINT,
 last_error TEXT,
 UNIQUE(rule_id,event_id)
);
CREATE INDEX rw_notice_poll ON rw_notice(stage,available_ms,expires_ms);
CREATE INDEX rw_notice_inbox ON rw_notice(rule_id,created_ms DESC);
CREATE TABLE rw_delivery(
 notice_id TEXT NOT NULL REFERENCES rw_notice(id) ON DELETE CASCADE,
 cycle INTEGER NOT NULL,
 attempt INTEGER NOT NULL,
 started_ms BIGINT NOT NULL,
 finished_ms BIGINT,
 result TEXT,
 status INTEGER,
 PRIMARY KEY(notice_id,cycle,attempt)
);
