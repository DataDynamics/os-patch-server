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

from . import __version__, campaigns, jobs, reports, schemas, service, snapshots
from .config import Config
from .db import Database
from .notifier import Notifier
from .presence import Presence

HOUSEKEEPING_SECONDS = 30
REPORT_SECONDS = 3
REPORT_RETRY_SECONDS = 60
log = logging.getLogger("ospatch")

bearer = HTTPBearer()
Credentials = Annotated[HTTPAuthorizationCredentials, Depends(bearer)]


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


ClientIp = Annotated[str | None, Depends(client_ip)]


def create_app(config: Config, database: Database) -> FastAPI:
    notifier = Notifier()
    presence = Presence()
    reboot_enabled = config.reboot.enabled

    def advance_campaigns() -> None:
        """일괄 배포를 진행시킨다. 실패해도 다음 주기에 다시 하므로 호출한 요청은 성공으로 둔다."""
        try:
            with database.write() as db:
                issued = campaigns.advance(
                    db, config.jobs.expire_minutes, reboot_enabled=reboot_enabled)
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

    async def report_loop() -> None:
        directory = config.resolve(config.report.path)
        while True:
            await asyncio.sleep(REPORT_SECONDS)
            try:
                failed = await run_in_threadpool(reports.write_pending, database, directory)
            except sqlite3.Error:
                log.exception("리포트 대기열을 읽지 못했습니다")
                failed = True
            if failed:
                await asyncio.sleep(REPORT_RETRY_SECONDS)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if not reboot_enabled:
            # 실패하면 시작하지 않는다. 남아 있는 재부팅이 실행되는 것보다 안전하다.
            with database.write() as db:
                campaigns.disable_reboots(db)
        notifier.bind(asyncio.get_running_loop())
        tasks = [asyncio.create_task(loop()) for loop in (housekeeping_loop, report_loop)]
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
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
                    spec = jobs.dispatch(
                        db, host["id"], active_jobs, first, reboot_enabled=reboot_enabled)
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

    admin = [Depends(require_admin)]
    offline_after = config.agent.offline_after_seconds

    @app.get("/admin/v1/settings", dependencies=admin)
    def settings() -> schemas.SettingsOut:
        return {"reboot_enabled": reboot_enabled}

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

    Actor = Annotated[str, Header(alias="X-Ospatch-Actor", max_length=100)]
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
            return {**jobs.job_detail(db, str(job_id)), "reports": reports.files(db, str(job_id))}

    @app.get("/admin/v1/jobs/{job_id}/log", dependencies=admin)
    def job_log(job_id: uuid.UUID) -> schemas.JobLog:
        with database.read() as db:
            return {"log": jobs.job_log(db, str(job_id))}

    # 아래의 /{action} 경로보다 먼저 등록해야 한다.
    @app.post("/admin/v1/hosts/{host_id}/plans", dependencies=admin, status_code=201)
    def create_plan(
        host_id: uuid.UUID, req: schemas.PlanRequest, ip: ClientIp, actor: Actor = "admin"
    ) -> schemas.JobCreated:
        with database.write() as db:
            job_id = jobs.create_plan(db, str(host_id), req.model_dump(), actor, ip, expire)
        log.info("미리 보기 작업 생성: %s, 서버 %s, 작업자 %r", job_id, host_id, actor)
        notifier.notify(str(host_id))
        return {"id": job_id}

    @app.post("/admin/v1/hosts/{host_id}/reboot", dependencies=admin, status_code=201)
    def create_reboot(host_id: uuid.UUID, ip: ClientIp, actor: Actor = "admin") -> schemas.JobCreated:
        with database.write() as db:
            job_id = jobs.create_reboot(
                db, str(host_id), actor, ip, expire, reboot_enabled=reboot_enabled)
        log.info("재부팅 작업 생성: %s, 서버 %s, 작업자 %r", job_id, host_id, actor)
        notifier.notify(str(host_id))
        return {"id": job_id}

    @app.post("/admin/v1/jobs/{job_id}/apply", dependencies=admin, status_code=201)
    def create_apply(job_id: uuid.UUID, ip: ClientIp, actor: Actor = "admin") -> schemas.JobCreated:
        with database.write() as db:
            apply_id, host_id = jobs.create_apply(db, str(job_id), actor, ip, expire)
        log.info("설치 작업 생성: %s, 서버 %s, 작업자 %r", apply_id, host_id, actor)
        notifier.notify(host_id)
        return {"id": apply_id}

    @app.post("/admin/v1/jobs/{job_id}/cancel", dependencies=admin, status_code=204)
    def cancel_job(job_id: uuid.UUID, ip: ClientIp, actor: Actor = "admin") -> None:
        with database.write() as db:
            jobs.cancel(db, str(job_id), actor, ip)
        log.info("작업 취소: %s, 작업자 %r", job_id, actor)
        advance_campaigns()

    @app.get("/admin/v1/campaigns", dependencies=admin)
    def campaign_list(
        limit: Annotated[int, Query(ge=1, le=200)] = 50
    ) -> list[schemas.CampaignOut]:
        with database.read() as db:
            return campaigns.list_campaigns(db, limit)

    @app.post("/admin/v1/campaigns", dependencies=admin, status_code=201)
    def create_campaign(
        req: schemas.CampaignRequest, ip: ClientIp, actor: Actor = "admin"
    ) -> schemas.JobCreated:
        body = req.model_dump()
        for key in ("host_ids", "canary_host_ids"):
            body[key] = [str(host_id) for host_id in body[key]]
        with database.write() as db:
            campaign_id = campaigns.create(
                db, body, actor, ip, reboot_enabled=reboot_enabled)
        advance_campaigns()
        return {"id": campaign_id}

    @app.get("/admin/v1/campaigns/{campaign_id}", dependencies=admin)
    def campaign_detail(campaign_id: uuid.UUID) -> schemas.CampaignDetail:
        with database.read() as db:
            return {**campaigns.detail(db, str(campaign_id)),
                    "reports": reports.files(db, str(campaign_id))}

    @app.get("/admin/v1/campaigns/{campaign_id}/packages", dependencies=admin)
    def campaign_packages(campaign_id: uuid.UUID) -> list[schemas.CampaignPackage]:
        with database.read() as db:
            return campaigns.packages(db, str(campaign_id))

    @app.post("/admin/v1/campaigns/{campaign_id}/hosts/{host_id}/exclude",
              dependencies=admin, status_code=204)
    def exclude_host(
        campaign_id: uuid.UUID, host_id: uuid.UUID, ip: ClientIp, actor: Actor = "admin"
    ) -> None:
        with database.write() as db:
            campaigns.exclude(db, str(campaign_id), str(host_id), actor, ip)
        advance_campaigns()

    @app.post("/admin/v1/campaigns/{campaign_id}/{action}", dependencies=admin, status_code=204)
    def campaign_action(
        campaign_id: uuid.UUID, action: Literal["approve", "pause", "resume", "cancel"],
        ip: ClientIp, actor: Actor = "admin",
    ) -> None:
        with database.write() as db:
            campaigns.act(db, str(campaign_id), action, actor, ip)
        advance_campaigns()

    @app.post("/admin/v1/hosts/{host_id}/{action}", dependencies=admin, status_code=204)
    def host_action(
        host_id: uuid.UUID,
        action: Literal["approve", "inventory", "retire", "reset-token"],
        ip: ClientIp,
        actor: Actor = "admin",
    ) -> None:
        with database.write() as db:
            service.host_action(db, str(host_id), action, actor, ip)
        log.info("관리자 작업: %s, 서버 %s, 작업자 %r", action, host_id, actor)
        notifier.notify(str(host_id))

    @app.get("/admin/v1/audit", dependencies=admin)
    def audit(
        q: Annotated[str, Query(max_length=200)] = "", before: int | None = None,
        limit: Annotated[int, Query(ge=1, le=1000)] = 200,
    ) -> list[schemas.AuditOut]:
        with database.read() as db:
            return service.list_audit(db, limit, q, before)

    return app
