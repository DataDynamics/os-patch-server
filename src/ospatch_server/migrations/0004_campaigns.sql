-- 여러 서버에 같은 조건으로 배포하는 일괄 작업. 대상은 만들 때 고정한다.
CREATE TABLE campaigns (
    id                 TEXT PRIMARY KEY NOT NULL,
    name               TEXT NOT NULL,
    state              TEXT NOT NULL CHECK (state IN (
                           'PLANNING', 'REVIEW', 'RUNNING', 'PAUSED', 'COMPLETED', 'CANCELLED')),
    message            TEXT NOT NULL,
    params             TEXT NOT NULL,
    parallel           INTEGER NOT NULL,
    max_failures       INTEGER NOT NULL,
    pause_after_canary INTEGER NOT NULL CHECK (pause_after_canary IN (0, 1)),
    canary_done        INTEGER NOT NULL CHECK (canary_done IN (0, 1)),
    requested_by       TEXT NOT NULL,
    approved_by        TEXT,
    created_at         TEXT NOT NULL,
    finished_at        TEXT
);
CREATE TRIGGER campaigns_no_delete BEFORE DELETE ON campaigns
BEGIN SELECT RAISE(ABORT, 'campaigns cannot be deleted'); END;
CREATE TRIGGER campaigns_final BEFORE UPDATE ON campaigns
WHEN old.state IN ('COMPLETED', 'CANCELLED')
BEGIN SELECT RAISE(ABORT, 'finished campaigns cannot be changed'); END;

CREATE TABLE campaign_hosts (
    campaign_id     TEXT NOT NULL REFERENCES campaigns (id),
    host_id         TEXT NOT NULL REFERENCES hosts (id),
    position        INTEGER NOT NULL,
    canary          INTEGER NOT NULL CHECK (canary IN (0, 1)),
    plan_job_id     TEXT REFERENCES jobs (id),
    apply_job_id    TEXT REFERENCES jobs (id),
    -- 값이 있으면 배포에서 뺀 이유다.
    excluded_reason TEXT,
    -- 관리자가 이 서버의 실패를 확인하고 배포를 재개했다.
    accepted        INTEGER NOT NULL DEFAULT 0 CHECK (accepted IN (0, 1)),
    PRIMARY KEY (campaign_id, host_id)
);
CREATE INDEX ix_campaign_hosts_host ON campaign_hosts (host_id);
CREATE TRIGGER campaign_hosts_no_delete BEFORE DELETE ON campaign_hosts
BEGIN SELECT RAISE(ABORT, 'campaign_hosts cannot be deleted'); END;
CREATE TRIGGER campaign_hosts_final BEFORE UPDATE ON campaign_hosts
WHEN (SELECT state FROM campaigns WHERE id = old.campaign_id) IN ('COMPLETED', 'CANCELLED')
BEGIN SELECT RAISE(ABORT, 'finished campaigns cannot be changed'); END;

ALTER TABLE jobs ADD COLUMN campaign_id TEXT REFERENCES campaigns (id);
