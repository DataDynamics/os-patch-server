import getpass
import os
from urllib.parse import quote

import httpx


class ApiError(Exception):
    pass


class AdminClient:
    def __init__(self, base_url: str):
        actor = os.environ.get("SUDO_USER") or getpass.getuser()
        self._http = httpx.AsyncClient(
            base_url=base_url, timeout=15, trust_env=False,
            headers={"X-Ospatch-Actor": quote(actor)[:100]},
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
            if isinstance(detail, list):
                detail = ", ".join(str(item.get("msg", item)) for item in detail)
            raise ApiError(f"{response.status_code}: {detail}")
        return response.json() if response.content else None

    async def settings(self) -> dict:
        return await self._call("GET", "/admin/v1/settings")

    async def hosts(self, query: str = "") -> list[dict]:
        return await self._call("GET", "/admin/v1/hosts", params={"q": query})

    async def host(self, host_id: str) -> dict:
        return await self._call("GET", f"/admin/v1/hosts/{host_id}")

    async def packages(self, host_id: str, query: str = "") -> list[dict]:
        return await self._call("GET", f"/admin/v1/hosts/{host_id}/packages", params={"q": query})

    async def action(self, host_id: str, action: str) -> None:
        await self._call("POST", f"/admin/v1/hosts/{host_id}/{action}")

    async def snapshots(self, host_id: str | None = None) -> list[dict]:
        return await self._call(
            "GET", "/admin/v1/snapshots", params={"host_id": host_id} if host_id else {})

    async def create_plan(self, host_id: str, request: dict) -> str:
        return (await self._call("POST", f"/admin/v1/hosts/{host_id}/plans", json=request))["id"]

    async def reboot(self, host_id: str) -> str:
        return (await self._call("POST", f"/admin/v1/hosts/{host_id}/reboot"))["id"]

    async def apply(self, plan_id: str) -> str:
        return (await self._call("POST", f"/admin/v1/jobs/{plan_id}/apply"))["id"]

    async def cancel(self, job_id: str) -> None:
        await self._call("POST", f"/admin/v1/jobs/{job_id}/cancel")

    async def jobs(self, host_id: str | None = None) -> list[dict]:
        return await self._call("GET", "/admin/v1/jobs", params={"host_id": host_id} if host_id else {})

    async def job(self, job_id: str) -> dict:
        return await self._call("GET", f"/admin/v1/jobs/{job_id}")

    async def job_log(self, job_id: str) -> str:
        return (await self._call("GET", f"/admin/v1/jobs/{job_id}/log"))["log"]

    async def create_campaign(self, request: dict) -> str:
        return (await self._call("POST", "/admin/v1/campaigns", json=request))["id"]

    async def campaigns(self) -> list[dict]:
        return await self._call("GET", "/admin/v1/campaigns")

    async def campaign(self, campaign_id: str) -> dict:
        return await self._call("GET", f"/admin/v1/campaigns/{campaign_id}")

    async def campaign_packages(self, campaign_id: str) -> list[dict]:
        return await self._call("GET", f"/admin/v1/campaigns/{campaign_id}/packages")

    async def campaign_action(self, campaign_id: str, action: str) -> None:
        await self._call("POST", f"/admin/v1/campaigns/{campaign_id}/{action}")

    async def exclude_host(self, campaign_id: str, host_id: str) -> None:
        await self._call("POST", f"/admin/v1/campaigns/{campaign_id}/hosts/{host_id}/exclude")

    async def audit(self, query: str = "", before: int | None = None) -> list[dict]:
        params = {"q": query, **({"before": before} if before else {})}
        return await self._call("GET", "/admin/v1/audit", params=params)

    async def close(self) -> None:
        await self._http.aclose()
