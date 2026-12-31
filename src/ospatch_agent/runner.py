"""작업 하나를 실행하는 프로세스. Agent와 분리된 systemd unit에서 동작한다.

실행 중 Python이나 Agent 자신이 업데이트될 수 있으므로 필요한 모듈을 시작할 때 모두 불러온다.
"""
import fcntl
import glob
import json
import os
import shutil
import subprocess
import sys
import time
import traceback

from . import changes, durable, inventory, logs

JOBS_DIR = "/var/lib/ospatch/jobs"
PLAN_TIMEOUT = 1800
MIN_BOOT_FREE = 150 * 1024 * 1024
REBOOT = "host.reboot"
# 재부팅 직전 상태를 Agent가 Server에 보고할 시간
REBOOT_DELAY = 6
# 부팅 직후에 잠깐 떴다가 실패하는 서비스까지 확인하기 위한 최소 시간과, 부팅 완료를 기다리는 한도
SETTLE_SECONDS = 60
BOOT_TIMEOUT = 900
RECOVER = ("서버에서 sudo bash /usr/lib/ospatch-agent/bin/agent-recover.sh를 실행해 RPM DB를 되돌린 뒤 "
           "다시 패치하십시오")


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


def append_event(directory, seq, state, message):
    line = json.dumps({"seq": seq, "state": state, "message": message,
                       "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
                      ensure_ascii=False)
    with open(os.path.join(directory, "events.jsonl"), "a", encoding="utf-8") as handle:
        handle.write(line + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def rpm_lock():
    """RPM 트랜잭션 잠금을 얻는다. 설치 도중에 재부팅하면 RPM DB가 손상될 수 있다."""
    result = subprocess.run(["rpm", "--eval", "%{_dbpath}"], stdout=subprocess.PIPE,
                            universal_newlines=True, timeout=60)
    handle = open(os.path.join(result.stdout.strip(), ".rpm.lock"), "a")
    try:
        fcntl.lockf(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise JobError("PKG_MANAGER_BUSY", "다른 RPM 설치 작업이 진행 중이라 재부팅하지 않았습니다")
    return handle


def backup_rpmdb(target):
    """설치 직전의 RPM DB를 남긴다. 설치 중 전원이 끊기면 DB가 손상될 수 있고 rebuilddb로도 복구되지 않는다.

    결과까지 기록한 작업의 백업은 지우므로 중단된 작업에만 남는다. bin/agent-recover.sh가 사용한다.
    """
    lock = rpm_lock()
    try:
        source = os.path.realpath(os.path.dirname(lock.name))
        files = [name for name in os.listdir(source)
                 # EL7의 __db.*는 실행 중에만 쓰는 공유 메모리다. 잠금 파일은 열었다 닫으면 잠금이 풀린다.
                 if os.path.isfile(os.path.join(source, name))
                 and not name.startswith("__db.") and name != ".rpm.lock"]
        size = sum(os.path.getsize(os.path.join(source, name)) for name in files)
        space = os.statvfs(JOBS_DIR)
        if space.f_bavail * space.f_frsize < size * 2:
            raise JobError("NO_SPACE", "{}에 RPM DB를 백업할 공간이 부족합니다".format(JOBS_DIR))
        os.mkdir(target, 0o755)
        for name in files:
            shutil.copy2(os.path.join(source, name), os.path.join(target, name))
        with open(os.path.join(target, ".dbpath"), "w") as handle:
            handle.write(source)
    finally:
        lock.close()
    durable.flush()


def verify_reboot(before):
    """부팅이 끝났으면 결과를, 아직이면 None을 돌려준다."""
    with open("/proc/uptime") as handle:
        uptime = float(handle.read().split()[0])
    state = subprocess.run(
        ["systemctl", "is-system-running"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, universal_newlines=True, timeout=60).stdout.strip()
    booting = state in ("initializing", "starting")
    if uptime < BOOT_TIMEOUT and (booting or uptime < SETTLE_SECONDS):
        return None
    kernel = os.uname().release
    required, reason = inventory.reboot_required()
    newest = inventory.newest_kernel()
    warnings = []
    if booting:
        warnings.append("부팅이 {}분 넘게 끝나지 않았습니다".format(BOOT_TIMEOUT // 60))
    if newest and newest != kernel:
        warnings.append("최근 설치한 커널({})이 아닌 {}로 부팅했습니다".format(newest, kernel))
    result = dict(changes=[], warnings=warnings, reboot_required=required, reboot_reason=reason)
    if before["default_kernel"] and before["default_kernel"] != kernel:
        return dict(result, success=False, code="KERNEL_MISMATCH",
                    message="예정한 커널 {}이 아닌 {}로 부팅했습니다".format(
                        before["default_kernel"], kernel))
    failed = sorted(failed_units() - set(before["failed_units"]))
    if failed:
        return dict(result, success=False, code="SERVICES_FAILED",
                    message="재부팅했지만 새로 실패한 서비스가 있습니다: " + ", ".join(failed[:20]))
    change = kernel if kernel == before["kernel"] else "{} -> {}".format(before["kernel"], kernel)
    return dict(result, success=True, code=None, message="재부팅 완료. 커널 " + change)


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
        return ["/usr/bin/python", "-B", os.path.join(directory, "helper_yum.py")]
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
        append_event(self.directory, self.seq, state, message)

    def reboot(self):
        """재부팅을 요청한다. 결과는 부팅한 뒤 Agent가 verify_reboot로 확인한다."""
        self.event("PRECHECK", "재부팅 전 상태 확인")
        lock = rpm_lock()  # 끝날 때까지 다른 RPM 작업이 시작되지 못하게 한다.
        try:
            kernel = inventory.default_kernel()
            write_json(self.path("reboot.json"), {
                "boot_id": inventory.boot_id(), "kernel": os.uname().release,
                "default_kernel": kernel, "failed_units": sorted(failed_units()),
                "time": time.time()})
            self.event("REBOOTING", "재부팅 시작. 부팅할 커널: {}".format(kernel or "확인 불가"))
            time.sleep(REBOOT_DELAY)
            result = subprocess.run(
                ["systemctl", "reboot"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, universal_newlines=True, timeout=120)
            if result.returncode != 0:
                os.unlink(self.path("reboot.json"))
                raise JobError("REBOOT_FAILED", "재부팅하지 못했습니다: " + result.stdout.strip())
        finally:
            lock.close()

    def run(self):
        self.event("PRECHECK", "서버 상태 확인과 의존성 계산")
        if glob.glob(os.path.join(JOBS_DIR, "*", "rpmdb")):
            # 새 버전으로 기록됐지만 파일은 비어 있는 패키지가 있을 수 있어, 그대로 패치하면 고쳐지지 않는다.
            raise JobError("RECOVERY_NEEDED", "이전 설치가 도중에 중단된 서버입니다. " + RECOVER)
        try:
            before = package_set()
        except RuntimeError as exc:
            raise JobError("RPM_BROKEN", "rpm 명령이 동작하지 않아 작업할 수 없습니다. "
                                         "서버에서 RPM을 복구하십시오: {}".format(exc))
        units_before = failed_units()
        write_json(self.path("before.json"), sorted(before))
        with open(self.path("output.log"), "a", encoding="utf-8") as log:
            return self._run_helper(before, units_before, log)

    def _run_helper(self, before, units_before, log):
        apply = self.spec["type"] == "patch.apply"
        # 설치 작업에도 점검 조건이 그대로 들어 있으므로 작업 종류로 구분한다.
        test = not apply and bool(self.spec["params"].get("test"))
        sources = [dict(source, url=self.spec["server"] + source["path"])
                   for source in self.spec["params"].get("sources", [])]
        clean_cache([source["id"] for source in sources])
        request = dict(self.spec["params"], sources=sources, test=test)
        process = subprocess.Popen(
            helper_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
            universal_newlines=True, cwd="/", env=dict(os.environ, LC_ALL="C.UTF-8"
                                                       if os.path.isdir("/usr/lib/locale/C.UTF-8")
                                                       or os.path.isdir("/usr/lib/locale/C.utf8")
                                                       else "en_US.UTF-8"))
        done = None
        plan = None
        stage = None
        try:
            process.stdin.write(json.dumps(request) + "\n")
            process.stdin.flush()
            for line in process.stdout:
                message = json.loads(line)
                if message["type"] == "error":
                    code = message["code"]
                    if code == "PKG_MANAGER_ERROR":
                        code = {"INSTALLING": "TRANSACTION_FAILED", "TESTING": "TEST_FAILED"}.get(stage, code)
                    raise JobError(code, message["message"].strip())
                if message["type"] == "plan":
                    plan = self._read_plan(message, before)
                    test = test and bool(plan["install"] or plan["remove"])
                    if apply:
                        self._check_plan(plan)
                        backup_rpmdb(self.path("rpmdb"))
                    elif test:
                        self._check_space(plan)
                    process.stdin.write("go\n" if apply else "test\n" if test else "stop\n")
                    process.stdin.flush()
                elif message["type"] == "stage":
                    stage = message["state"]
                    texts = {"DOWNLOADING": "RPM 다운로드", "INSTALLING": "RPM 설치",
                             "TESTING": "설치 시험(파일 충돌, 의존성, 디스크 공간). 설치하지 않음"}
                    self.event("VERIFYING" if stage == "TESTING" else stage, texts[stage])
                elif message["type"] == "done":
                    done = message
        finally:
            try:
                process.stdin.close()
            except OSError:
                pass
            process.wait()
        if plan is None or ((apply or test) and done is None):
            raise JobError("HELPER_CRASHED",
                           "패키지 관리자가 비정상 종료했습니다(종료 코드 {})".format(process.returncode))
        if not apply:
            count = len(plan["changes"])
            message = "변경될 패키지 {}개".format(count) if count else "변경할 패키지가 없습니다"
            return dict(success=True, code=None, changes=plan["changes"],
                        message=message + (", 설치 시험 통과" if test else ""), tested=test,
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
        self._check_space(plan)

    @staticmethod
    def _check_space(plan):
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
            if spec_type == REBOOT:
                job.reboot()
                return 0
            result = job.run()
        except JobError as exc:
            result = failure(directory, exc.code, str(exc))
        except Exception:  # 어떤 오류든 결과를 남겨야 이력이 끝난다.
            result = failure(directory, "INTERNAL_ERROR", traceback.format_exc()[-3000:])
        write_json(os.path.join(directory, "result.json"), result)
        log.result(spec_type, result)
        shutil.rmtree(os.path.join(directory, "rpmdb"), ignore_errors=True)
    return 0
