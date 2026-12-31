import pytest

from ospatch_agent import changes, inventory, jobs, logs, runner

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


def test_reboot_is_verified_after_boot(directory, monkeypatch):
    before = {"boot_id": "old", "kernel": "k1", "default_kernel": "k2", "failed_units": [], "time": 0}
    monkeypatch.setattr(jobs, "_unit_running", lambda job_id: False)
    (directory / "started").touch()
    runner.append_event(str(directory), 2, "REBOOTING", "")
    client = FakeClient()

    def report(boot_id, verified=None):
        runner.write_json(str(directory / "reboot.json"), before)
        monkeypatch.setattr(inventory, "boot_id", lambda: boot_id)
        monkeypatch.setattr(runner, "verify_reboot", lambda before: verified)
        jobs.Reporter(client).report(ID)

    before["time"] = jobs.time.time()
    report("old")
    report("new")  # 부팅이 끝나지 않음
    assert jobs.unfinished() == [ID] and not (directory / "result.json").exists()
    report("new", {"success": True, "code": None, "message": "ok", "changes": []})
    assert client.bodies[-1]["result"]["success"] and jobs.unfinished() == []
    assert client.bodies[-2]["events"][-1]["seq"] == 3


def test_reboot_that_never_starts_fails(directory, monkeypatch):
    monkeypatch.setattr(jobs, "_unit_running", lambda job_id: False)
    monkeypatch.setattr(inventory, "boot_id", lambda: "same")
    runner.write_json(str(directory / "reboot.json"), {"boot_id": "same", "time": 0})
    jobs.check_interrupted(ID)
    assert runner.read_json(str(directory / "result.json"))["code"] == "REBOOT_NOT_STARTED"


def test_reboot_required_when_running_another_kernel(monkeypatch):
    ok = type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})
    monkeypatch.setattr(inventory, "_run", lambda args, timeout: ok)
    running = inventory.os.uname().release
    for kernel, expected in ((running, False), (None, False), ("other", True)):
        monkeypatch.setattr(inventory, "default_kernel", lambda kernel=kernel: kernel)
        assert inventory.reboot_required()[0] is expected


def test_flusher_always_flushes_finished_packages(monkeypatch):
    from ospatch_agent import durable
    calls, now = [], [100.0]
    monkeypatch.setattr(durable, "flush", lambda: calls.append(now[0]))
    monkeypatch.setattr(durable.time, "time", lambda: now[0])
    flusher = durable.Flusher()
    flusher.progress(0, 10)
    flusher.progress(5, 10)  # 간격이 지나지 않음
    flusher.progress(10, 10)
    assert len(calls) == 2
    now[0] += durable.INTERVAL * 2
    flusher.progress(1, 10)
    assert len(calls) == 3


def test_partial_package_list_is_an_error(monkeypatch):
    broken = type("Result", (), {"returncode": 0, "stdout": "bash\t0\t1\t1\tx86_64\n",
                                 "stderr": "error: db5 error(-30986) from dbcursor->c_get"})
    monkeypatch.setattr(inventory, "_run", lambda args, timeout: broken)
    with pytest.raises(RuntimeError):
        inventory.packages()


def test_rpmdb_backup(directory, tmp_path, monkeypatch):
    source = tmp_path / "db"
    source.mkdir()
    for name in ("Packages", "__db.001", ".rpm.lock"):
        (source / name).write_text(name)
    monkeypatch.setattr(runner, "rpm_lock", lambda: open(str(source / ".rpm.lock")))
    runner.backup_rpmdb(str(directory / "rpmdb"))
    assert sorted(p.name for p in (directory / "rpmdb").iterdir()) == [".dbpath", "Packages"]
    # 되돌리기 전에는 다시 패치하지 않는다.
    monkeypatch.setattr(jobs, "_unit_running", lambda job_id: False)
    jobs.check_interrupted(ID)
    assert "agent-recover.sh" in runner.read_json(str(directory / "result.json"))["message"]
    other = tmp_path / ID.replace("0", "1", 1)
    other.mkdir(exist_ok=True)
    runner.write_json(str(other / "spec.json"), {"id": other.name, "type": "patch.plan", "params": {
        "mode": "all", "packages": [], "exclude": [], "repos": []}})
    runner.run_job(other.name)
    assert runner.read_json(str(other / "result.json"))["code"] == "RECOVERY_NEEDED"
    assert (directory / "rpmdb").exists()


def test_unanswered_systemctl_is_not_an_interruption(directory, monkeypatch):
    def answer(code, text):
        reply = type("Result", (), {"returncode": code, "stdout": text})
        monkeypatch.setattr(jobs.subprocess, "run", lambda *args, **kwargs: reply)
    answer(1, "")
    jobs.check_interrupted(ID)
    assert not (directory / "result.json").exists()
    answer(0, "ActiveState=active\n")
    assert jobs._unit_running(ID)
    answer(0, "ActiveState=inactive\n")
    assert not jobs._unit_running(ID)


HELPER = """
import json, sys
request = json.loads(sys.stdin.readline())
def send(**m): print(json.dumps(m), flush=True)
send(type="plan", install=[["a", 0, "2", "1", "x86_64", "base", 10]] if %(change)s else [], remove=[])
answer = sys.stdin.readline().strip()
open(%(answer)r, "w").write(answer + " " + str(request["test"]))
if answer in ("test", "go"):
    send(type="stage", state="DOWNLOADING")
    send(type="stage", state="TESTING" if answer == "test" else "INSTALLING")
    if %(fail)s:
        send(type="error", code="PKG_MANAGER_ERROR", message="file conflict")
    else:
        send(type="done", transaction_id="1", warnings=[])
"""


@pytest.mark.parametrize("kind, test, change, fail, answer, code", [
    ("patch.plan", True, True, False, "test True", None),
    ("patch.plan", True, True, True, "test True", "TEST_FAILED"),
    ("patch.plan", True, False, False, "stop True", None),
    ("patch.plan", False, True, False, "stop False", None),
    ("patch.apply", True, True, True, "go False", "TRANSACTION_FAILED"),
])
def test_deep_check_never_installs(directory, monkeypatch, kind, test, change, fail, answer, code):
    given = directory / "answer"
    script = directory / "helper.py"
    script.write_text(HELPER % {"change": change, "fail": fail, "answer": str(given)})
    monkeypatch.setattr(runner, "helper_command", lambda: [runner.sys.executable, str(script)])
    monkeypatch.setattr(runner, "package_set", lambda: {pkg("a", "1")})
    monkeypatch.setattr(runner, "failed_units", set)
    monkeypatch.setattr(runner, "clean_cache", lambda keep: None)
    monkeypatch.setattr(runner, "backup_rpmdb", lambda target: None)
    monkeypatch.setattr(runner.Job, "_check_space", staticmethod(lambda plan: None))
    sha = changes.plan_hash({pkg("a", "2")}, set())
    runner.write_json(str(directory / "spec.json"), {"id": ID, "type": kind, "server": "http://s", "params": {
        "mode": "all", "packages": [], "exclude": [], "repos": [], "test": test, "plan_sha256": sha}})
    runner.run_job(ID)
    outcome = runner.read_json(str(directory / "result.json"))
    assert given.read_text() == answer and outcome["code"] == code
    if code is None:
        assert ("설치 시험 통과" in outcome["message"]) is (test and change)
