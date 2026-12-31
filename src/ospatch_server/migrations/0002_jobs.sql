-- 서버 1대에 대한 작업 1건이 1행이다. 호스트명과 OS는 작업 당시 값을 복사해 둔다.
CREATE TABLE jobs (
    id            TEXT PRIMARY KEY NOT NULL,
    host_id       TEXT NOT NULL REFERENCES hosts (id),
    type          TEXT NOT NULL CHECK (type IN ('patch.plan', 'patch.apply')),
    state         TEXT NOT NULL CHECK (state IN (
                      'PENDING', 'DISPATCHED', 'PRECHECK', 'DOWNLOADING', 'INSTALLING', 'VERIFYING',
                      'UNKNOWN', 'SUCCEEDED', 'FAILED', 'CANCELLED', 'EXPIRED')),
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
    result        TEXT
);
CREATE INDEX ix_jobs_host ON jobs (host_id, created_at);
-- 한 서버에서 두 작업이 동시에 진행되지 않게 한다.
CREATE UNIQUE INDEX uq_jobs_active ON jobs (host_id)
    WHERE state NOT IN ('SUCCEEDED', 'FAILED', 'CANCELLED', 'EXPIRED');
CREATE TRIGGER jobs_no_delete BEFORE DELETE ON jobs
BEGIN SELECT RAISE(ABORT, 'jobs cannot be deleted'); END;
CREATE TRIGGER jobs_final BEFORE UPDATE ON jobs
WHEN old.state IN ('SUCCEEDED', 'FAILED', 'CANCELLED', 'EXPIRED')
BEGIN SELECT RAISE(ABORT, 'finished jobs cannot be changed'); END;

-- agent_seq가 NULL이면 Server가 남긴 기록이다. Agent의 재전송은 UNIQUE로 걸러진다.
CREATE TABLE job_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      TEXT NOT NULL REFERENCES jobs (id),
    agent_seq   INTEGER,
    state       TEXT NOT NULL,
    message     TEXT NOT NULL,
    agent_time  TEXT,
    received_at TEXT NOT NULL,
    UNIQUE (job_id, agent_seq)
);
CREATE TRIGGER job_events_no_update BEFORE UPDATE ON job_events
BEGIN SELECT RAISE(ABORT, 'job_events is append-only'); END;
CREATE TRIGGER job_events_no_delete BEFORE DELETE ON job_events
BEGIN SELECT RAISE(ABORT, 'job_events is append-only'); END;

-- patch.plan은 예정된 변경, patch.apply는 RPM DB를 비교해 확인한 실제 변경이다.
CREATE TABLE job_package_changes (
    job_id  TEXT NOT NULL REFERENCES jobs (id),
    action  TEXT NOT NULL,
    name    TEXT NOT NULL,
    arch    TEXT NOT NULL,
    old_evr TEXT NOT NULL,
    new_evr TEXT NOT NULL,
    repo    TEXT NOT NULL,
    PRIMARY KEY (job_id, name, arch, old_evr, new_evr)
) WITHOUT ROWID;
CREATE INDEX ix_job_package_changes_name ON job_package_changes (name);
CREATE TRIGGER job_package_changes_no_update BEFORE UPDATE ON job_package_changes
BEGIN SELECT RAISE(ABORT, 'job_package_changes is append-only'); END;
CREATE TRIGGER job_package_changes_no_delete BEFORE DELETE ON job_package_changes
BEGIN SELECT RAISE(ABORT, 'job_package_changes is append-only'); END;

CREATE TABLE job_logs (
    job_id     TEXT NOT NULL REFERENCES jobs (id),
    offset     INTEGER NOT NULL,
    end_offset INTEGER NOT NULL,
    data       TEXT NOT NULL,
    PRIMARY KEY (job_id, offset)
);
