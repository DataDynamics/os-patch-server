import pytest

from ospatch_agent import changes, jobs, logs, runner

ID = "7c0e8a52-3f5b-4f0e-9a51-0a4c1b8f7d21"


def pkg(name, version, arch="x86_64", epoch=0):
    return (name, epoch, version, "1", arch)


def summary(before, after):
    return [(c["action"], c["name"], c["old_evr"], c["new_evr"])
            for c in changes.describe(set(before), set(after))]


def test_describe():
    kernels = [pkg("kernel", "1"), pkg("kernel", "2"), pkg("kernel", "3")]
    assert summary([pkg("a", "1"), pkg("b", "1"), pkg("c", "1")],
                   [pkg("a", "2", epoch=1), pkg("c", "1"), pkg("d", "1")]) == [
        ("upgrade", "a", "1-1", "1:2-1"), ("remove", "b", "1-1", ""), ("install", "d", "", "1-1")]
    assert summary(kernels, kernels[1:] + [pkg("kernel", "4")]) == [
        ("install", "kernel", "", "4-1"), ("remove", "kernel", "1-1", "")]


def test_plan_hash_ignores_order():
    a, b = pkg("a", "1"), pkg("b", "1")
    assert changes.plan_hash([a, b], []) == changes.plan_hash({b, a}, set())
    assert changes.plan_hash([a], [b]) != changes.plan_hash([b], [a])


@pytest.fixture
def directory(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "JOBS_DIR", str(tmp_path))
    monkeypatch.setattr(logs, "LOG_DIR", str(tmp_path / "log"))
    (tmp_path / ID).mkdir()
    return tmp_path / ID


class FakeClient:
    def __init__(self):
        self.bodies, self.offset = [], 0

    def call(self, method, path, body, timeout):
        self.bodies.append(body)
        if body.get("log"):
            self.offset = body["log"]["offset"] + body["log"]["length"]
        return {"log_offset": self.offset}


def test_interrupted_job_reports_actual_changes(directory, monkeypatch):
    monkeypatch.setattr(jobs, "_unit_running", lambda job_id: False)
    monkeypatch.setattr(runner, "package_set", lambda: {pkg("a", "2")})
    runner.write_json(str(directory / "before.json"), [pkg("a", "1")])
    (directory / "started").touch()
    (directory / "events.jsonl").write_text(
        '{"seq": 1, "state": "PRECHECK", "message": "", "time": ""}\n{"seq": 2, "sta')
    (directory / "output.log").write_text("로그\n", encoding="utf-8")
    client = FakeClient()
    assert jobs.unfinished() == [ID]
    jobs.Reporter(client).report(ID)
    assert [e["seq"] for e in client.bodies[0]["events"]] == [1]
    assert client.bodies[0]["log"]["data"] == "로그\n"
    result = client.bodies[-1]["result"]
    assert result["code"] == "INTERRUPTED" and result["changes"][0]["new_evr"] == "2-1"
    assert jobs.unfinished() == []
    text = (directory.parent / "log" / "job.log").read_text(encoding="utf-8")
    assert "업데이트: a.x86_64 1-1 -> 2-1" in text and "실패(INTERRUPTED)" in text


def test_accepted_job_is_unfinished_before_runner_starts(directory, monkeypatch):
    calls = []

    class Done:
        returncode, stdout = 0, ""

    monkeypatch.setattr(jobs.subprocess, "run", lambda args, **kw: calls.append(args) or Done())
    spec = {"id": ID, "type": "patch.plan", "params": {}}
    jobs.accept(spec, "http://s")
    jobs.accept(spec, "http://s")
    assert len(calls) == 1 and jobs.unfinished() == [ID]


def test_job_runs_only_once(directory, monkeypatch):
    calls = []
    monkeypatch.setattr(runner, "Job", lambda path, log: calls.append(path) or Fake())

    class Fake:
        spec = {"id": ID, "type": "patch.apply", "params": {"mode": "all", "exclude": ["kernel*"]}}

        def run(self):
            return {"success": True, "message": "완료", "changes": [], "warnings": ["경고"],
                    "reboot_required": True}

    runner.run_job(ID)
    runner.run_job(ID)
    assert len(calls) == 1
    lines = (directory.parent / "log" / "job.log").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 4 and "시작: 설치" in lines[0] and "kernel*" in lines[0]
    assert "WARNING [7c0e8a52] 주의: 경고" in lines[1] and "성공: 완료" in lines[3]


def test_job_runs_without_writable_log(directory, monkeypatch):
    blocker = directory / "file"
    blocker.write_text("")
    monkeypatch.setattr(logs, "LOG_DIR", str(blocker / "log"))
    runner.run_job(ID)  # spec.json이 없어 실패하지만 결과는 남는다
    assert runner.read_json(str(directory / "result.json"))["code"] == "INTERNAL_ERROR"


def test_job_log_rotates(directory, monkeypatch):
    monkeypatch.setattr(logs, "MAX_BYTES", 200)
    monkeypatch.setattr(logs, "BACKUP_COUNT", 2)
    with logs.JobLog(ID) as log:
        for index in range(20):
            log.write("줄 {}".format(index))
    names = sorted(p.name for p in (directory.parent / "log").iterdir())
    assert names == ["job.log", "job.log.1", "job.log.2"]


def test_accept_rejects_path_like_id():
    with pytest.raises(ValueError):
        jobs.accept({"id": "../../etc", "type": "patch.plan", "params": {}}, "http://s")
