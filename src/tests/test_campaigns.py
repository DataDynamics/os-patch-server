"""일괄 배포의 단계 진행과 자동 중단 규칙 테스트."""
import sqlite3

import pytest
from test_jobs import CHANGE, Env, raises, result

from ospatch_server import campaigns, jobs, service, snapshots

PLAN = {"mode": "all", "packages": [], "exclude": [], "repos": [], "snapshots": []}


class Fleet(Env):
    reboot_enabled = True

    def __init__(self, path, count=5):
        super().__init__(path)
        self.hosts = [(self.token, self.host_id)] + [self.add_host() for _ in range(count - 1)]
        self.ids = [host_id for _, host_id in self.hosts]
        self.tokens = {host_id: token for token, host_id in self.hosts}

    def start(self, canary=1, hosts=None, plan=PLAN, **options):
        ids = hosts or self.ids
        req = {"name": "정기", "host_ids": ids, "canary_host_ids": ids[:canary], "parallel": 2,
               "max_failures": 0, "pause_after_canary": True, "reboot": "never", "plan": plan, **options}
        self.campaign = self.write(campaigns.create, req, "kim", None,
                                   reboot_enabled=self.reboot_enabled)
        self.advance()
        return self.campaign

    def advance(self):
        return self.write(campaigns.advance, 60, reboot_enabled=self.reboot_enabled)

    def act(self, action):
        self.write(campaigns.act, self.campaign, action, "lee", None)
        self.advance()

    def view(self):
        with self.database.read() as db:
            return campaigns.detail(db, self.campaign)

    @property
    def state(self):
        return self.view()["state"]

    def host_state(self, host_id):
        return next(h["state"] for h in self.view()["hosts"] if h["host_id"] == host_id)

    def active(self, kind=jobs.APPLY):
        """진행 중인 작업이 있는 서버를 대상 순서대로 돌려준다."""
        with self.database.read() as db:
            return [i for i in self.ids if (j := jobs.active_job(db, i)) and j["type"] == kind]

    def finish(self, host_id, **outcome):
        spec = self.write(jobs.dispatch, host_id, [], True, reboot_enabled=self.reboot_enabled)
        self.report(spec["id"], "PRECHECK", result=result(**outcome), token=self.tokens[host_id])
        self.advance()

    def plan_all(self, changes=(CHANGE,)):
        for host_id in self.active(jobs.PLAN):
            self.finish(host_id, changes=changes, plan_sha256="abc")

    def ready(self, **options):
        self.start(**options)
        self.plan_all()
        self.act("approve")


@pytest.fixture
def fleet(tmp_path):
    fleet = Fleet(tmp_path / "t.db")
    yield fleet
    fleet.database.close()


def test_normal_flow(fleet):
    ids = fleet.ids
    fleet.start()
    assert fleet.state == "PLANNING" and fleet.active() == []
    raises(409, fleet.act, "approve")
    fleet.plan_all()
    assert fleet.state == "REVIEW" and fleet.advance() == [] and fleet.active() == []
    with fleet.database.read() as db:
        assert [(p["name"], p["host_count"]) for p in campaigns.packages(db, fleet.campaign)] == [("bash", 5)]
    fleet.act("approve")
    assert fleet.active() == ids[:1]
    fleet.finish(ids[0], changes=[CHANGE])
    assert fleet.state == "PAUSED" and "카나리 설치 완료" in fleet.view()["message"]
    assert fleet.active() == []
    fleet.act("resume")
    assert fleet.active() == ids[1:3]
    fleet.finish(ids[2])
    assert fleet.active() == [ids[1], ids[3]]
    for host_id in (ids[1], ids[3], ids[4]):
        fleet.finish(host_id)
    view = fleet.view()
    assert view["state"] == "COMPLETED" and view["counts"] == {"SUCCEEDED": 5}
    assert view["requested_by"] == "kim" and view["approved_by"] == "lee"
    for sql in ("UPDATE campaigns SET name = 'x'", "DELETE FROM campaigns",
                "UPDATE campaign_hosts SET canary = 0", "DELETE FROM campaign_hosts"):
        with pytest.raises(sqlite3.IntegrityError):
            fleet.write(lambda db, sql=sql: db.execute(sql))


def test_canary_failure_stops_everything(fleet):
    fleet.ready(max_failures=3, pause_after_canary=False)
    fleet.finish(fleet.ids[0], success=False, code="TRANSACTION_FAILED")
    assert fleet.state == "PAUSED" and "카나리" in fleet.view()["message"]
    assert fleet.active() == [] and fleet.advance() == []
    # 관리자가 확인하고 재개하면 같은 실패로 다시 멈추지 않는다.
    fleet.act("resume")
    assert fleet.state == "RUNNING" and fleet.active() == fleet.ids[1:3]


def test_failure_withdraws_undelivered_jobs(fleet):
    ids = fleet.ids
    fleet.ready(canary=0, parallel=3)
    delivered = fleet.write(jobs.dispatch, ids[1], [], True)["id"]
    fleet.finish(ids[0], success=False)
    assert fleet.state == "PAUSED" and fleet.active() == [ids[1]]
    assert fleet.host_state(ids[2]) == "READY"
    # 이미 전달한 작업의 결과는 중단 중에도 기록된다.
    fleet.report(delivered, "PRECHECK", result=result(), token=fleet.tokens[ids[1]])
    fleet.advance()
    assert fleet.host_state(ids[1]) == "SUCCEEDED" and fleet.state == "PAUSED"
    fleet.act("resume")
    assert fleet.active() == ids[2:]
    fleet.finish(ids[3], success=False)
    assert fleet.state == "PAUSED"


def test_failures_within_limit_continue(fleet):
    fleet.ready(canary=0, max_failures=1, parallel=1)
    fleet.finish(fleet.ids[0], success=False)
    assert fleet.state == "RUNNING"
    fleet.finish(fleet.ids[1], success=False)
    assert fleet.state == "PAUSED"


def test_unknown_counts_as_failure_and_can_recover(fleet):
    ids = fleet.ids
    fleet.ready(canary=0, parallel=1)
    job = fleet.write(jobs.dispatch, ids[0], [], True)["id"]
    fleet.report(job, "PRECHECK", "INSTALLING", token=fleet.tokens[ids[0]])
    fleet.write(jobs.sweep, {}, -10)
    fleet.advance()
    assert fleet.state == "PAUSED" and fleet.host_state(ids[0]) == "UNKNOWN"
    fleet.act("resume")
    for host_id in ids[1:]:
        fleet.finish(host_id)
    assert fleet.state == "RUNNING"  # 결과를 모르는 서버가 남아 있으면 끝내지 않는다
    fleet.report(job, start=3, result=result(), token=fleet.tokens[ids[0]])
    fleet.advance()
    assert fleet.state == "COMPLETED" and fleet.view()["counts"] == {"SUCCEEDED": 5}


def test_expired_canary_is_not_treated_as_verified(fleet):
    fleet.ready(pause_after_canary=False)
    fleet.write(lambda db: db.execute(
        "UPDATE jobs SET expires_at = '2000' WHERE state = 'PENDING'"))
    fleet.write(jobs.sweep, {}, 900)
    fleet.advance()
    assert fleet.state == "PAUSED" and fleet.active() == []
    fleet.act("resume")
    assert fleet.active() == fleet.ids[1:3]


def test_canary_without_changes_needs_confirmation(fleet):
    fleet.start(pause_after_canary=False)
    fleet.finish(fleet.ids[0], changes=[], plan_sha256="x")
    fleet.plan_all()
    fleet.act("approve")
    assert fleet.state == "PAUSED" and fleet.active() == []


def test_plan_failures_and_exclusion(fleet):
    ids = fleet.ids
    fleet.start()
    fleet.finish(ids[1], success=False)
    fleet.finish(ids[2], changes=[], plan_sha256="x")
    # 꺼져 있는 서버를 빼면 기다리지 않고 검토로 넘어간다.
    fleet.write(campaigns.exclude, fleet.campaign, ids[3], "lee", None)
    fleet.plan_all()
    assert fleet.state == "REVIEW"
    assert [fleet.host_state(i) for i in ids] == ["READY", "PLAN_FAILED", "NO_CHANGE", "EXCLUDED", "READY"]
    raises(409, fleet.write, campaigns.exclude, fleet.campaign, ids[3], "lee", None)
    fleet.act("approve")
    fleet.finish(ids[0])
    raises(409, fleet.write, campaigns.exclude, fleet.campaign, ids[0], "lee", None)
    fleet.act("resume")
    fleet.finish(ids[4])
    assert fleet.state == "COMPLETED"


def test_nothing_to_install(fleet):
    fleet.start()
    fleet.plan_all(changes=())
    assert fleet.state == "COMPLETED"


def test_busy_host_is_retried(fleet):
    manual = fleet.plan()
    fleet.start()
    assert fleet.host_state(fleet.ids[0]) == "PLAN_WAIT"
    fleet.write(jobs.cancel, manual, "kim", None)
    assert fleet.advance() == [fleet.ids[0]]


def test_pause_and_cancel(fleet):
    ids = fleet.ids
    fleet.ready(canary=0)
    fleet.act("pause")
    assert fleet.active() == [] and fleet.state == "PAUSED"
    fleet.act("resume")
    delivered = fleet.write(jobs.dispatch, ids[0], [], True)["id"]
    fleet.act("cancel")
    assert fleet.state == "CANCELLED" and fleet.active() == [ids[0]]
    fleet.report(delivered, "PRECHECK", result=result(), token=fleet.tokens[ids[0]])
    assert fleet.advance() == [] and fleet.host_state(ids[0]) == "SUCCEEDED"
    raises(409, fleet.act, "resume")


def test_creation_rules(fleet):
    raises(422, fleet.write, campaigns.create, {
        "name": "x", "host_ids": fleet.ids[:1], "canary_host_ids": fleet.ids[1:2], "plan": PLAN}, "k", None)
    raises(409, lambda: fleet.start(plan={**PLAN, "snapshots": ["none"]}))
    fleet.start(hosts=fleet.ids[:2])
    raises(409, lambda: fleet.start(hosts=fleet.ids[1:]))
    fleet.act("cancel")
    fleet.start()
    _, retired = fleet.add_host()
    fleet.write(service.host_action, retired, "retire", "k", None)
    raises(409, lambda: fleet.start(hosts=[retired]))


def test_snapshots_match_each_host(fleet):
    ids = fleet.ids
    fleet.write(lambda db: db.execute("UPDATE hosts SET os_version = '8.10' WHERE id = ?", (ids[1],)))
    fleet.write(lambda db: db.execute("UPDATE hosts SET os_id = 'centos' WHERE id = ?", (ids[2],)))
    for major in ("8", "9"):
        fleet.write(snapshots.add, {
            "id": f"r{major}", "kind": "mirror", "os_id": "rocky", "os_major": major, "arch": "x86_64",
            "repos": ["baseos"], "package_count": 1, "size_bytes": 1, "has_advisories": True}, [], "kim")
    fleet.start(hosts=ids[:3], plan={**PLAN, "snapshots": ["r8", "r9"]})
    used = {}
    for host_id in ids[:2]:
        spec = fleet.write(jobs.dispatch, host_id, [], True)
        used[host_id] = spec["params"]["snapshots"]
        fleet.report(spec["id"], "PRECHECK", token=fleet.tokens[host_id], result=result(
            changes=[CHANGE], plan_sha256="a"))
    fleet.advance()
    assert used == {ids[0]: ["r9"], ids[1]: ["r8"]} and fleet.host_state(ids[2]) == "EXCLUDED"
    # 실행 중인 작업이 없어도 끝나지 않은 배포가 쓰는 스냅샷은 지울 수 없다.
    assert fleet.state == "REVIEW"
    raises(409, fleet.write, snapshots.delete, "r9", "kim")
    fleet.act("cancel")
    fleet.write(snapshots.delete, "r9", "kim")


def test_reboot_follows_install(fleet):
    ids = fleet.ids
    fleet.write(lambda db: db.execute(
        "UPDATE hosts SET agent_version = '0.3.2' WHERE id = ?", (ids[4],)))
    fleet.ready(reboot="if_required", parallel=1, pause_after_canary=False)
    assert fleet.host_state(ids[4]) == "EXCLUDED"  # 재부팅할 수 없는 Agent에는 설치도 하지 않는다
    fleet.finish(ids[0], changes=[CHANGE], reboot_required=True)
    # 재부팅이 끝날 때까지 카나리 단계가 끝나지 않는다.
    assert fleet.active(jobs.REBOOT) == ids[:1] and fleet.active() == []
    assert fleet.host_state(ids[0]) == "REBOOTING"
    fleet.finish(ids[0])
    assert fleet.host_state(ids[0]) == "SUCCEEDED" and fleet.active() == ids[1:2]
    fleet.finish(ids[1], changes=[CHANGE], reboot_required=False)
    assert fleet.host_state(ids[1]) == "SUCCEEDED" and fleet.active() == ids[2:3]
    fleet.finish(ids[2], changes=[CHANGE], reboot_required=True)
    fleet.act("pause")  # 전달하지 않은 재부팅도 회수한다
    assert fleet.host_state(ids[2]) == "REBOOT_WAIT" and fleet.active(jobs.REBOOT) == []
    fleet.act("resume")
    fleet.finish(ids[2], success=False, code="SERVICES_FAILED")
    assert fleet.state == "PAUSED" and fleet.host_state(ids[2]) == "REBOOT_FAILED"
    fleet.act("resume")
    fleet.finish(ids[3], changes=[CHANGE], reboot_required=False)
    assert fleet.state == "COMPLETED" and "성공 3대, 실패 1대" in fleet.view()["message"]


def reboot_policy(fleet):
    return fleet.view()["reboot"]


def test_reboot_campaign_is_blocked(fleet):
    fleet.reboot_enabled = False
    for policy in ("if_required", "always"):
        raises(403, lambda: fleet.start(reboot=policy))
    fleet.start()
    assert fleet.state == "PLANNING"


@pytest.mark.parametrize("delivered", [False, True])
def test_disabling_reboot_keeps_installing(fleet, delivered):
    """재부팅을 비활성화하고 Server를 재시작해도 진행 중인 배포는 재부팅 없이 이어진다."""
    ids = fleet.ids
    fleet.ready(reboot="always", parallel=1, pause_after_canary=False)
    fleet.finish(ids[0], changes=[CHANGE], reboot_required=True)
    assert fleet.active(jobs.REBOOT) == ids[:1]
    if delivered:  # 응답이 유실되어 Agent는 받지 못했다
        fleet.write(jobs.dispatch, ids[0], [], True, reboot_enabled=True)
    fleet.reboot_enabled = False
    fleet.write(campaigns.disable_reboots)
    assert reboot_policy(fleet) == "never"
    assert fleet.write(jobs.dispatch, ids[0], [], True, reboot_enabled=False) is None
    fleet.advance()
    assert fleet.host_state(ids[0]) == "SUCCEEDED" and fleet.active(jobs.REBOOT) == []
    for host_id in ids[1:]:
        assert fleet.active() == [host_id]
        fleet.finish(host_id, changes=[CHANGE], reboot_required=True)
    assert fleet.state == "COMPLETED" and "성공 5대, 실패 0대" in fleet.view()["message"]
    with fleet.database.read() as db:
        assert [a["actor"] for a in service.list_audit(db, 50, "campaign.reboot", None)] == ["system"]


def test_disabling_reboot_cancels_waiting_job(fleet):
    job = fleet.write(jobs.create_reboot, fleet.host_id, "kim", None, 60, reboot_enabled=True)
    plan = fleet.write(jobs.create_plan, fleet.ids[1], PLAN, "kim", None, 60)
    fleet.write(campaigns.disable_reboots)
    assert fleet.job(job)["state"] == "CANCELLED" and fleet.job(plan)["state"] == "PENDING"
