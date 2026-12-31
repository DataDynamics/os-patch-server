import asyncio
import logging
import secrets
import sqlite3
import uuid
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from . import __version__, schemas, service
from .config import Config
from .db import Database
from .notifier import Notifier
from .presence import Presence

PRESENCE_FLUSH_SECONDS = 30
log = logging.getLogger("ospatch")

bearer = HTTPBearer()
Credentials = Annotated[HTTPAuthorizationCredentials, Depends(bearer)]


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


ClientIp = Annotated[str | None, Depends(client_ip)]


def create_app(config: Config, database: Database, admin_token: str) -> FastAPI:
    notifier = Notifier()
    presence = Presence()

    def flush_presence() -> None:
        items = presence.take_dirty()
        if not items:
            return
        try:
            with database.write() as db:
                service.save_presence(db, items)
        except sqlite3.Error:
            presence.restore(items)
            log.exception("마지막 연락 시각 저장 실패, 다음 주기에 다시 시도합니다")

    async def flush_loop() -> None:
        while True:
            await asyncio.sleep(PRESENCE_FLUSH_SECONDS)
            await run_in_threadpool(flush_presence)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        notifier.bind(asyncio.get_running_loop())
        task = asyncio.create_task(flush_loop())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            flush_presence()
            database.close()

    # 폐쇄망에서는 CDN을 쓰는 기본 문서 화면이 동작하지 않으므로 끈다.
    app = FastAPI(
        title="OS Patch Server", version=__version__, lifespan=lifespan,
        docs_url=None, redoc_url=None, openapi_url=None,
    )

    @app.exception_handler(service.ServiceError)
    async def handle_service_error(request: Request, exc: service.ServiceError):
        log.warning(
            "요청 거부: %s %s, %s, 접속 IP %s", request.method, request.url.path, exc, client_ip(request))
        return JSONResponse({"detail": exc.message}, status_code=exc.status)

    def require_admin(cred: Credentials) -> None:
        if not secrets.compare_digest(cred.credentials.encode(), admin_token.encode()):
            raise HTTPException(401, "관리자 토큰이 올바르지 않습니다")

    @app.get("/healthz")
    def healthz():
        with database.read() as db:
            db.execute("SELECT 1 FROM hosts LIMIT 1")
        return {"status": "ok", "version": __version__}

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
        def touch():
            with database.read() as db:
                host = service.poll(db, cred.credentials, req.machine_id)
            presence.touch(
                host["id"], last_seen_at=service.timestamp(), ip_address=ip,
                agent_version=req.agent_version)
            return host

        host = await run_in_threadpool(touch)
        event = notifier.subscribe(host["id"])
        try:
            # 구독 전에 들어온 변경을 놓치지 않도록 구독 후 다시 읽는다.
            current = await run_in_threadpool(touch)
            if current["status"] == host["status"] and not service.needs_inventory(current):
                try:
                    await asyncio.wait_for(event.wait(), config.agent.poll_timeout_seconds)
                    current = await run_in_threadpool(touch)
                except TimeoutError:
                    pass
        finally:
            notifier.unsubscribe(host["id"], event)
        return schemas.PollResponse(
            status=current["status"],
            collect_inventory=service.needs_inventory(current),
            inventory_interval_seconds=config.agent.inventory_interval_seconds,
            poll_timeout_seconds=config.agent.poll_timeout_seconds,
        )

    @app.put("/agent/v1/inventory", status_code=204)
    def put_inventory(req: schemas.InventoryRequest, cred: Credentials) -> None:
        with database.write() as db:
            service.save_inventory(db, cred.credentials, req.model_dump())
        log.info("인벤토리 저장: %s, 패키지 %d개", req.hostname, len(req.packages))

    # 관리자 API

    admin = [Depends(require_admin)]
    offline_after = config.agent.offline_after_seconds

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

    @app.post("/admin/v1/hosts/{host_id}/{action}", dependencies=admin, status_code=204)
    def host_action(
        host_id: uuid.UUID,
        action: Literal["approve", "inventory", "retire", "reset-token"],
        ip: ClientIp,
        x_ospatch_actor: Annotated[str, Header(max_length=100)] = "admin",
    ) -> None:
        with database.write() as db:
            service.host_action(db, str(host_id), action, x_ospatch_actor, ip)
        log.info("관리자 작업: %s, 서버 %s, 작업자 %r", action, host_id, x_ospatch_actor)
        notifier.notify(str(host_id))

    @app.get("/admin/v1/audit", dependencies=admin)
    def audit(limit: Annotated[int, Query(ge=1, le=1000)] = 200) -> list[schemas.AuditOut]:
        with database.read() as db:
            return service.list_audit(db, limit)

    return app
