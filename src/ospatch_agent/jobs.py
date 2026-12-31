"""작업 접수와 결과 보고. 진행 상태는 작업 디렉터리의 파일로만 판단해 재시작에 안전하다."""
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time

from . import inventory, logs, runner
from .transport import ApiError

REPORT_INTERVAL = 2
LOG_CHUNK = 256 * 1024
LOG_LIMIT = 4 * 1024 * 1024
KEEP_DAYS = 90
TYPES = ("patch.plan", "patch.apply", runner.REBOOT)
# 재부팅을 요청한 뒤 이 시간이 지나도 그대로면 실패로 본다.
REBOOT_START_TIMEOUT = 600

log = logging.getLogger("ospatch-agent")


def unit_name(job_id):
    return "ospatch-job-{}.service".format(job_id)


def _path(job_id, name=""):
    return os.path.join(runner.JOBS_DIR, job_id, name)


def _exists(job_id, name):
    return os.path.exists(_path(job_id, name))


def accept(spec, server):
    """작업을 디스크에 저장하고 별도 unit으로 시작한다."""
    job_id = spec["id"]
    # 경로와 unit 이름에 쓰이므로 형식을 직접 확인한다.
    if not re.match(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$", job_id):
        raise ValueError("잘못된 작업 ID")
    os.makedirs(runner.JOBS_DIR, mode=0o700, exist_ok=True)
    if not _exists(job_id, "spec.json"):
        os.makedirs(_path(job_id), mode=0o700, exist_ok=True)
        runner.write_json(_path(job_id, "spec.json"), dict(spec, server=server))
    if _is_accepted(job_id):
        return
    if spec["type"] not in TYPES:
        _fail(job_id, "UNSUPPORTED_JOB", "이 Agent가 지원하지 않는 작업입니다: " + str(spec["type"]))
        return
    log.info("작업 시작: %s %s", spec["type"], job_id)
    result = subprocess.run(
        ["systemd-run", "--unit=" + unit_name(job_id), "--description=OS Patch job " + job_id,
         "/usr/bin/ospatch-agent", "run-job", job_id],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        universal_newlines=True, timeout=60)
    if result.returncode != 0 and not _unit_running(job_id):
        _fail(job_id, "START_FAILED", "작업 프로세스를 시작하지 못했습니다: " + result.stdout.strip())
        return
    # 실행기가 뜨기 전에도 접수된 작업으로 보고해 Server가 다시 전달하지 않게 한다.
    runner.write_json(_path(job_id, "accepted"), {"time": time.time()})


def _is_accepted(job_id):
    return any(_exists(job_id, name) for name in ("accepted", "started", "result.json"))


def _fail(job_id, code, message):
    """실행기가 남기지 못한 실패 결과를 대신 남긴다."""
    result = runner.failure(_path(job_id), code, message)
    runner.write_json(_path(job_id, "result.json"), result)
    log.error("작업 실패(%s): %s", code, job_id)
    with logs.JobLog(job_id) as job_log:
        job_log.result(None, result)


def _unit_running(job_id):
    result = subprocess.run(
        ["systemctl", "show", "-p", "ActiveState", unit_name(job_id)],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        universal_newlines=True, timeout=60)
    if result.returncode != 0:
        # systemd 자신이 업데이트되어 다시 실행되는 동안에는 답하지 못한다. 중단으로 단정하지 않고 다음에 다시 묻는다.
        return True
    return result.stdout.strip() in ("ActiveState=active", "ActiveState=activating",
                                     "ActiveState=deactivating", "ActiveState=reloading")


def unfinished():
    """Server가 결과를 받았다고 확인하지 않은 작업."""
    try:
        names = os.listdir(runner.JOBS_DIR)
    except FileNotFoundError:
        return []
    return sorted(name for name in names
                  if _is_accepted(name) and not _exists(name, "reported"))


def check_interrupted(job_id):
    """실행기가 결과 없이 사라졌으면(강제 종료, 전원 차단) 실제 변경 내역으로 결과를 만든다."""
    if _exists(job_id, "result.json") or _unit_running(job_id):
        return
    if _exists(job_id, "reboot.json"):
        _check_reboot(job_id)
        return
    # unit이 끝나기 직전에 결과를 썼을 수 있으므로 다시 확인한다.
    if not _exists(job_id, "result.json"):
        _fail(job_id, "INTERRUPTED", "작업이 도중에 중단되었습니다. "
              + (runner.RECOVER if _exists(job_id, "rpmdb") else "설치를 시작하기 전이라 바뀐 것이 없습니다"))


def _check_reboot(job_id):
    before = runner.read_json(_path(job_id, "reboot.json"))
    if before["boot_id"] == inventory.boot_id():
        if time.time() - before["time"] > REBOOT_START_TIMEOUT:
            _fail(job_id, "REBOOT_NOT_STARTED", "재부팅을 요청했지만 서버가 재부팅되지 않았습니다")
        return
    result = runner.verify_reboot(before)
    if result is None:
        return
    seq = max([event["seq"] for event in _read_events(job_id, 0)] or [0]) + 1
    runner.append_event(_path(job_id), seq, "VERIFYING", "부팅 완료, 상태 확인")
    runner.write_json(_path(job_id, "result.json"), result)
    log.info("재부팅 확인: %s", result["message"])
    with logs.JobLog(job_id) as job_log:
        job_log.result(runner.REBOOT, result)


def _read_events(job_id, after):
    try:
        with open(_path(job_id, "events.jsonl"), encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except FileNotFoundError:
        return []
    events = []
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue  # 전원 차단으로 잘린 마지막 줄
        if event["seq"] > after:
            events.append(event)
    return events


def _read_log(job_id, offset):
    try:
        with open(_path(job_id, "output.log"), "rb") as handle:
            handle.seek(offset)
            data = handle.read(min(LOG_CHUNK, max(0, LOG_LIMIT - offset)))
    except FileNotFoundError:
        return None
    if not data:
        return None
    if len(data) == LOG_CHUNK and b"\n" in data:
        # 여러 바이트 문자가 잘리지 않도록 줄 단위로 나눈다.
        data = data[:data.rindex(b"\n") + 1]
    return {"offset": offset, "length": len(data),
            "data": data.decode("utf-8", "replace").replace("\x00", "")}


class Reporter(threading.Thread):
    """long-poll과 별개로 진행 상황을 바로 보고한다."""

    def __init__(self, client):
        super().__init__(daemon=True)
        self.client = client
        self.sent = {}
        self.wake = threading.Event()

    def run(self):
        delay = REPORT_INTERVAL
        while True:
            self.wake.wait(delay)
            self.wake.clear()
            try:
                pending = unfinished()
                for job_id in pending:
                    self.report(job_id)
                delay = REPORT_INTERVAL if pending else 60
            except Exception as exc:  # 이 스레드가 죽으면 이력이 끊기므로 계속 시도한다.
                delay = min(300, max(5, delay * 2))
                log.warning("작업 보고 실패: %s (%d초 후 재시도)", exc, delay)

    def report(self, job_id):
        check_interrupted(job_id)
        finished = _exists(job_id, "result.json")
        seq, offset = self.sent.get(job_id, (0, 0))
        while True:
            events = _read_events(job_id, seq)
            chunk = _read_log(job_id, offset)
            if not events and not chunk:
                break
            response = self._send(job_id, {"events": events[:1000], "log": chunk})
            if response is None:
                return
            seq = events[:1000][-1]["seq"] if events else seq
            offset = response["log_offset"] if chunk else offset
            self.sent[job_id] = (seq, offset)
        if finished:
            result = runner.read_json(_path(job_id, "result.json"))
            if self._send(job_id, {"result": result}) is not None:
                self._mark_reported(job_id)
                log.info("작업 결과 보고 완료: %s", job_id)

    def _send(self, job_id, body):
        try:
            return self.client.call("PUT", "/agent/v1/jobs/{}/report".format(job_id), body, 60)
        except ApiError as exc:
            if exc.status in (404, 422):
                # 다시 보내도 받아들여지지 않는다. 기록은 이 서버에 남긴다.
                log.error("Server가 작업 보고를 거부했습니다: %s %s", job_id, exc)
                self._mark_reported(job_id)
                return None
            raise

    def _mark_reported(self, job_id):
        self.sent.pop(job_id, None)
        runner.write_json(_path(job_id, "reported"), {"time": time.time()})


def cleanup():
    """보고가 끝난 오래된 작업 기록만 지운다."""
    try:
        names = os.listdir(runner.JOBS_DIR)
    except FileNotFoundError:
        return
    limit = time.time() - KEEP_DAYS * 86400
    for name in names:
        marker = _path(name, "reported")
        if os.path.exists(marker) and os.stat(marker).st_mtime < limit:
            shutil.rmtree(_path(name))
