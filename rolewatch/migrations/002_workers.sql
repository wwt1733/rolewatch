CREATE TABLE rw_worker(
 id TEXT PRIMARY KEY,
 slots INTEGER NOT NULL,
 touched_ms BIGINT NOT NULL
);
CREATE INDEX rw_workers_live ON rw_worker(touched_ms);
