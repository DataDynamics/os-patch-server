"""가짜 API로 TUI 화면 동작을 확인한다. textual이 없으면 건너뛴다."""
import asyncio

import pytest

pytest.importorskip("textual")
pytest.importorskip("httpx")
from textual.widgets import DataTable, Input, Static  # noqa: E402

from ospatch_tui.app import AuditScreen, HostScreen, PatchApp  # noqa: E402
from ospatch_tui.client import ApiError  # noqa: E402


def host(number, **extra):
    return {"id": str(number), "hostname": f"web-{number}", "status": "pending", "online": True,
            "ip_address": "10.0.0.1", "os_id": "centos", "os_version": "7.9.2009", "arch": "x86_64",
            "kernel": "3.10", "agent_version": "0.1.0", "reboot_required": None,
            "reboot_reason": None, "repos": [], "package_count": 1, "inventory_at": None,
            "last_seen_at": "2026-12-31T00:00:00Z", **extra}


class FakeClient:
    def __init__(self):
        self.data = [host(1), host(2, reboot_required=True)]
        self.actions, self.fail = [], False

    async def hosts(self, query=""):
        if self.fail:
            raise ApiError("연결 실패")
        return [h for h in self.data if query in h["hostname"]]

    async def host(self, host_id):
        return next(h for h in self.data if h["id"] == host_id)

    async def packages(self, host_id, query=""):
        return [{"name": "bash[x]", "epoch": 1, "version": "5", "release": "2", "arch": "x86_64"}]

    async def action(self, host_id, action):
        self.actions.append((host_id, action))

    async def audit(self):
        return [{"id": 1, "created_at": "2026-12-31T00:00:00Z", "actor": "kim", "source_ip": None,
                 "action": "host.approve", "detail": {"hostname": "web-1", "status": "approved"}}]

    async def close(self):
        pass


def run(scenario):
    async def main():
        client = FakeClient()
        app = PatchApp(client, 3600)
        async with app.run_test(size=(120, 30)) as pilot:
            await settle(pilot)
            await scenario(app, client, pilot)
    asyncio.run(main())


async def settle(pilot):
    await pilot.pause()
    await pilot.app.workers.wait_for_complete(
        [w for w in pilot.app.workers if w.name != "action_host"])
    await pilot.pause()


def test_approve_requires_confirmation():
    async def scenario(app, client, pilot):
        await pilot.press("down", "a")
        await pilot.pause()
        await pilot.press("escape")
        await settle(pilot)
        assert client.actions == []
        await pilot.press("a")
        await pilot.pause()
        await pilot.click("#yes")
        await settle(pilot)
        assert client.actions == [("2", "approve")]
    run(scenario)


def test_search_detail_and_audit():
    async def scenario(app, client, pilot):
        table = app.screen.query_one(DataTable)
        assert table.row_count == 2
        await pilot.press("slash", *"web-2", "enter")
        await settle(pilot)
        assert table.row_count == 1 and app.screen.query_one(Input).value == "web-2"
        await pilot.press("enter")
        await settle(pilot)
        assert isinstance(app.screen, HostScreen)
        assert app.screen.query_one(DataTable).row_count == 1
        await pilot.press("escape", "l")
        await settle(pilot)
        assert isinstance(app.screen, AuditScreen)
        assert app.screen.query_one(DataTable).row_count == 1
    run(scenario)


def test_refresh_failure_is_visible():
    async def scenario(app, client, pilot):
        client.fail = True
        await pilot.press("r")
        await settle(pilot)
        assert "갱신 실패" in str(app.screen.query_one("#summary", Static).render())
        assert app.screen.query_one(DataTable).row_count == 2
    run(scenario)
