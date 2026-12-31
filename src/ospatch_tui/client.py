import getpass
import os
from urllib.parse import quote

import httpx


class ApiError(Exception):
    pass


class AdminClient:
    def __init__(self, base_url: str, token: str, transport: httpx.AsyncBaseTransport | None = None):
        actor = os.environ.get("SUDO_USER") or getpass.getuser()
        self._http = httpx.AsyncClient(
            base_url=base_url, timeout=15, trust_env=False, transport=transport,
            headers={
                "Authorization": f"Bearer {token}",
                "X-Ospatch-Actor": quote(actor)[:100],
            },
        )

    async def _call(self, method: str, path: str, **kwargs):
        try:
            response = await self._http.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise ApiError(f"서버에 연결할 수 없습니다: {exc}") from exc
        if response.is_error:
            try:
                detail = response.json()["detail"]
            except (ValueError, KeyError, TypeError):
                detail = response.text[:200]
            raise ApiError(f"{response.status_code}: {detail}")
        return response.json() if response.content else None

    async def hosts(self, query: str = "") -> list[dict]:
        return await self._call("GET", "/admin/v1/hosts", params={"q": query})

    async def host(self, host_id: str) -> dict:
        return await self._call("GET", f"/admin/v1/hosts/{host_id}")

    async def packages(self, host_id: str, query: str = "") -> list[dict]:
        return await self._call("GET", f"/admin/v1/hosts/{host_id}/packages", params={"q": query})

    async def action(self, host_id: str, action: str) -> None:
        await self._call("POST", f"/admin/v1/hosts/{host_id}/{action}")

    async def audit(self) -> list[dict]:
        return await self._call("GET", "/admin/v1/audit")

    async def close(self) -> None:
        await self._http.aclose()
