"""리포트 작성 테스트."""
import pytest
from test_campaigns import PLAN, Fleet
from test_jobs import CHANGE, result

from ospatch_server import jobs, reports


@pytest.fixture
def fleet(tmp_path):
    fleet = Fleet(tmp_path / "t.db", count=4)
    fleet.folder = tmp_path / "report"
    fleet.make = lambda: reports.write_pending(fleet.database, fleet.folder)
    fleet.names = lambda: sorted(path.name for path in fleet.folder.glob("*")) if fleet.folder.exists() else []

    def last_plan():
        with fleet.database.read() as db:
            return next(j["id"] for j in jobs.list_jobs(db, fleet.host_id, 9) if j["type"] == jobs.PLAN)

    def finish_job(**outcome):
        job_id = fleet.write(jobs.dispatch, fleet.host_id, [], True, reboot_enabled=True)["id"]
        fleet.report(job_id, "PRECHECK", result=result(**outcome))

    fleet.last_plan, fleet.finish_job = last_plan, finish_job
    yield fleet
    fleet.database.close()


def text(fleet, part):
    return next(fleet.folder.glob(f"*{part}*")).read_text(encoding="utf-8")


def queue(fleet):
    with fleet.database.read() as db:
        return db.execute("SELECT count(*) FROM report_queue").fetchone()[0]


def test_campaign_makes_one_file_for_all_hosts(fleet):
    names = [f"web-{n}" for n in range(4)]
    for name, host_id in zip(names, fleet.ids):
        fleet.write(lambda db, n=name, i=host_id: db.execute("UPDATE hosts SET hostname = ? WHERE id = ?", (n, i)))
    fleet.start(canary=1, parallel=4, max_failures=4, pause_after_canary=False)
    assert fleet.make() == 0 and fleet.names() == []
    fleet.finish(fleet.ids[3], success=False, message="파일 충돌 <b>x</b>")
    fleet.plan_all()
    assert fleet.state == "REVIEW" and fleet.make() == 0
    assert len(fleet.names()) == 1 and "점검" in fleet.names()[0]
    page = text(fleet, "점검")
    assert "점검 통과 3대" in page and "점검 실패 1대" in page and "승인 대기" in page

    fleet.act("approve")
    fleet.finish(fleet.ids[0], changes=[CHANGE], reboot_required=True, warnings=["설치 스크립트 오류"])
    fleet.finish(fleet.ids[1], success=False, message="실패 원인")
    assert fleet.make() == 0 and len(fleet.names()) == 1  # 끝나기 전에는 만들지 않는다
    fleet.finish(fleet.ids[2], changes=[CHANGE])
    assert fleet.state == "COMPLETED" and fleet.make() == 0 and queue(fleet) == 0
    assert len(fleet.names()) == 2
    page = text(fleet, "결과")
    assert all(name in page for name in names)
    assert "성공 2대" in page and ">실패 1대" in page and "점검 실패 1대" in page and "실패 원인" in page
    assert "설치 스크립트 오류" in page and "서버가 1대 있습니다: web-0" in page
    assert "<b>x</b>" not in page and "&lt;b&gt;x&lt;/b&gt;" in page
    assert "http" not in page
    with fleet.database.read() as db:
        assert sorted(reports.files(db, fleet.campaign)) == fleet.names()


def test_cancelled_campaign_waits_for_running_hosts(fleet):
    fleet.ready(canary=1)
    host_id = fleet.active()[0]
    job = fleet.write(jobs.dispatch, host_id, [], True)["id"]
    fleet.act("cancel")
    fleet.make()
    assert not [name for name in fleet.names() if "결과" in name] and queue(fleet) == 1
    fleet.write(lambda db: db.execute("UPDATE jobs SET state = 'UNKNOWN' WHERE id = ?", (job,)))
    fleet.make()
    assert "결과 확인 안 됨 1대" in text(fleet, "결과") and queue(fleet) == 0
    fleet.report(job, "PRECHECK", result={"success": True, "code": None, "message": "ok", "changes": [CHANGE]},
                 token=fleet.tokens[host_id])
    fleet.make()
    assert "성공 1대" in text(fleet, "결과") and "설치하지 않음 3대" in text(fleet, "결과")
    assert len(fleet.names()) == 2  # 같은 파일을 갱신한다


def test_nothing_to_install_is_reported(fleet):
    fleet.start()
    fleet.plan_all(changes=[])
    fleet.make()
    assert fleet.state == "COMPLETED" and "변경 없음 4대" in text(fleet, "결과")


def test_single_jobs(fleet):
    fleet.finish_plan()
    assert fleet.make() == 0 and fleet.names() == [] and queue(fleet) == 0  # 단순 미리 보기
    fleet.write(jobs.create_apply, fleet.last_plan(), "kim", None, 60)
    fleet.finish_job(changes=[CHANGE])
    fleet.make()
    assert len(fleet.names()) == 1 and "성공 1대" in text(fleet, "결과")
    fleet.write(jobs.create_reboot, fleet.host_id, "kim", None, 60, reboot_enabled=True)
    fleet.finish_job()
    fleet.make()
    assert len(fleet.names()) == 2 and any("재부팅" in name for name in fleet.names())


def test_deep_check(fleet):
    params = {**PLAN, "test": True}
    with pytest.raises(jobs.ServiceError, match="0.5.0"):
        fleet.write(jobs.create_plan, fleet.host_id, params, "kim", None, 60)
    fleet.write(lambda db: db.execute("UPDATE hosts SET agent_version = '0.5.0'"))
    fleet.write(jobs.create_plan, fleet.host_id, params, "kim", None, 60)
    fleet.finish_job(success=False, code="TEST_FAILED", message="파일 충돌")
    fleet.make()
    assert "점검 실패 1대" in text(fleet, "점검") and "TEST_FAILED" in text(fleet, "점검")


def test_failed_write_is_retried(fleet):
    fleet.start()
    fleet.plan_all(changes=[])
    fleet.folder.write_text("디렉터리가 아님")
    assert fleet.make() == 1 and queue(fleet) == 1
    fleet.folder.unlink()
    assert fleet.make() == 0 and queue(fleet) == 0 and len(fleet.names()) == 1


def test_change_while_writing_is_not_lost(fleet, monkeypatch):
    fleet.ready(canary=1)
    fleet.make()
    host_id = fleet.active()[0]
    job = fleet.write(jobs.dispatch, host_id, [], True)["id"]
    fleet.act("cancel")
    fleet.write(lambda db: db.execute("UPDATE jobs SET state = 'UNKNOWN' WHERE id = ?", (job,)))
    render = reports.render

    def late(data):
        fleet.report(job, "PRECHECK", result={"success": True, "code": None, "message": "ok", "changes": []},
                     token=fleet.tokens[host_id])
        return render(data)

    monkeypatch.setattr(reports, "render", late)
    fleet.make()
    monkeypatch.setattr(reports, "render", render)
    assert queue(fleet) == 1
    fleet.make()
    assert "성공 1대" in text(fleet, "결과") and queue(fleet) == 0


@pytest.mark.parametrize("name", ["../../etc/passwd", "1월 정기/패치", "...", "가" * 100])
def test_file_name_is_safe(fleet, name):
    fleet.start(name=name)
    fleet.plan_all(changes=[])
    assert fleet.make() == 0
    assert len(fleet.names()) == 1 and not fleet.names()[0].startswith(".")
