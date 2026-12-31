"""등록, 인벤토리, 서버 상태 변경 규칙."""
import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address

from sqlalchemy import delete, func, insert, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from . import schemas
from .config import Config
from .models import APPROVED, PENDING, RETIRED, AuditLog, Host, HostPackage, HostToken


class ServiceError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def now() -> datetime:
    return datetime.now(timezone.utc)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def audit(db: Session, actor: str, action: str, host: Host, ip: str | None, **detail) -> None:
    db.add(AuditLog(
        actor=actor, action=action, target=str(host.id), source_ip=ip,
        detail={"hostname": host.hostname, **detail},
    ))


def _auto_approved(config: Config, ip: str | None) -> bool:
    try:
        address = ip_address(ip or "")
    except ValueError:
        return False
    return any(address in network for network in config.enrollment.auto_approve_cidrs)


def enroll(db: Session, config: Config, req: schemas.EnrollRequest, ip: str | None):
    # 같은 machine-id의 동시 등록도 한 행으로 모은다.
    db.execute(
        pg_insert(Host)
        .values(id=uuid.uuid4(), status=PENDING, repos=[], **req.model_dump())
        .on_conflict_do_nothing(index_elements=[Host.machine_id])
    )
    host = db.scalars(
        select(Host).where(Host.machine_id == req.machine_id).with_for_update()
    ).one()
    active = db.scalar(
        select(HostToken.token_hash)
        .where(HostToken.host_id == host.id, HostToken.revoked_at.is_(None))
    )
    if active:
        raise ServiceError(
            409,
            f"이미 등록된 machine-id입니다(호스트명: {host.hostname}). 재설치한 서버라면 "
            "TUI에서 토큰을 초기화하고, 복제한 VM이라면 machine-id를 새로 만드십시오.",
        )
    for key, value in req.model_dump().items():
        setattr(host, key, value)
    host.ip_address = ip
    host.status = APPROVED if _auto_approved(config, ip) else PENDING
    token = secrets.token_urlsafe(32)
    db.add(HostToken(token_hash=hash_token(token), host_id=host.id))
    audit(db, "agent", "host.enroll", host, ip, status=host.status)
    return host, token


def authenticate(db: Session, token: str) -> Host:
    host = db.scalar(
        select(Host).join(HostToken, HostToken.host_id == Host.id)
        .where(HostToken.token_hash == hash_token(token), HostToken.revoked_at.is_(None))
    )
    if host is None:
        raise ServiceError(401, "유효하지 않거나 폐기된 Agent 토큰입니다")
    return host


def poll(db: Session, token: str, req: schemas.PollRequest, ip: str | None) -> Host:
    host = authenticate(db, token)
    if host.machine_id != req.machine_id:
        raise ServiceError(403, "토큰과 machine-id가 일치하지 않습니다. 서버를 다시 등록하십시오")
    host.last_seen_at = now()
    host.ip_address = ip
    host.agent_version = req.agent_version
    return host


def needs_inventory(host: Host) -> bool:
    if host.status != APPROVED:
        return False
    if host.inventory_at is None:
        return True
    return bool(host.inventory_requested_at and host.inventory_requested_at > host.inventory_at)


def save_inventory(db: Session, token: str, req: schemas.InventoryRequest) -> None:
    host_id = authenticate(db, token).id
    # 같은 서버의 전송이 겹쳐도 패키지 목록이 섞이지 않게 한다.
    host = db.scalars(
        select(Host).where(Host.id == host_id)
        .with_for_update().execution_options(populate_existing=True)
    ).one()
    if host.status != APPROVED:
        raise ServiceError(403, "관리자 승인 전에는 인벤토리를 받을 수 없습니다")
    fields = req.model_dump(exclude={"packages"})
    for key, value in fields.items():
        setattr(host, key, value)
    host.inventory_at = host.last_seen_at = now()
    db.execute(delete(HostPackage).where(HostPackage.host_id == host.id))
    db.execute(
        insert(HostPackage),
        [{"host_id": host.id, **p.model_dump()} for p in dict.fromkeys(req.packages)],
    )


def list_hosts(db: Session, config: Config, query: str = "", host_id: uuid.UUID | None = None):
    counts = (
        select(HostPackage.host_id, func.count().label("n")).group_by(HostPackage.host_id).subquery()
    )
    stmt = (
        select(Host, func.coalesce(counts.c.n, 0))
        .outerjoin(counts, counts.c.host_id == Host.id).order_by(Host.hostname, Host.id)
    )
    if host_id:
        stmt = stmt.where(Host.id == host_id)
    if query:
        stmt = stmt.where(or_(
            Host.hostname.icontains(query, autoescape=True),
            Host.ip_address.icontains(query, autoescape=True),
            Host.os_id.icontains(query, autoescape=True),
        ))
    limit = now() - timedelta(seconds=config.agent.offline_after_seconds)
    result = []
    for host, count in db.execute(stmt):
        out = schemas.HostOut.model_validate(host)
        out.package_count = count
        out.online = bool(
            host.status != RETIRED and host.last_seen_at and host.last_seen_at > limit
        )
        result.append(out)
    return result


def list_packages(db: Session, host_id: uuid.UUID, query: str):
    stmt = select(HostPackage).where(HostPackage.host_id == host_id)
    if query:
        stmt = stmt.where(HostPackage.name.icontains(query, autoescape=True))
    return db.scalars(stmt.order_by(HostPackage.name, HostPackage.version)).all()


def list_audit(db: Session, limit: int):
    return db.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)).all()


def host_action(db: Session, host_id: uuid.UUID, action: str, actor: str, ip: str | None) -> None:
    host = db.scalar(select(Host).where(Host.id == host_id).with_for_update())
    if host is None:
        raise ServiceError(404, "서버를 찾을 수 없습니다")
    if action == "approve":
        if host.status != PENDING:
            raise ServiceError(409, "승인 대기 상태의 서버만 승인할 수 있습니다")
        host.status = APPROVED
    elif action == "inventory":
        if host.status != APPROVED:
            raise ServiceError(409, "승인된 서버만 인벤토리를 수집할 수 있습니다")
        host.inventory_requested_at = now()
    elif action in ("retire", "reset-token"):
        if host.status == RETIRED:
            raise ServiceError(409, "이미 폐기된 서버입니다")
        host.status = RETIRED if action == "retire" else PENDING
        db.execute(
            update(HostToken)
            .where(HostToken.host_id == host.id, HostToken.revoked_at.is_(None))
            .values(revoked_at=now())
        )
    else:
        raise ServiceError(404, "알 수 없는 작업입니다")
    audit(db, actor, f"host.{action}", host, ip, status=host.status)
