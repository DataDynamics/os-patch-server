-- CHECK 제약을 바꾸려면 테이블을 다시 만들어야 한다. db.migrate가 외래 키 검사를 끄고 실행한다.
CREATE TABLE jobs_new (
    id            TEXT PRIMARY KEY NOT NULL,
    host_id       TEXT NOT NULL REFERENCES hosts (id),
    type          TEXT NOT NULL CHECK (type IN ('patch.plan', 'patch.apply', 'host.reboot')),
    state         TEXT NOT NULL CHECK (state IN (
                      'PENDING', 'DISPATCHED', 'PRECHECK', 'DOWNLOADING', 'INSTALLING', 'REBOOTING',
                      'VERIFYING', 'UNKNOWN', 'SUCCEEDED', 'FAILED', 'CANCELLED', 'EXPIRED')),
    params        TEXT NOT NULL,
    plan_job_id   TEXT REFERENCES jobs (id),
    hostname      TEXT NOT NULL,
    os_id         TEXT NOT NULL,
    os_version    TEXT NOT NULL,
    requested_by  TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    expires_at    TEXT NOT NULL,
    dispatched_at TEXT,
    finished_at   TEXT,
    failure_code  TEXT,
    message       TEXT,
    result        TEXT,
    campaign_id   TEXT REFERENCES campaigns (id)
);
INSERT INTO jobs_new (id, host_id, type, state, params, plan_job_id, hostname, os_id, os_version,
                      requested_by, created_at, expires_at, dispatched_at, finished_at, failure_code,
                      message, result, campaign_id)
SELECT id, host_id, type, state, params, plan_job_id, hostname, os_id, os_version,
       requested_by, created_at, expires_at, dispatched_at, finished_at, failure_code,
       message, result, campaign_id FROM jobs;
DROP TABLE jobs;
ALTER TABLE jobs_new RENAME TO jobs;
CREATE INDEX ix_jobs_host ON jobs (host_id, created_at);
CREATE UNIQUE INDEX uq_jobs_active ON jobs (host_id)
    WHERE state NOT IN ('SUCCEEDED', 'FAILED', 'CANCELLED', 'EXPIRED');
CREATE TRIGGER jobs_no_delete BEFORE DELETE ON jobs
BEGIN SELECT RAISE(ABORT, 'jobs cannot be deleted'); END;
CREATE TRIGGER jobs_final BEFORE UPDATE ON jobs
WHEN old.state IN ('SUCCEEDED', 'FAILED', 'CANCELLED', 'EXPIRED')
BEGIN SELECT RAISE(ABORT, 'finished jobs cannot be changed'); END;

ALTER TABLE campaigns ADD COLUMN reboot TEXT NOT NULL DEFAULT 'never'
    CHECK (reboot IN ('never', 'if_required', 'always'));
ALTER TABLE campaign_hosts ADD COLUMN reboot_job_id TEXT REFERENCES jobs (id);
