import asyncio
import logging
import sqlite3
import uuid
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from . import __version__, campaigns, jobs, schemas, service, snapshots, users
from .config import Config
from .db import Database
from .notifier import Notifier
from .presence import Presence

HOUSEKEEPING_SECONDS = 30
log = logging.getLogger("ospatch")

bearer = HTTPBearer()
Credentials = Annotated[HTTPAuthorizationCredentials, Depends(bearer)]
OptionalCredentials = Annotated[
    HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))]


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


ClientIp = Annotated[str | None, Depends(client_ip)]


def create_app(config: Config, database: Database) -> FastAPI:
    notifier = Notifier()
    presence = Presence()
    sessions = users.Sessions(database, config.admin.session_hours)

    def advance_campaigns() -> None:
        """일괄 배포를 진행시킨다. 실패해도 다음 주기에 다시 하므로 호출한 요청은 성공으로 둔다."""
        try:
            with database.write() as db:
                issued = campaigns.advance(db, config.jobs.expire_minutes)
        except Exception:
            log.exception("일괄 배포를 진행하지 못했습니다. 다음 주기에 다시 시도합니다")
            return
        for host_id in issued:
            notifier.notify(host_id)

    def housekeeping() -> None:
        items = presence.take_dirty()
        try:
            with database.write() as db:
                service.save_presence(db, items)
                jobs.sweep(db, presence.last_seen(), config.jobs.unknown_after_seconds)
        except sqlite3.Error:
            presence.restore(items)
            log.exception("주기 작업 실패, 다음 주기에 다시 시도합니다")
            return
        advance_campaigns()

    async def housekeeping_loop() -> None:
        while True:
            await asyncio.sleep(HOUSEKEEPING_SECONDS)
            await run_in_threadpool(housekeeping)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        notifier.bind(asyncio.get_running_loop())
        task = asyncio.create_task(housekeeping_loop())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            housekeeping()
            database.close()

    # 폐쇄망에서는 CDN을 쓰는 기본 문서 화면이 동작하지 않으므로 끈다.
    app = FastAPI(
        title="OS Patch Server", version=__version__, lifespan=lifespan,
        docs_url=None, redoc_url=None, openapi_url=None,
    )

    app.state.notifier = notifier

    @app.exception_handler(service.ServiceError)
    async def handle_service_error(request: Request, exc: service.ServiceError):
        log.warning(
            "요청 거부: %s %s, %s, 접속 IP %s", request.method, request.url.path, exc, client_ip(request))
        return JSONResponse({"detail": exc.message}, status_code=exc.status)

    def require_admin(ip: ClientIp) -> None:
        if not service.in_networks(config.admin.allowed_cidrs, ip):
            raise service.ServiceError(403, "관리자 기능이 허용되지 않은 주소입니다")

    def current_user(
        cred: OptionalCredentials, _: Annotated[None, Depends(require_admin)],
        actor: Annotated[str, Header(alias="X-Ospatch-Actor", max_length=100)] = "admin",
    ) -> users.User:
        """모든 관리자 API가 거친다. 계정이 없으면 TUI가 알려 준 OS 계정명을 그대로 쓴다."""
        with database.read() as db:
            if not users.enabled(db):
                return users.User(actor, tuple(users.ROLES), False)
            return sessions.user(db, cred.credentials if cred else "")

    CurrentUser = Annotated[users.User, Depends(current_user)]

    def allow(*roles: str):
        def check(user: CurrentUser) -> users.User:
            user.require(*roles)
            return user
        return Annotated[users.User, Depends(check)]

    Operator = allow(users.OPERATOR)
    Approver = allow(users.APPROVER)
    OperatorOrApprover = allow(users.OPERATOR, users.APPROVER)
    Admin = allow(users.ADMIN)

    def check_approval(user: users.User, requester: str) -> None:
        if not config.admin.allow_self_approval:
            users.forbid_self_approval(user, requester)

    @app.get("/healthz")
    def healthz():
        with database.read() as db:
            db.execute("SELECT 1 FROM hosts LIMIT 1")
        return {"status": "ok", "version": __version__}

    # 반입이 끝난 스냅샷만 있는 디렉터리다. yum/dnf가 직접 내려받으므로 토큰을 요구하지 않는다.
    published = config.resolve(config.repo.path) / "snapshots"
    published.mkdir(parents=True, exist_ok=True, mode=0o700)
    app.mount("/repos", StaticFiles(directory=published))

    # Agent API

    @app.post("/agent/v1/enroll", status_code=201)
    def enroll(req: schemas.EnrollRequest, ip: ClientIp) -> schemas.EnrollResponse:
        with database.write() as db:
            result = service.enroll(
                db, req.model_dump(), ip, config.enrollment.auto_approve_cidrs)
        log.info("서버 등록: %s (%s), 상태 %s", req.hostname, ip, result["status"])
        return result

    @app.post("/agent/v1/poll")
    async def poll(req: schemas.PollRequest, cred: Credentials, ip: ClientIp) -> schemas.PollResponse:
        active_jobs = None if req.active_jobs is None else [str(job) for job in req.active_jobs]

        def check(first: bool):
            with database.read() as db:
                host = service.poll(db, cred.credentials, req.machine_id)
                job = jobs.active_job(db, host["id"])
            presence.touch(
                host["id"], last_seen_at=service.timestamp(), ip_address=ip,
                agent_version=req.agent_version)
            spec = None
            if host["status"] == service.APPROVED and jobs.needs_dispatch(job, active_jobs, first):
                with database.write() as db:
                    spec = jobs.dispatch(db, host["id"], active_jobs, first)
            return host, spec

        host, job = await run_in_threadpool(check, True)
        event = notifier.subscribe(host["id"])
        try:
            current = host
            if job is None:
                # 구독 전에 들어온 변경을 놓치지 않도록 구독 후 다시 읽는다.
                current, job = await run_in_threadpool(check, False)
            if (job is None and current["status"] == host["status"]
                    and not service.needs_inventory(current)):
                try:
                    await asyncio.wait_for(event.wait(), config.agent.poll_timeout_seconds)
                    current, job = await run_in_threadpool(check, False)
                except TimeoutError:
                    pass
        finally:
            notifier.unsubscribe(host["id"], event)
        return schemas.PollResponse(
            status=current["status"],
            collect_inventory=service.needs_inventory(current),
            inventory_interval_seconds=config.agent.inventory_interval_seconds,
            poll_timeout_seconds=config.agent.poll_timeout_seconds,
            job=job,
        )

    @app.put("/agent/v1/jobs/{job_id}/report")
    def put_report(
        job_id: uuid.UUID, req: schemas.ReportRequest, cred: Credentials
    ) -> schemas.ReportResponse:
        with database.write() as db:
            response = jobs.report(db, cred.credentials, str(job_id), req.model_dump())
            host_id = service.authenticate(db, cred.credentials)["id"]
        if req.result:
            log.info("작업 결과: %s, 성공 %s, %s", job_id, req.result.success, req.result.code or "-")
            notifier.notify(host_id)
            advance_campaigns()
        return response

    @app.put("/agent/v1/inventory", status_code=204)
    def put_inventory(req: schemas.InventoryRequest, cred: Credentials) -> None:
        with database.write() as db:
            service.save_inventory(db, cred.credentials, req.model_dump())
        log.info("인벤토리 저장: %s, 패키지 %d개", req.hostname, len(req.packages))

    # 관리자 API

    admin = [Depends(current_user)]
    offline_after = config.agent.offline_after_seconds

    @app.post("/admin/v1/login", dependencies=[Depends(require_admin)])
    def login(req: schemas.LoginRequest, ip: ClientIp) -> schemas.LoginResponse:
        token = sessions.login(req.username, req.password, ip)
        log.info("로그인: %s, 접속 IP %s", req.username, ip)
        return {"token": token}

    @app.post("/admin/v1/logout", status_code=204)
    def logout(user: CurrentUser, cred: OptionalCredentials) -> None:
        if cred:
            sessions.logout(cred.credentials)

    @app.get("/admin/v1/session")
    def session(user: CurrentUser) -> schemas.SessionOut:
        return {"username": user.name, "roles": user.roles, "login": user.login}

    @app.post("/admin/v1/password", status_code=204)
    def change_password(
        req: schemas.PasswordRequest, user: CurrentUser, cred: OptionalCredentials, ip: ClientIp
    ) -> None:
        if not user.login:
            raise service.ServiceError(409, "로그인하지 않은 상태입니다")
        sessions.change_password(user, cred.credentials, req.current, req.new, ip)

    @app.get("/admin/v1/hosts", dependencies=admin)
    def hosts(q: str = "") -> list[schemas.HostOut]:
        with database.read() as db:
            return service.list_hosts(db, presence, offline_after, q)

    @app.get("/admin/v1/hosts/{host_id}", dependencies=admin)
    def host_detail(host_id: uuid.UUID) -> schemas.HostOut:
        with database.read() as db:
            found = service.list_hosts(db, presence, offline_after, host_id=str(host_id))
        if not found:
            raise HTTPException(404, "서버를 찾을 수 없습니다")
        return found[0]

    @app.get("/admin/v1/hosts/{host_id}/packages", dependencies=admin)
    def packages(host_id: uuid.UUID, q: str = "") -> list[schemas.PackageOut]:
        with database.read() as db:
            return service.list_packages(db, str(host_id), q)

    expire = config.jobs.expire_minutes

    @app.get("/admin/v1/snapshots", dependencies=admin)
    def snapshot_list(host_id: uuid.UUID | None = None) -> list[schemas.SnapshotOut]:
        """host_id를 주면 그 서버에서 쓸 수 있는 스냅샷만 돌려준다."""
        with database.read() as db:
            ready = snapshots.list_ready(db)
            if host_id is None:
                return ready
            host = service.get_host(db, str(host_id))
        return [snapshot for snapshot in ready if snapshots.compatible(snapshot, host)]

    @app.get("/admin/v1/jobs", dependencies=admin)
    def job_list(
        host_id: uuid.UUID | None = None, limit: Annotated[int, Query(ge=1, le=1000)] = 200
    ) -> list[schemas.JobOut]:
        with database.read() as db:
            return jobs.list_jobs(db, str(host_id) if host_id else None, limit)

    @app.get("/admin/v1/jobs/{job_id}", dependencies=admin)
    def job_detail(job_id: uuid.UUID) -> schemas.JobDetail:
        with database.read() as db:
            return jobs.job_detail(db, str(job_id))

    @app.get("/admin/v1/jobs/{job_id}/log", dependencies=admin)
    def job_log(job_id: uuid.UUID) -> schemas.JobLog:
        with database.read() as db:
            return {"log": jobs.job_log(db, str(job_id))}

    # 아래의 /{action} 경로보다 먼저 등록해야 한다.
    @app.post("/admin/v1/hosts/{host_id}/plans", status_code=201)
    def create_plan(
        host_id: uuid.UUID, req: schemas.PlanRequest, ip: ClientIp, user: Operator
    ) -> schemas.JobCreated:
        with database.write() as db:
            job_id = jobs.create_plan(db, str(host_id), req.model_dump(), user.name, ip, expire)
        log.info("미리 보기 작업 생성: %s, 서버 %s, 작업자 %r", job_id, host_id, user.name)
        notifier.notify(str(host_id))
        return {"id": job_id}

    @app.post("/admin/v1/hosts/{host_id}/reboot", status_code=201)
    def create_reboot(host_id: uuid.UUID, ip: ClientIp, user: Approver) -> schemas.JobCreated:
        # 검토할 계획이 없는 작업이라 요청과 승인 권한을 모두 가진 사람만 할 수 있다.
        user.require(users.OPERATOR)
        with database.write() as db:
            job_id = jobs.create_reboot(db, str(host_id), user.name, ip, expire)
        log.info("재부팅 작업 생성: %s, 서버 %s, 작업자 %r", job_id, host_id, user.name)
        notifier.notify(str(host_id))
        return {"id": job_id}

    @app.post("/admin/v1/jobs/{job_id}/apply", status_code=201)
    def create_apply(job_id: uuid.UUID, ip: ClientIp, user: Approver) -> schemas.JobCreated:
        with database.write() as db:
            check_approval(user, jobs.requester(db, str(job_id)))
            apply_id, host_id = jobs.create_apply(db, str(job_id), user.name, ip, expire)
        log.info("설치 작업 생성: %s, 서버 %s, 작업자 %r", apply_id, host_id, user.name)
        notifier.notify(host_id)
        return {"id": apply_id}

    @app.post("/admin/v1/jobs/{job_id}/cancel", status_code=204)
    def cancel_job(job_id: uuid.UUID, ip: ClientIp, user: OperatorOrApprover) -> None:
        with database.write() as db:
            jobs.cancel(db, str(job_id), user.name, ip)
        log.info("작업 취소: %s, 작업자 %r", job_id, user.name)
        advance_campaigns()

    @app.get("/admin/v1/campaigns", dependencies=admin)
    def campaign_list(
        limit: Annotated[int, Query(ge=1, le=200)] = 50
    ) -> list[schemas.CampaignOut]:
        with database.read() as db:
            return campaigns.list_campaigns(db, limit)

    @app.post("/admin/v1/campaigns", status_code=201)
    def create_campaign(
        req: schemas.CampaignRequest, ip: ClientIp, user: Operator
    ) -> schemas.JobCreated:
        body = req.model_dump()
        for key in ("host_ids", "canary_host_ids"):
            body[key] = [str(host_id) for host_id in body[key]]
        with database.write() as db:
            campaign_id = campaigns.create(db, body, user.name, ip)
        advance_campaigns()
        return {"id": campaign_id}

    @app.get("/admin/v1/campaigns/{campaign_id}", dependencies=admin)
    def campaign_detail(campaign_id: uuid.UUID) -> schemas.CampaignDetail:
        with database.read() as db:
            return campaigns.detail(db, str(campaign_id))

    @app.get("/admin/v1/campaigns/{campaign_id}/packages", dependencies=admin)
    def campaign_packages(campaign_id: uuid.UUID) -> list[schemas.CampaignPackage]:
        with database.read() as db:
            return campaigns.packages(db, str(campaign_id))

    @app.post("/admin/v1/campaigns/{campaign_id}/hosts/{host_id}/exclude",
              status_code=204)
    def exclude_host(
        campaign_id: uuid.UUID, host_id: uuid.UUID, ip: ClientIp, user: OperatorOrApprover
    ) -> None:
        with database.write() as db:
            campaigns.exclude(db, str(campaign_id), str(host_id), user.name, ip)
        advance_campaigns()

    @app.post("/admin/v1/campaigns/{campaign_id}/{action}", status_code=204)
    def campaign_action(
        campaign_id: uuid.UUID, action: Literal["approve", "pause", "resume", "cancel"],
        ip: ClientIp, user: OperatorOrApprover,
    ) -> None:
        if action in ("approve", "resume"):
            user.require(users.APPROVER)
        with database.write() as db:
            if action in ("approve", "resume"):
                check_approval(user, campaigns.requester(db, str(campaign_id)))
            campaigns.act(db, str(campaign_id), action, user.name, ip)
        advance_campaigns()

    @app.post("/admin/v1/hosts/{host_id}/{action}", status_code=204)
    def host_action(
        host_id: uuid.UUID,
        action: Literal["approve", "inventory", "retire", "reset-token"],
        ip: ClientIp,
        user: CurrentUser,
    ) -> None:
        user.require(users.OPERATOR if action == "inventory" else users.ADMIN)
        with database.write() as db:
            service.host_action(db, str(host_id), action, user.name, ip)
        log.info("관리자 작업: %s, 서버 %s, 작업자 %r", action, host_id, user.name)
        notifier.notify(str(host_id))

    @app.get("/admin/v1/audit", dependencies=admin)
    def audit(
        q: Annotated[str, Query(max_length=200)] = "", before: int | None = None,
        limit: Annotated[int, Query(ge=1, le=1000)] = 200,
    ) -> list[schemas.AuditOut]:
        with database.read() as db:
            return service.list_audit(db, limit, q, before)

    return app
