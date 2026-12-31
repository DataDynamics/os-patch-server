import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Text = Annotated[str, StringConstraints(min_length=1, max_length=255, pattern=r"^[^\x00-\x1f\x7f]+$")]
MachineId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]


class EnrollRequest(BaseModel):
    machine_id: MachineId
    hostname: Text
    os_id: Text
    os_version: Text
    arch: Text
    agent_version: Text


class EnrollResponse(BaseModel):
    host_id: uuid.UUID
    token: str
    status: str


class PollRequest(BaseModel):
    machine_id: MachineId
    agent_version: Text


class PollResponse(BaseModel):
    status: str
    collect_inventory: bool
    inventory_interval_seconds: int
    poll_timeout_seconds: int


class PackageIn(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: Text
    epoch: int = Field(ge=0, le=2**31 - 1)
    version: Text
    release: Text
    arch: Text


class RepoIn(BaseModel):
    id: Text
    name: str = Field("", max_length=500)
    enabled: bool
    url: str = Field("", max_length=4000)


class InventoryRequest(BaseModel):
    hostname: Text
    os_id: Text
    os_version: Text
    arch: Text
    kernel: Text
    boot_id: Text
    agent_version: Text
    reboot_required: bool | None
    reboot_reason: str = Field("", max_length=500)
    repos: list[RepoIn] = Field(max_length=1000)
    packages: list[PackageIn] = Field(min_length=1, max_length=50000)


class HostOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    machine_id: str
    hostname: str
    status: str
    ip_address: str | None
    os_id: str
    os_version: str
    arch: str
    kernel: str | None
    agent_version: str
    reboot_required: bool | None
    reboot_reason: str | None
    repos: list[RepoIn]
    enrolled_at: datetime
    last_seen_at: datetime | None
    inventory_at: datetime | None
    online: bool = False
    package_count: int = 0


class PackageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    epoch: int
    version: str
    release: str
    arch: str


class AuditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime
    actor: str
    action: str
    target: str
    detail: dict
    source_ip: str | None
