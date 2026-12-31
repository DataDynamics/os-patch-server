import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, model_validator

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
    # Agent가 갖고 있는 끝나지 않은 작업. 작업 기능이 없는 Agent는 보내지 않는다.
    active_jobs: list[uuid.UUID] | None = Field(None, max_length=100)


class JobSpec(BaseModel):
    id: uuid.UUID
    type: str
    params: dict


class PollResponse(BaseModel):
    status: str
    collect_inventory: bool
    inventory_interval_seconds: int
    poll_timeout_seconds: int
    job: JobSpec | None = None


class PackageIn(BaseModel):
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
    name: str
    epoch: int
    version: str
    release: str
    arch: str


class LoginRequest(BaseModel):
    username: str = Field(max_length=100)
    password: str = Field(max_length=200)


class LoginResponse(BaseModel):
    token: str


class PasswordRequest(BaseModel):
    current: str = Field(max_length=200)
    new: str = Field(max_length=200)


class SessionOut(BaseModel):
    username: str
    roles: list[str]
    login: bool


class AuditOut(BaseModel):
    id: int
    created_at: datetime
    actor: str
    action: str
    target: str
    detail: dict
    source_ip: str | None


PackageName = Annotated[str, StringConstraints(max_length=255, pattern=r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")]
PackageGlob = Annotated[str, StringConstraints(max_length=255, pattern=r"^[A-Za-z0-9*?][A-Za-z0-9._+*?-]*$")]
RepoId = Annotated[str, StringConstraints(max_length=255, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:+-]*$")]


class PlanRequest(BaseModel):
    # packages는 설치된 패키지만 올리고, install은 없으면 새로 설치한다.
    mode: Literal["all", "security", "packages", "install"] = "all"
    packages: list[PackageName] = Field([], max_length=1000)
    exclude: list[PackageGlob] = Field([], max_length=1000)
    # 스냅샷을 지정하면 서버의 repo는 repos에 적은 것만 함께 사용한다.
    # 둘 다 비어 있으면 서버에서 활성화된 repo를 모두 사용한다.
    repos: list[RepoId] = Field([], max_length=100)
    snapshots: list[RepoId] = Field([], max_length=20)

    @model_validator(mode="after")
    def check_packages(self):
        if (self.mode in ("packages", "install")) != bool(self.packages):
            raise ValueError("패키지 목록은 패키지 지정 방식에서만, 하나 이상 지정해야 합니다")
        return self


class JobCreated(BaseModel):
    id: uuid.UUID


class CampaignRequest(BaseModel):
    name: Annotated[Text, StringConstraints(max_length=100)]
    host_ids: list[uuid.UUID] = Field(min_length=1, max_length=5000)
    # 가장 먼저 설치해 확인할 서버. 비어 있으면 카나리 단계가 없다.
    canary_host_ids: list[uuid.UUID] = Field([], max_length=100)
    parallel: int = Field(5, ge=1, le=100)
    # 이 수를 넘으면 자동으로 중단한다. 카나리 단계에서는 하나만 실패해도 중단한다.
    max_failures: int = Field(0, ge=0, le=5000)
    pause_after_canary: bool = True
    # 설치에 성공한 서버를 이어서 재부팅할지 정한다. if_required는 필요하다고 확인된 서버만이다.
    reboot: Literal["never", "if_required", "always"] = "never"
    plan: PlanRequest


class CampaignOut(BaseModel):
    id: uuid.UUID
    name: str
    state: str
    message: str
    params: dict
    parallel: int
    max_failures: int
    pause_after_canary: bool
    reboot: str
    canary_done: bool
    requested_by: str
    approved_by: str | None
    created_at: datetime
    finished_at: datetime | None
    host_count: int
    counts: dict[str, int]


class CampaignHost(BaseModel):
    host_id: uuid.UUID
    hostname: str
    os_id: str
    os_version: str
    canary: bool
    state: str
    change_count: int | None
    reboot_required: bool | None
    job_id: uuid.UUID | None
    message: str | None


class CampaignDetail(CampaignOut):
    hosts: list[CampaignHost]


class CampaignPackage(BaseModel):
    action: str
    name: str
    arch: str
    new_evr: str
    host_count: int
    example_host: str


class ChangeItem(BaseModel):
    action: Literal["install", "upgrade", "downgrade", "remove"]
    name: Text
    arch: Text
    old_evr: str = Field("", max_length=300)
    new_evr: str = Field("", max_length=300)
    repo: str = Field("", max_length=255)


class EventIn(BaseModel):
    seq: int = Field(ge=1)
    state: Literal["PRECHECK", "DOWNLOADING", "INSTALLING", "REBOOTING", "VERIFYING"]
    message: str = Field(max_length=2000)
    time: str = Field(max_length=40)


class LogChunk(BaseModel):
    offset: int = Field(ge=0)
    length: int = Field(ge=0, le=1024 * 1024)
    data: str


class ResultIn(BaseModel):
    success: bool
    code: str | None = Field(None, max_length=50)
    message: str = Field(max_length=4000)
    changes: list[ChangeItem] = Field([], max_length=20000)
    plan_sha256: str | None = Field(None, max_length=64)
    download_bytes: int | None = None
    transaction_id: str | None = Field(None, max_length=50)
    reboot_required: bool | None = None
    reboot_reason: str | None = Field(None, max_length=500)
    warnings: list[str] = Field([], max_length=200)


class ReportRequest(BaseModel):
    events: list[EventIn] = Field([], max_length=1000)
    log: LogChunk | None = None
    result: ResultIn | None = None


class ReportResponse(BaseModel):
    log_offset: int


class JobOut(BaseModel):
    id: uuid.UUID
    host_id: uuid.UUID
    type: str
    state: str
    params: dict
    plan_job_id: uuid.UUID | None
    campaign_id: uuid.UUID | None
    hostname: str
    os_id: str
    os_version: str
    requested_by: str
    created_at: datetime
    expires_at: datetime
    finished_at: datetime | None
    failure_code: str | None
    message: str | None
    result: dict | None


class EventOut(BaseModel):
    state: str
    message: str
    agent_time: str | None
    received_at: datetime


class JobDetail(JobOut):
    events: list[EventOut]
    changes: list[ChangeItem]


class SnapshotOut(BaseModel):
    id: str
    kind: str
    os_id: str
    os_major: str
    arch: str
    repos: list[str]
    package_count: int
    size_bytes: int
    has_advisories: bool
    created_by: str
    created_at: datetime


class JobLog(BaseModel):
    log: str
