import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

PENDING = "pending"
APPROVED = "approved"
RETIRED = "retired"


class Base(DeclarativeBase):
    type_annotation_map = {datetime: DateTime(timezone=True), str: Text}


class Host(Base):
    __tablename__ = "hosts"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    machine_id: Mapped[str] = mapped_column(unique=True)
    hostname: Mapped[str]
    status: Mapped[str] = mapped_column(default=PENDING)
    ip_address: Mapped[str | None]
    os_id: Mapped[str]
    os_version: Mapped[str]
    arch: Mapped[str]
    kernel: Mapped[str | None]
    boot_id: Mapped[str | None]
    agent_version: Mapped[str]
    reboot_required: Mapped[bool | None]
    reboot_reason: Mapped[str | None]
    repos: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    enrolled_at: Mapped[datetime] = mapped_column(server_default=func.now())
    last_seen_at: Mapped[datetime | None]
    inventory_at: Mapped[datetime | None]
    # 요청 시각이 마지막 수집 시각보다 늦으면 다음 poll에서 수집을 지시한다.
    inventory_requested_at: Mapped[datetime | None]


class HostToken(Base):
    __tablename__ = "host_tokens"
    __table_args__ = (
        Index(
            "uq_host_tokens_active", "host_id", unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )

    token_hash: Mapped[str] = mapped_column(primary_key=True)
    host_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("hosts.id"))
    issued_at: Mapped[datetime] = mapped_column(server_default=func.now())
    revoked_at: Mapped[datetime | None]


class HostPackage(Base):
    __tablename__ = "host_packages"

    host_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("hosts.id"), primary_key=True)
    name: Mapped[str] = mapped_column(primary_key=True)
    epoch: Mapped[int] = mapped_column(Integer, primary_key=True)
    version: Mapped[str] = mapped_column(primary_key=True)
    release: Mapped[str] = mapped_column(primary_key=True)
    arch: Mapped[str] = mapped_column(primary_key=True)


class AuditLog(Base):
    """추가 전용. 수정과 삭제는 DB 트리거가 막는다."""

    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    actor: Mapped[str]
    action: Mapped[str]
    target: Mapped[str]
    detail: Mapped[dict] = mapped_column(JSONB, default=dict)
    source_ip: Mapped[str | None]
