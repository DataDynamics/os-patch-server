"""작업 상태와 이력 규칙 테스트. 표준 라이브러리만으로 실행된다."""
import sqlite3
import uuid

import pytest

from ospatch_server import db as dbm
from ospatch_server import jobs, service

ALL = {"mode": "all", "packages": [], "exclude": [], "repos": []}
CHANGE = {"action": "upgrade", "name": "bash", "arch": "x86_64", "old_evr": "5-1",
          "new_evr": "5-2", "repo": "base"}


class Env:
    def __init__(self, path):
        dbm.migrate(path)
        self.database = dbm.Database(path)
        self.token, self.host_id = self.add_host()

    def add_host(self, version="0.4.0"):
        with self.database.write() as db:
            created = service.enroll(db, {
                "machine_id": uuid.uuid4().hex, "hostname": "h", "os_id": "rocky",
                "os_version": "9", "arch": "x86_64", "agent_version": version}, None)
            service.host_action(db, created["host_id"], "approve", "t", None)
        return created["token"], created["host_id"]

    def write(self, func, *args, **options):
        with self.database.write() as db:
            return func(db, *args, **options)

    def plan(self, expire=60):
        return self.write(jobs.create_plan, self.host_id, ALL, "kim", None, expire)

    def dispatch(self, active=(), first=True, **options):
        return self.write(jobs.dispatch, self.host_id, list(active), first, **options)

    def report(self, job_id, *states, start=1, result=None, log=None, token=None):
        events = [{"seq": start + i, "state": s, "message": "", "time": ""}
                  for i, s in enumerate(states)]
        return self.write(jobs.report, token or self.token, job_id,
                          {"events": events, "log": log, "result": result})

    def job(self, job_id):
        with self.database.read() as db:
            return jobs.job_detail(db, job_id)

    def finish_plan(self, changes=(CHANGE,)):
        plan = self.plan()
        self.dispatch()
        self.report(plan, "PRECHECK", result=result(changes=list(changes), plan_sha256="abc"))
        return plan


def result(success=True, changes=(), **extra):
    return {"success": success, "code": None, "message": "ok", "changes": list(changes), **extra}


@pytest.fixture
def env(tmp_path):
    env = Env(tmp_path / "t.db")
    yield env
    env.database.close()


def raises(status, func, *args):
    with pytest.raises(service.ServiceError) as caught:
        func(*args)
    assert caught.value.status == status


def test_plan_then_apply(env):
    plan = env.finish_plan()
    assert env.job(plan)["state"] == "SUCCEEDED" and env.job(plan)["changes"] == [CHANGE]
    apply_id, _ = env.write(jobs.create_apply, plan, "lee", None, 60)
    spec = env.dispatch()
    assert spec["type"] == "patch.apply" and spec["params"]["plan_sha256"] == "abc"
    env.report(apply_id, "PRECHECK", "DOWNLOADING", "INSTALLING")
    assert env.job(apply_id)["state"] == "INSTALLING"
    env.report(apply_id, "VERIFYING", start=4, result=result(changes=[CHANGE], reboot_required=True))
    done = env.job(apply_id)
    assert done["state"] == "SUCCEEDED" and done["result"]["reboot_required"]
    assert [e["state"] for e in done["events"]] == [
        "PENDING", "DISPATCHED", "PRECHECK", "DOWNLOADING", "INSTALLING", "VERIFYING", "SUCCEEDED"]
    with env.database.read() as db:
        host = service.authenticate(db, env.token)
        assert host["inventory_requested_at"] is not None


def test_apply_requires_finished_plan_with_changes(env):
    plan = env.plan()
    raises(409, env.write, jobs.create_apply, plan, "k", None, 60)
    env.dispatch()
    env.report(plan, "PRECHECK", result=result(plan_sha256="x"))
    raises(409, env.write, jobs.create_apply, plan, "k", None, 60)


def test_one_active_job_and_agent_version(env):
    env.plan()
    raises(409, env.plan)
    env.token, env.host_id = env.add_host("0.1.0")
    raises(409, env.plan)


def test_lost_response_is_redelivered(env):
    plan = env.plan()
    assert env.dispatch()["id"] == plan
    assert env.dispatch()["id"] == plan
    assert env.dispatch(active=[plan]) is None
    env.report(plan, "PRECHECK")
    # 오래 대기한 poll은 낡은 정보이므로 작업을 실패로 만들지 않는다.
    assert env.dispatch(first=False) is None and env.job(plan)["state"] == "PRECHECK"
    assert env.dispatch(first=True) is None
    assert env.job(plan)["failure_code"] == "AGENT_LOST_JOB"


def test_report_is_idempotent_and_never_goes_back(env):
    plan = env.plan()
    env.dispatch()
    log = {"offset": 0, "length": 3, "data": "abc"}
    assert env.report(plan, "PRECHECK", "INSTALLING", log=log) == {"log_offset": 3}
    assert env.report(plan, "PRECHECK", "INSTALLING", log=log) == {"log_offset": 3}
    env.report(plan, "DOWNLOADING", start=3)
    assert env.job(plan)["state"] == "INSTALLING"
    env.report(plan, result=result(changes=[CHANGE]))
    env.report(plan, result=result(success=False))
    env.report(plan, "VERIFYING", start=4)
    job = env.job(plan)
    assert job["state"] == "SUCCEEDED" and len(job["events"]) == 7
    with env.database.read() as db:
        assert jobs.job_log(db, plan) == "abc"


def test_other_host_cannot_report(env):
    plan = env.plan()
    other, _ = env.add_host()
    raises(404, lambda: env.report(plan, "PRECHECK", token=other))


def test_expire_and_cancel(env):
    expired = env.plan(expire=-1)
    assert env.dispatch() is None and env.job(expired)["state"] == "EXPIRED"
    swept = env.plan(expire=-1)
    env.write(jobs.sweep, {}, 900)
    assert env.job(swept)["state"] == "EXPIRED"
    cancelled = env.plan()
    env.write(jobs.cancel, cancelled, "k", None)
    assert env.job(cancelled)["state"] == "CANCELLED"
    running = env.plan()
    env.dispatch()
    raises(409, env.write, jobs.cancel, running, "k", None)


def test_unknown_recovers_or_is_closed(env):
    plan = env.plan()
    env.dispatch()
    env.report(plan, "PRECHECK", "INSTALLING")
    env.write(jobs.sweep, {env.host_id: service.timestamp()}, 900)
    assert env.job(plan)["state"] == "INSTALLING"
    env.write(jobs.sweep, {}, -10)
    assert env.job(plan)["state"] == "UNKNOWN"
    env.report(plan, "VERIFYING", start=3)
    assert env.job(plan)["state"] == "VERIFYING"
    env.write(jobs.sweep, {}, -10)
    env.write(jobs.cancel, plan, "k", None)
    assert env.job(plan)["failure_code"] == "CLOSED_BY_ADMIN"


@pytest.mark.parametrize("sql", [
    "DELETE FROM jobs", "UPDATE jobs SET message = 'x'", "DELETE FROM job_events",
    "UPDATE job_package_changes SET name = 'x'"])
def test_history_is_protected(env, sql):
    env.finish_plan()
    with pytest.raises(sqlite3.IntegrityError):
        env.write(lambda db: db.execute(sql))


def test_reboot_job(env):
    job = env.write(jobs.create_reboot, env.host_id, "kim", None, 60, reboot_enabled=True)
    assert env.dispatch(reboot_enabled=True)["type"] == "host.reboot"
    env.report(job, "PRECHECK", "REBOOTING")
    assert env.job(job)["state"] == "REBOOTING"
    env.report(job, "VERIFYING", start=3, result=result())
    assert env.job(job)["state"] == "SUCCEEDED"
    _, old = env.add_host("0.3.2")
    with pytest.raises(service.ServiceError) as caught:
        env.write(jobs.create_reboot, old, "kim", None, 60, reboot_enabled=True)
    assert caught.value.status == 409


def test_reboot_is_blocked_by_default(env):
    raises(403, env.write, jobs.create_reboot, env.host_id, "kim", None, 60)
    with env.database.read() as db:
        assert jobs.list_jobs(db, None, 10) == []


def test_undelivered_reboot_is_not_sent_again(env):
    """허용하던 때에 전달했지만 Agent가 받지 못한 재부팅은 비활성화한 뒤 다시 전달하지 않는다."""
    job = env.write(jobs.create_reboot, env.host_id, "kim", None, 60, reboot_enabled=True)
    assert env.dispatch(reboot_enabled=True)
    assert env.dispatch([job]) is None and env.job(job)["state"] == "DISPATCHED"  # Agent가 받았다
    assert env.dispatch(first=False) is None and env.job(job)["state"] == "DISPATCHED"
    assert env.dispatch() is None and env.job(job)["state"] == "CANCELLED"


def test_migration_keeps_history(tmp_path, monkeypatch):
    """이전 버전 DB의 작업 이력과 보호 규칙이 테이블을 다시 만든 뒤에도 유지된다."""
    steps = dbm._migrations()
    monkeypatch.setattr(dbm, "_migrations", lambda: steps[:4])
    path = tmp_path / "old.db"
    dbm.migrate(path)
    with dbm.closing(dbm._connect(path)) as db:
        db.execute("INSERT INTO hosts (id, machine_id, hostname, status, os_id, os_version, arch,"
                   " agent_version, enrolled_at) VALUES ('h','m','h','approved','r','9','x','1','t')")
        for job, plan in (("p", None), ("a", "p")):
            db.execute("INSERT INTO jobs (id, host_id, type, state, params, plan_job_id, hostname,"
                       " os_id, os_version, requested_by, created_at, expires_at) VALUES"
                       " (?,'h','patch.plan','SUCCEEDED','{}',?,'h','r','9','k','t','t')", (job, plan))
        db.execute("INSERT INTO job_events (job_id, state, message, received_at) VALUES ('p','X','','t')")
    monkeypatch.setattr(dbm, "_migrations", lambda: steps)
    dbm.migrate(path)
    with dbm.closing(dbm._connect(path)) as db:
        assert [tuple(r) for r in db.execute("SELECT id, plan_job_id FROM jobs ORDER BY id")] == [
            ("a", "p"), ("p", None)]
        assert db.execute("SELECT count(*) FROM job_events").fetchone()[0] == 1
        for sql in ("DELETE FROM jobs", "UPDATE jobs SET state = 'FAILED'",
                    "INSERT INTO job_events (job_id, state, message, received_at) VALUES ('?','X','','t')"):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(sql)
