"""가짜 API로 TUI 화면 동작을 확인한다. textual이 없으면 건너뛴다."""
import asyncio

import pytest

pytest.importorskip("textual")
pytest.importorskip("httpx")
from textual.widgets import Checkbox, DataTable, Input, RadioSet, SelectionList, Static  # noqa: E402

from ospatch_tui.app import AuditScreen, HostScreen, PatchApp  # noqa: E402
from ospatch_tui.campaigns import CampaignPackagesScreen, CampaignScreen, CampaignsScreen  # noqa: E402
from ospatch_tui.jobs import JobScreen, JobsScreen, LogScreen  # noqa: E402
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
        self.campaign_state = "REVIEW"
        self.job_state = "SUCCEEDED"
        self.reboot_enabled = True

    async def settings(self):
        if self.fail:
            raise ApiError("연결 실패")
        return {"reboot_enabled": self.reboot_enabled}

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

    async def audit(self, query="", before=None):
        self.actions.append(("audit", query, before))
        return [] if before else [{"id": 1, "created_at": "2026-12-31T00:00:00Z", "actor": "kim", "source_ip": None, "target": "1",
                 "action": "host.approve", "detail": {"hostname": "web-1", "status": "approved"}}]

    async def snapshots(self, host_id=None):
        return [{"id": "rocky9-a", "kind": "mirror", "os_id": "rocky", "os_major": "9",
                 "arch": "x86_64", "package_count": 3, "size_bytes": 10, "has_advisories": True,
                 "created_at": "2026-12-31T00:00:00Z", "created_by": "kim"}]

    async def create_plan(self, host_id, request):
        self.actions.append((host_id, request))
        return "plan"

    async def reboot(self, host_id):
        self.actions.append(("reboot", host_id))
        return "apply"

    async def apply(self, plan_id):
        self.actions.append(("apply", plan_id))
        return "apply"

    async def cancel(self, job_id):
        self.actions.append(("cancel", job_id))

    async def job(self, job_id):
        return {"id": job_id, "hostname": "web-1", "os_id": "rocky", "os_version": "9",
                "type": f"patch.{job_id}", "state": self.job_state, "requested_by": "kim",
                "params": {"mode": "all", "packages": [], "exclude": ["kernel*"], "repos": []},
                "message": "완료", "failure_code": None, "reports": ["r.html"], "campaign_id": None,
                "created_at": "2026-12-31T00:00:00Z",
                "result": {"change_count": 1, "reboot_required": True, "warnings": ["[경고]"]},
                "events": [{"state": "PENDING", "message": "", "received_at": "2026-12-31T00:00:00Z"}],
                "changes": [{"action": "upgrade", "name": "bash", "arch": "x86_64",
                             "old_evr": "5-1", "new_evr": "5-2", "repo": "base"}]}

    async def jobs(self, host_id=None):
        return [await self.job("plan"), await self.job("apply")]

    async def job_log(self, job_id):
        return "[1/2] bash"

    async def create_campaign(self, request):
        self.actions.append(("campaign", request))
        return "c1"

    async def campaigns(self):
        return [await self.campaign("c1")]

    async def campaign(self, campaign_id):
        members = [("1", "READY", True), ("2", "PLAN_FAILED", False)]
        return {"id": campaign_id, "name": "정기[1]", "state": self.campaign_state, "message": "m",
                "params": {"mode": "all", "packages": [], "exclude": [], "repos": []},
                "parallel": 5, "max_failures": 0, "reboot": "never", "requested_by": "kim", "approved_by": None,
                "created_at": "2026-12-31T00:00:00Z", "host_count": 2,
                "counts": {"READY": 1, "PLAN_FAILED": 1}, "reports": ["r.html"],
                "hosts": [{"host_id": i, "hostname": f"web-{i}", "os_id": "rocky", "os_version": "9",
                           "canary": canary, "state": state, "change_count": 1,
                           "reboot_required": None, "job_id": "plan", "message": None}
                          for i, state, canary in members]}

    async def campaign_packages(self, campaign_id):
        return [{"action": "upgrade", "name": "bash", "arch": "x86_64", "new_evr": "5-2",
                 "host_count": 2, "example_host": "web-1"}]

    async def campaign_action(self, campaign_id, action):
        self.actions.append((campaign_id, action))
        self.campaign_state = "RUNNING"

    async def exclude_host(self, campaign_id, host_id):
        self.actions.append((campaign_id, "exclude", host_id))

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


# 대화상자의 응답을 기다리는 작업이라 끝나기를 기다리면 안 된다.
WAITS_FOR_USER = ("action_reboot", "action_host", "action_plan", "action_apply", "action_campaign", "action_act",
                  "action_exclude", "action_cancel")


async def settle(pilot):
    await pilot.pause()
    for _ in range(100):
        if all(w.is_finished or w.name in WAITS_FOR_USER for w in pilot.app.workers):
            break
        await asyncio.sleep(0.02)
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
        await pilot.press("n")
        await settle(pilot)
        assert client.actions[-1] == ("audit", "", 1)
        assert app.screen.query_one(DataTable).row_count == 1  # 더 없으면 보던 목록을 유지한다
        await pilot.press("slash", "x")
        await settle(pilot)
        assert client.actions[-1] == ("audit", "x", None)
    run(scenario)


def test_refresh_failure_is_visible():
    async def scenario(app, client, pilot):
        client.fail = True
        await pilot.press("r")
        await settle(pilot)
        assert "갱신 실패" in str(app.screen.query_one("#summary", Static).render())
        assert app.screen.query_one(DataTable).row_count == 2
    run(scenario)


def test_plan_then_apply():
    async def scenario(app, client, pilot):
        await pilot.press("p")
        await pilot.pause()
        app.screen.query_one("#exclude", Input).value = "kernel*, java*"
        app.screen.query_one(SelectionList).select("rocky9-a")
        app.screen.query_one("#test", Checkbox).value = True
        app.screen.query_one("#yes").press()
        await settle(pilot)
        assert client.actions == [("1", {
            "mode": "all", "packages": [], "exclude": ["kernel*", "java*"], "repos": [],
            "snapshots": ["rocky9-a"], "test": True})]
        assert isinstance(app.screen, JobScreen) and app.screen.query_one(DataTable).row_count == 1
        await pilot.press("u")
        await pilot.pause()
        await pilot.click("#yes")
        await settle(pilot)
        assert client.actions[-1] == ("apply", "plan") and app.screen.job_id == "apply"
        await pilot.press("u")
        await pilot.pause()
        assert isinstance(app.screen, JobScreen)  # 설치 작업은 다시 설치할 수 없다
        await pilot.press("o")
        await settle(pilot)
        assert isinstance(app.screen, LogScreen)
        assert "[1/2] bash" in str(app.screen.query_one("#log", Static).render())
    run(scenario)


def test_job_history():
    async def scenario(app, client, pilot):
        await pilot.press("j")
        await settle(pilot)
        assert isinstance(app.screen, JobsScreen) and app.screen.query_one(DataTable).row_count == 2
        await pilot.press("enter")
        await settle(pilot)
        assert isinstance(app.screen, JobScreen)
    run(scenario)


def test_snapshots():
    async def scenario(app, client, pilot):
        await pilot.press("s")
        await settle(pilot)
        assert app.screen.query_one(DataTable).row_count == 1
    run(scenario)


def test_campaign():
    async def scenario(app, client, pilot):
        await pilot.press("b", "space")
        await settle(pilot)
        assert app.screen.marked == {}  # 승인되지 않은 서버는 선택할 수 없다
        client.data = [host(1, status="approved"), host(2, status="approved"), host(3)]
        await pilot.press("r")
        await settle(pilot)
        await pilot.press("space", "space")
        assert set(app.screen.marked) == {"1", "2"}
        await pilot.press("m")
        assert app.screen.marked == {}
        await pilot.press("m", "b")
        await settle(pilot)
        app.screen.query_one("#yes").press()
        await settle(pilot)
        assert client.actions == []  # 이름이 없으면 진행하지 않는다
        app.screen.query_one("#name", Input).value = "정기"
        app.screen.query_one("#yes").press()
        await settle(pilot)
        assert client.actions == [("campaign", {
            "name": "정기", "host_ids": ["1", "2"], "canary_host_ids": ["1"], "parallel": 5,
            "max_failures": 0, "pause_after_canary": True, "reboot": "never",
            "plan": {"mode": "all", "packages": [], "exclude": [], "repos": [], "snapshots": [], "test": False}})]
        assert isinstance(app.screen, CampaignScreen)
        await pilot.press("v")
        await settle(pilot)
        assert isinstance(app.screen, CampaignPackagesScreen)
        await pilot.press("escape", "y")  # 승인 대기 중에는 재개할 수 없다
        await settle(pilot)
        assert isinstance(app.screen, CampaignScreen)
        await pilot.press("down", "x")
        await settle(pilot)
        await pilot.click("#yes")
        await settle(pilot)
        assert client.actions[-1] == ("c1", "exclude", "2")
        await pilot.press("u")
        await settle(pilot)
        await pilot.click("#yes")
        await settle(pilot)
        assert client.actions[-1] == ("c1", "approve")
        await pilot.press("escape", "g")
        await settle(pilot)
        assert isinstance(app.screen, CampaignsScreen) and app.screen.query_one(DataTable).row_count == 1
        await pilot.press("enter")
        await settle(pilot)
        assert isinstance(app.screen, CampaignScreen)
    run(scenario)


def test_reboot_requires_confirmation():
    async def scenario(app, client, pilot):
        await pilot.press("e")
        await pilot.pause()
        await pilot.press("escape")
        await settle(pilot)
        assert client.actions == []
        await pilot.press("e")
        await pilot.pause()
        await pilot.click("#yes")
        await settle(pilot)
        assert client.actions == [("reboot", "1")] and isinstance(app.screen, JobScreen)
    run(scenario)


@pytest.mark.parametrize("fail", [False, True])
def test_reboot_is_blocked(fail):
    """비활성화했거나 설정을 확인하지 못하면 목록과 상세 화면 모두 확인 창조차 열지 않는다."""
    async def scenario(app, client, pilot):
        client.reboot_enabled, client.fail = fail, fail
        for _ in range(2):
            screen = app.screen
            await pilot.press("e")
            await settle(pilot)
            assert app.screen is screen and client.actions == []
            assert ("연결 실패" if fail else "reboot.enabled") in list(app._notifications)[-1].message
            await pilot.press("enter")
            await settle(pilot)
        assert isinstance(app.screen, HostScreen)
    run(scenario)


@pytest.mark.parametrize("enabled, expected", [(True, "always"), (False, "never")])
def test_campaign_reboot_choice(enabled, expected):
    async def scenario(app, client, pilot):
        client.reboot_enabled = enabled
        client.data = [host(1, status="approved")]
        app.screen.load()
        await settle(pilot)
        await pilot.press("m", "b")
        await settle(pilot)
        choices = app.screen.query_one("#reboot", RadioSet)
        assert choices.disabled is not enabled
        choices.scroll_visible(animate=False)
        await pilot.pause()
        await pilot.click(list(choices.children)[2])
        await pilot.pause()
        app.screen.query_one("#name", Input).value = "정기"
        app.screen.query_one("#yes").press()
        await settle(pilot)
        assert client.actions[0][1]["reboot"] == expected
    run(scenario)


@pytest.mark.parametrize("key, expected", [
    ("a", ("1", "approve")), ("t", ("1", "reset-token")), ("x", ("1", "retire")),
    ("e", ("reboot", "1")), ("p", "1"), ("b", "campaign"),
])
def test_host_list_refresh_keeps_open_dialog(key, expected):
    """창이 열린 동안 목록이 자동 갱신되어도 실행한 작업이 사라지지 않아야 한다."""
    async def scenario(app, client, pilot):
        hosts = app.screen
        if key == "b":
            client.data = [host(1, status="approved")]
            hosts.load()
            await settle(pilot)
            await pilot.press("m")
        await pilot.press(key)
        await settle(pilot)
        assert app.screen is not hosts
        hosts.load()
        await settle(pilot)
        if key == "b":
            app.screen.query_one("#name", Input).value = "정기"
        app.screen.query_one("#yes").press()
        await settle(pilot)
        assert len(client.actions) == 1
        assert client.actions[0] == expected or client.actions[0][0] == expected
    run(scenario)


def test_job_refresh_keeps_cancel_dialog():
    async def scenario(app, client, pilot):
        client.job_state = "PENDING"
        await pilot.press("j")
        await settle(pilot)
        await pilot.press("enter")
        await settle(pilot)
        job = app.screen
        await pilot.press("c")
        await settle(pilot)
        assert app.screen is not job
        job.refresh_running()
        await settle(pilot)
        app.screen.query_one("#yes").press()
        await settle(pilot)
        assert client.actions == [("cancel", "plan")]
    run(scenario)
