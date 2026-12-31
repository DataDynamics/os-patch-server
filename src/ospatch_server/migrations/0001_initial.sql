-- 시각은 모두 UTC, 고정 길이 ISO 8601 문자열이라 문자열 비교로 순서를 판단할 수 있다.
CREATE TABLE hosts (
    id                     TEXT PRIMARY KEY NOT NULL,
    machine_id             TEXT NOT NULL UNIQUE,
    hostname               TEXT NOT NULL,
    status                 TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'retired')),
    ip_address             TEXT,
    os_id                  TEXT NOT NULL,
    os_version             TEXT NOT NULL,
    arch                   TEXT NOT NULL,
    kernel                 TEXT,
    boot_id                TEXT,
    agent_version          TEXT NOT NULL,
    reboot_required        INTEGER CHECK (reboot_required IN (0, 1)),
    reboot_reason          TEXT,
    repos                  TEXT NOT NULL DEFAULT '[]',
    enrolled_at            TEXT NOT NULL,
    last_seen_at           TEXT,
    inventory_at           TEXT,
    inventory_requested_at TEXT
);

CREATE TABLE host_tokens (
    token_hash TEXT PRIMARY KEY NOT NULL,
    host_id    TEXT NOT NULL REFERENCES hosts (id),
    issued_at  TEXT NOT NULL,
    revoked_at TEXT
);
CREATE UNIQUE INDEX uq_host_tokens_active ON host_tokens (host_id) WHERE revoked_at IS NULL;

CREATE TABLE host_packages (
    host_id TEXT NOT NULL REFERENCES hosts (id),
    name    TEXT NOT NULL,
    epoch   INTEGER NOT NULL,
    version TEXT NOT NULL,
    release TEXT NOT NULL,
    arch    TEXT NOT NULL,
    PRIMARY KEY (host_id, name, epoch, version, release, arch)
) WITHOUT ROWID;

CREATE TABLE audit_logs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    actor      TEXT NOT NULL,
    action     TEXT NOT NULL,
    target     TEXT NOT NULL,
    detail     TEXT NOT NULL,
    source_ip  TEXT
);
CREATE TRIGGER audit_logs_no_update BEFORE UPDATE ON audit_logs
BEGIN SELECT RAISE(ABORT, 'audit_logs is append-only'); END;
CREATE TRIGGER audit_logs_no_delete BEFORE DELETE ON audit_logs
BEGIN SELECT RAISE(ABORT, 'audit_logs is append-only'); END;
