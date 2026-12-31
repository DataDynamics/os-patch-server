import asyncio
import secrets
import uuid
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from . import __version__, schemas, service
from .config import Config
from .notifier import Notifier

bearer = HTTPBearer()
Credentials = Annotated[HTTPAuthorizationCredentials, Depends(bearer)]


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


ClientIp = Annotated[str | None, Depends(client_ip)]


def create_app(config: Config, sessions: sessionmaker, admin_token: str) -> FastAPI:
    notifier = Notifier()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        notifier.bind(asyncio.get_running_loop())
        yield
        sessions.kw["bind"].dispose()

    # 폐쇄망에서는 CDN을 쓰는 기본 문서 화면이 동작하지 않으므로 끈다.
    app = FastAPI(
        title="OS Patch Server", version=__version__, lifespan=lifespan,
        docs_url=None, redoc_url=None, openapi_url=None,
    )

    @app.exception_handler(service.ServiceError)
    async def handle_service_error(request: Request, exc: service.ServiceError):
        return JSONResponse({"detail": exc.message}, status_code=exc.status)

    def require_admin(cred: Credentials) -> None:
        if not secrets.compare_digest(cred.credentials.encode(), admin_token.encode()):
            raise HTTPException(401, "관리자 토큰이 올바르지 않습니다")

    @app.get("/healthz")
    def healthz():
        with sessions() as db:
            db.execute(text("SELECT 1"))
        return {"status": "ok", "version": __version__}

    # Agent API

    @app.post("/agent/v1/enroll", status_code=201)
    def enroll(req: schemas.EnrollRequest, ip: ClientIp) -> schemas.EnrollResponse:
        with sessions.begin() as db:
            host, token = service.enroll(db, config, req, ip)
        return schemas.EnrollResponse(host_id=host.id, token=token, status=host.status)

    @app.post("/agent/v1/poll")
    async def poll(req: schemas.PollRequest, cred: Credentials, ip: ClientIp) -> schemas.PollResponse:
        def touch():
            with sessions.begin() as db:
                return service.poll(db, cred.credentials, req, ip)

        host = await run_in_threadpool(touch)
        event = notifier.subscribe(host.id)
        try:
            # 구독 전에 들어온 변경을 놓치지 않도록 구독 후 다시 읽는다.
            current = await run_in_threadpool(touch)
            if current.status == host.status and not service.needs_inventory(current):
                try:
                    await asyncio.wait_for(event.wait(), config.agent.poll_timeout_seconds)
                    current = await run_in_threadpool(touch)
                except TimeoutError:
                    pass
        finally:
            notifier.unsubscribe(host.id, event)
        return schemas.PollResponse(
            status=current.status,
            collect_inventory=service.needs_inventory(current),
            inventory_interval_seconds=config.agent.inventory_interval_seconds,
            poll_timeout_seconds=config.agent.poll_timeout_seconds,
        )

    @app.put("/agent/v1/inventory", status_code=204)
    def put_inventory(req: schemas.InventoryRequest, cred: Credentials) -> None:
        with sessions.begin() as db:
            service.save_inventory(db, cred.credentials, req)

    # 관리자 API

    admin = [Depends(require_admin)]

    @app.get("/admin/v1/hosts", dependencies=admin)
    def hosts(q: str = "") -> list[schemas.HostOut]:
        with sessions() as db:
            return service.list_hosts(db, config, q)

    @app.get("/admin/v1/hosts/{host_id}", dependencies=admin)
    def host_detail(host_id: uuid.UUID) -> schemas.HostOut:
        with sessions() as db:
            found = service.list_hosts(db, config, host_id=host_id)
        if not found:
            raise HTTPException(404, "서버를 찾을 수 없습니다")
        return found[0]

    @app.get("/admin/v1/hosts/{host_id}/packages", dependencies=admin)
    def packages(host_id: uuid.UUID, q: str = "") -> list[schemas.PackageOut]:
        with sessions() as db:
            return service.list_packages(db, host_id, q)

    @app.post("/admin/v1/hosts/{host_id}/{action}", dependencies=admin, status_code=204)
    def host_action(
        host_id: uuid.UUID,
        action: Literal["approve", "inventory", "retire", "reset-token"],
        ip: ClientIp,
        x_ospatch_actor: Annotated[str, Header(max_length=100)] = "admin",
    ) -> None:
        with sessions.begin() as db:
            service.host_action(db, host_id, action, x_ospatch_actor, ip)
        notifier.notify(host_id)

    @app.get("/admin/v1/audit", dependencies=admin)
    def audit(limit: Annotated[int, Query(ge=1, le=1000)] = 200) -> list[schemas.AuditOut]:
        with sessions() as db:
            return service.list_audit(db, limit)

    return app
