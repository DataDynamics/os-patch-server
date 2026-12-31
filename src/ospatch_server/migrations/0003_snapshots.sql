-- 반입한 repo. 내용은 바뀌지 않으며, 삭제해도 이력 조회를 위해 행은 남긴다.
CREATE TABLE snapshots (
    id             TEXT PRIMARY KEY NOT NULL,
    kind           TEXT NOT NULL CHECK (kind IN ('mirror', 'upload')),
    os_id          TEXT NOT NULL,
    os_major       TEXT NOT NULL,
    arch           TEXT NOT NULL,
    repos          TEXT NOT NULL,
    package_count  INTEGER NOT NULL,
    size_bytes     INTEGER NOT NULL,
    has_advisories INTEGER NOT NULL CHECK (has_advisories IN (0, 1)),
    created_by     TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    deleted_at     TEXT
);

-- 직접 올린 RPM. 같은 버전 이름에 다른 내용이 섞이는 것을 막고 반입 경로를 추적한다.
CREATE TABLE snapshot_rpms (
    snapshot_id TEXT NOT NULL REFERENCES snapshots (id),
    nevra       TEXT NOT NULL,
    sha256      TEXT NOT NULL,
    signed      INTEGER NOT NULL CHECK (signed IN (0, 1)),
    PRIMARY KEY (snapshot_id, nevra)
) WITHOUT ROWID;
CREATE INDEX ix_snapshot_rpms_nevra ON snapshot_rpms (nevra);
