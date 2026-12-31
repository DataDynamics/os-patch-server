-- 리포트를 만들 대상. 파일을 만든 뒤에 지우므로 중간에 실패하거나 Server가 꺼져도 다시 시도한다.
CREATE TABLE report_queue (
    seq        INTEGER PRIMARY KEY AUTOINCREMENT,
    kind       TEXT NOT NULL CHECK (kind IN ('plan', 'result', 'job')),
    subject_id TEXT NOT NULL,
    UNIQUE (kind, subject_id)
);
CREATE TABLE reports (
    kind       TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    file       TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (kind, subject_id)
);

-- 어떤 경로로 끝나든 빠지지 않도록 상태가 바뀌는 순간에 등록한다. 만드는 중에 다시 등록되면 seq가 달라진다.
CREATE TRIGGER campaigns_report AFTER UPDATE OF state ON campaigns
WHEN new.state != old.state AND new.state IN ('REVIEW', 'COMPLETED', 'CANCELLED')
BEGIN
    DELETE FROM report_queue WHERE subject_id = new.id
        AND kind = CASE new.state WHEN 'REVIEW' THEN 'plan' ELSE 'result' END;
    INSERT INTO report_queue (kind, subject_id)
        VALUES (CASE new.state WHEN 'REVIEW' THEN 'plan' ELSE 'result' END, new.id);
END;
CREATE TRIGGER jobs_report AFTER UPDATE OF state ON jobs
WHEN new.campaign_id IS NULL AND new.state IN ('SUCCEEDED', 'FAILED') AND new.state != old.state
BEGIN
    DELETE FROM report_queue WHERE kind = 'job' AND subject_id = new.id;
    INSERT INTO report_queue (kind, subject_id) VALUES ('job', new.id);
END;
-- 배포를 종료한 뒤에 도착한 결과로 리포트를 갱신한다.
CREATE TRIGGER jobs_report_late AFTER UPDATE OF state ON jobs
WHEN new.state != old.state AND new.state IN ('SUCCEEDED', 'FAILED', 'CANCELLED', 'EXPIRED', 'UNKNOWN')
    AND EXISTS (SELECT 1 FROM campaigns
                WHERE id = new.campaign_id AND state IN ('COMPLETED', 'CANCELLED'))
BEGIN
    DELETE FROM report_queue WHERE kind = 'result' AND subject_id = new.campaign_id;
    INSERT INTO report_queue (kind, subject_id) VALUES ('result', new.campaign_id);
END;
