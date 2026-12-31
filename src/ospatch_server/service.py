"""등록, 인벤토리, 서버 상태 변경 규칙. DB 연결과 검증된 dict만 받는다."""
import hashlib
import json
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address
from sqlite3 import Connection

from .presence import Presence

PENDING = "pending"
APPROVED = "approved"
RETIRED = "retired"

IDENTITY = ("hostname", "os_id", "os_version", "arch", "agent_version")
INVENTORY = (*IDENTITY, "kernel", "boot_id", "reboot_required", "reboot_reason")


class ServiceError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def timestamp(value: datetime | None = None) -> str:
    value = value or datetime.now(timezone.utc)
    return value.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def audit(db: Connection, actor: str, action: str, target: str, ip: str | None,
          hostname: str, status: str) -> None:
    detail = json.dumps({"hostname": hostname, "status": status}, ensure_ascii=False)
    db.execute(
        "INSERT INTO audit_logs (created_at, actor, action, target, detail, source_ip)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (timestamp(), actor, action, target, detail, ip),
    )


def in_networks(networks, ip: str | None) -> bool:
    try:
        address = ip_address(ip or "")
    except ValueError:
        return False
    # IPv6 소켓으로 들어온 IPv4 접속(::ffff:10.0.0.1)은 IPv4로 비교한다.
    address = getattr(address, "ipv4_mapped", None) or address
    return any(address in network for network in networks)


def enroll(db: Connection, req: dict, ip: str | None, auto_approve_cidrs=()) -> dict:
    host = db.execute("SELECT * FROM hosts WHERE machine_id = ?", (req["machine_id"],)).fetchone()
    if host and db.execute(
        "SELECT 1 FROM host_tokens WHERE host_id = ? AND revoked_at IS NULL", (host["id"],)
    ).fetchone():
        raise ServiceError(
            409,
            f"이미 등록된 machine-id입니다(호스트명: {host['hostname']}). 재설치한 서버라면 "
            "TUI에서 토큰을 초기화하고, 복제한 VM이라면 machine-id를 새로 만드십시오.",
        )
    status = APPROVED if in_networks(auto_approve_cidrs, ip) else PENDING
    values = {key: req[key] for key in IDENTITY}
    values.update(machine_id=req["machine_id"], status=status, ip=ip, now=timestamp())
    if host:
        values["id"] = host["id"]
        db.execute(
            "UPDATE hosts SET hostname = :hostname, os_id = :os_id, os_version = :os_version,"
            " arch = :arch, agent_version = :agent_version, status = :status, ip_address = :ip"
            " WHERE id = :id", values)
    else:
        values["id"] = str(uuid.uuid4())
        db.execute(
            "INSERT INTO hosts (id, machine_id, hostname, status, ip_address, os_id, os_version,"
            " arch, agent_version, enrolled_at) VALUES (:id, :machine_id, :hostname, :status, :ip,"
            " :os_id, :os_version, :arch, :agent_version, :now)", values)
    token = secrets.token_urlsafe(32)
    db.execute(
        "INSERT INTO host_tokens (token_hash, host_id, issued_at) VALUES (?, ?, ?)",
        (hash_token(token), values["id"], values["now"]),
    )
    audit(db, "agent", "host.enroll", values["id"], ip, req["hostname"], status)
    return {"host_id": values["id"], "token": token, "status": status}


def get_host(db: Connection, host_id: str) -> dict:
    host = db.execute("SELECT * FROM hosts WHERE id = ?", (host_id,)).fetchone()
    if host is None:
        raise ServiceError(404, "서버를 찾을 수 없습니다")
    return dict(host)


def authenticate(db: Connection, token: str) -> dict:
    host = db.execute(
        "SELECT h.* FROM hosts h JOIN host_tokens t ON t.host_id = h.id"
        " WHERE t.token_hash = ? AND t.revoked_at IS NULL", (hash_token(token),)
    ).fetchone()
    if host is None:
        raise ServiceError(401, "유효하지 않거나 폐기된 Agent 토큰입니다")
    return dict(host)


def poll(db: Connection, token: str, machine_id: str) -> dict:
    host = authenticate(db, token)
    if host["machine_id"] != machine_id:
        raise ServiceError(403, "토큰과 machine-id가 일치하지 않습니다. 서버를 다시 등록하십시오")
    return host


def needs_inventory(host: dict) -> bool:
    if host["status"] != APPROVED:
        return False
    if host["inventory_at"] is None:
        return True
    requested = host["inventory_requested_at"]
    return requested is not None and requested > host["inventory_at"]


def save_inventory(db: Connection, token: str, req: dict) -> None:
    host = authenticate(db, token)
    if host["status"] != APPROVED:
        raise ServiceError(403, "관리자 승인 전에는 인벤토리를 받을 수 없습니다")
    values = {key: req[key] for key in INVENTORY}
    values.update(id=host["id"], now=timestamp(), repos=json.dumps(req["repos"], ensure_ascii=False))
    assignments = ", ".join(f"{key} = :{key}" for key in (*INVENTORY, "repos"))
    db.execute(f"UPDATE hosts SET {assignments}, inventory_at = :now WHERE id = :id", values)
    # 대부분 이전 수집과 같으므로 달라진 행만 쓴다. set이라 RPM DB의 중복 항목도 하나로 합쳐진다.
    old = {tuple(row) for row in db.execute(
        "SELECT name, epoch, version, release, arch FROM host_packages WHERE host_id = ?",
        (host["id"],))}
    new = {(p["name"], p["epoch"], p["version"], p["release"], p["arch"]) for p in req["packages"]}
    db.executemany(
        "DELETE FROM host_packages WHERE host_id = ? AND name = ? AND epoch = ? AND version = ?"
        " AND release = ? AND arch = ?", ((host["id"], *row) for row in old - new))
    db.executemany(
        "INSERT INTO host_packages (host_id, name, epoch, version, release, arch)"
        " VALUES (?, ?, ?, ?, ?, ?)", ((host["id"], *row) for row in new - old))


def save_presence(db: Connection, items: dict[str, dict]) -> None:
    db.executemany(
        "UPDATE hosts SET last_seen_at = :last_seen_at, ip_address = :ip_address,"
        " agent_version = :agent_version WHERE id = :id",
        [{"id": host_id, **fields} for host_id, fields in items.items()],
    )


def list_hosts(db: Connection, presence: Presence, offline_after_seconds: int,
               query: str = "", host_id: str | None = None) -> list[dict]:
    rows = db.execute(
        "SELECT h.*, (SELECT count(*) FROM host_packages p WHERE p.host_id = h.id) AS package_count"
        " FROM hosts h WHERE (:id IS NULL OR h.id = :id)"
        " AND (:q = '' OR instr(lower(h.hostname), lower(:q)) OR instr(lower(h.os_id), lower(:q))"
        " OR instr(lower(coalesce(h.ip_address, '')), lower(:q))) ORDER BY h.hostname, h.id",
        {"id": host_id, "q": query},
    )
    limit = timestamp(datetime.now(timezone.utc) - timedelta(seconds=offline_after_seconds))
    result = []
    for row in rows:
        host = {**dict(row), **presence.get(row["id"])}
        host["repos"] = json.loads(host["repos"])
        if host["reboot_required"] is not None:
            host["reboot_required"] = bool(host["reboot_required"])
        host["online"] = host["status"] != RETIRED and (host["last_seen_at"] or "") > limit
        result.append(host)
    return result


def list_packages(db: Connection, host_id: str, query: str = "") -> list[dict]:
    return [dict(row) for row in db.execute(
        "SELECT name, epoch, version, release, arch FROM host_packages"
        " WHERE host_id = :id AND (:q = '' OR instr(lower(name), lower(:q))) ORDER BY name, version",
        {"id": host_id, "q": query},
    )]


def list_audit(db: Connection, limit: int, query: str = "", before: int | None = None) -> list[dict]:
    """최근 것부터 돌려준다. before를 주면 그 번호보다 오래된 것만 찾는다."""
    rows = db.execute(
        "SELECT * FROM audit_logs WHERE (:before IS NULL OR id < :before)"
        " AND instr(lower(actor || ' ' || action || ' ' || target || ' ' || detail || ' ' ||"
        " coalesce(source_ip, '')), lower(:query)) ORDER BY id DESC LIMIT :limit",
        {"before": before, "query": query, "limit": limit})
    return [{**dict(row), "detail": json.loads(row["detail"])} for row in rows]


def host_action(db: Connection, host_id: str, action: str, actor: str, ip: str | None) -> None:
    host = db.execute("SELECT * FROM hosts WHERE id = ?", (host_id,)).fetchone()
    if host is None:
        raise ServiceError(404, "서버를 찾을 수 없습니다")
    status = host["status"]
    if action == "approve":
        if status != PENDING:
            raise ServiceError(409, "승인 대기 상태의 서버만 승인할 수 있습니다")
        status = APPROVED
    elif action == "inventory":
        if status != APPROVED:
            raise ServiceError(409, "승인된 서버만 인벤토리를 수집할 수 있습니다")
        db.execute("UPDATE hosts SET inventory_requested_at = ? WHERE id = ?", (timestamp(), host_id))
    elif action in ("retire", "reset-token"):
        if status == RETIRED:
            raise ServiceError(409, "이미 폐기된 서버입니다")
        status = RETIRED if action == "retire" else PENDING
        db.execute(
            "UPDATE host_tokens SET revoked_at = ? WHERE host_id = ? AND revoked_at IS NULL",
            (timestamp(), host_id),
        )
    else:
        raise ServiceError(404, "알 수 없는 작업입니다")
    db.execute("UPDATE hosts SET status = ? WHERE id = ?", (status, host_id))
    audit(db, actor, f"host.{action}", host_id, ip, host["hostname"], status)
