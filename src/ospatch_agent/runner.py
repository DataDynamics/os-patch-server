"""작업 하나를 실행하는 프로세스. Agent와 분리된 systemd unit에서 동작한다.

실행 중 Python이나 Agent 자신이 업데이트될 수 있으므로 필요한 모듈을 시작할 때 모두 불러온다.
"""
import glob
import json
import os
import shutil
import subprocess
import sys
import time
import traceback

from . import changes, inventory, logs

JOBS_DIR = "/var/lib/ospatch/jobs"
PLAN_TIMEOUT = 1800
MIN_BOOT_FREE = 150 * 1024 * 1024


class JobError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def write_json(path, data):
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False)
        handle.flush()
        os.fsync(handle.fileno())
    os.rename(temp, path)
    directory = os.open(os.path.dirname(path), os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def read_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def package_set():
    return {(p["name"], p["epoch"], p["version"], p["release"], p["arch"])
            for p in inventory.packages()}


def failed_units():
    result = subprocess.run(
        ["systemctl", "list-units", "--state=failed", "--no-legend", "--no-pager", "--plain"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        universal_newlines=True, timeout=60)
    return {line.split()[0] for line in result.stdout.splitlines() if line.strip()}


def clean_cache(keep):
    """다른 스냅샷의 메타데이터 캐시를 지운다. 스냅샷마다 이름이 달라 그대로 두면 계속 쌓인다."""
    for path in glob.glob("/var/cache/dnf/ospatch-*") + glob.glob("/var/cache/yum/*/*/ospatch-*"):
        if any(os.path.basename(path).startswith(name) for name in keep):
            continue
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            os.unlink(path)


def helper_command():
    directory = os.path.dirname(os.path.abspath(__file__))
    try:
        import dnf  # noqa: F401
    except ImportError:
        return ["/usr/bin/python", os.path.join(directory, "helper_yum.py")]
    return [sys.executable, "-s", "-B", os.path.join(directory, "helper_dnf.py")]


class Job:
    def __init__(self, directory, log):
        self.directory = directory
        self.log = log
        self.spec = read_json(self.path("spec.json"))
        self.seq = 0

    def path(self, name):
        return os.path.join(self.directory, name)

    def event(self, state, message):
        self.log.write(message)
        self.seq += 1
        line = json.dumps({"seq": self.seq, "state": state, "message": message,
                           "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
                          ensure_ascii=False)
        with open(self.path("events.jsonl"), "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def run(self):
        self.event("PRECHECK", "서버 상태 확인과 의존성 계산")
        before = package_set()
        units_before = failed_units()
        write_json(self.path("before.json"), sorted(before))
        with open(self.path("output.log"), "a", encoding="utf-8") as log:
            return self._run_helper(before, units_before, log)

    def _run_helper(self, before, units_before, log):
        apply = self.spec["type"] == "patch.apply"
        sources = [dict(source, url=self.spec["server"] + source["path"])
                   for source in self.spec["params"].get("sources", [])]
        clean_cache([source["id"] for source in sources])
        request = dict(self.spec["params"], sources=sources)
        process = subprocess.Popen(
            helper_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
            universal_newlines=True, cwd="/", env=dict(os.environ, LC_ALL="C.UTF-8"
                                                       if os.path.isdir("/usr/lib/locale/C.UTF-8")
                                                       or os.path.isdir("/usr/lib/locale/C.utf8")
                                                       else "en_US.UTF-8"))
        done = None
        plan = None
        installing = False
        try:
            process.stdin.write(json.dumps(request) + "\n")
            process.stdin.flush()
            for line in process.stdout:
                message = json.loads(line)
                if message["type"] == "error":
                    code = message["code"]
                    if installing and code == "PKG_MANAGER_ERROR":
                        code = "TRANSACTION_FAILED"
                    raise JobError(code, message["message"].strip())
                if message["type"] == "plan":
                    plan = self._read_plan(message, before)
                    if apply:
                        self._check_plan(plan)
                    process.stdin.write("go\n" if apply else "stop\n")
                    process.stdin.flush()
                elif message["type"] == "stage":
                    texts = {"DOWNLOADING": "RPM 다운로드", "INSTALLING": "RPM 설치"}
                    installing = message["state"] == "INSTALLING"
                    self.event(message["state"], texts[message["state"]])
                elif message["type"] == "done":
                    done = message
        finally:
            try:
                process.stdin.close()
            except OSError:
                pass
            process.wait()
        if plan is None or (apply and done is None):
            raise JobError("HELPER_CRASHED",
                           "패키지 관리자가 비정상 종료했습니다(종료 코드 {})".format(process.returncode))
        if not apply:
            count = len(plan["changes"])
            return dict(success=True, code=None, changes=plan["changes"],
                        message="변경될 패키지 {}개".format(count) if count else "변경할 패키지가 없습니다",
                        plan_sha256=plan["sha256"], download_bytes=plan["bytes"])
        return self._verify(before, units_before, plan, done)

    @staticmethod
    def _read_plan(message, before):
        install = {tuple(p[:5]) for p in message["install"]}
        remove = {tuple(p) for p in message["remove"]}
        repos = {tuple(p[:5]): p[5] for p in message["install"]}
        after = (before - remove) | install
        return {
            "install": install, "remove": remove, "repos": repos,
            "changes": changes.describe(before, after, repos),
            "sha256": changes.plan_hash(install, remove),
            "bytes": sum(p[6] for p in message["install"]),
        }

    def _check_plan(self, plan):
        if plan["sha256"] != self.spec["params"]["plan_sha256"]:
            raise JobError("PLAN_CHANGED",
                           "미리 보기 이후 서버나 repo가 바뀌어 설치 내용이 달라졌습니다. "
                           "미리 보기를 다시 실행해 확인하십시오")
        space = os.statvfs("/var/cache")
        # 내려받은 RPM과 비슷한 크기의 여유를 더 확보한다. 설치 공간은 rpm이 따로 검사한다.
        if space.f_bavail * space.f_frsize < plan["bytes"] * 2:
            raise JobError("NO_SPACE", "/var/cache의 여유 공간이 부족합니다")
        if any(p[0].startswith("kernel") for p in plan["install"]) and os.path.isdir("/boot"):
            space = os.statvfs("/boot")
            if space.f_bavail * space.f_frsize < MIN_BOOT_FREE:
                raise JobError("NO_SPACE", "/boot의 여유 공간이 150MB보다 적어 커널을 설치할 수 없습니다")

    def _verify(self, before, units_before, plan, done):
        self.event("VERIFYING", "설치 결과 확인")
        after = package_set()
        actual = changes.describe(before, after, plan["repos"])
        missing = sorted(p for p in plan["install"] if p not in after)
        remaining = sorted(p for p in plan["remove"] - plan["install"] if p in after)
        required, reason = inventory.reboot_required()
        warnings = ["설치 스크립트 오류: " + text for text in done["warnings"]]
        warnings += ["새로 실패한 서비스: " + unit for unit in sorted(failed_units() - units_before)]
        result = dict(changes=actual, transaction_id=done["transaction_id"], reboot_required=required,
                      reboot_reason=reason, warnings=warnings)
        if missing or remaining:
            names = ", ".join(sorted({p[0] for p in missing + remaining})[:20])
            return dict(result, success=False, code="VERIFY_FAILED",
                        message="계획과 다르게 설치된 패키지가 있습니다: " + names)
        return dict(result, success=True, code=None,
                    message="패키지 {}개 변경 완료".format(len(actual)))


def failure(directory, code, message):
    """실패 결과를 만든다. 일부만 설치되었을 수 있으므로 실제로 바뀐 패키지를 함께 기록한다."""
    actual, warnings = [], []
    before_file = os.path.join(directory, "before.json")
    if os.path.exists(before_file):
        try:
            before = {tuple(p) for p in read_json(before_file)}
            actual = changes.describe(before, package_set())
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            warnings.append("변경 내역을 확인하지 못했습니다: {}".format(exc))
    if actual:
        warnings.append("작업은 실패했지만 패키지 {}개가 변경되었습니다".format(len(actual)))
    return dict(success=False, code=code, message=message[:4000], changes=actual, warnings=warnings)


def run_job(job_id):
    directory = os.path.join(JOBS_DIR, job_id)
    try:
        # 같은 작업이 두 번 전달되어도 실행은 한 번만 한다.
        os.close(os.open(os.path.join(directory, "started"), os.O_CREAT | os.O_EXCL, 0o600))
    except FileExistsError:
        return 0
    with logs.JobLog(job_id) as log:
        spec_type = None
        try:
            job = Job(directory, log)
            spec_type = job.spec["type"]
            log.start(job.spec)
            result = job.run()
        except JobError as exc:
            result = failure(directory, exc.code, str(exc))
        except Exception:  # 어떤 오류든 결과를 남겨야 이력이 끝난다.
            result = failure(directory, "INTERNAL_ERROR", traceback.format_exc()[-3000:])
        write_json(os.path.join(directory, "result.json"), result)
        log.result(spec_type, result)
    return 0
