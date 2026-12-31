import argparse
import configparser
import fcntl
import logging
import os
import random
import signal
import subprocess
import sys
import time
from urllib.parse import urlsplit

from . import __version__, inventory, jobs, logs, runner
from .transport import ApiError, Client

CONFIG_DIR = "/etc/ospatch"
CONFIG_FILE = os.path.join(CONFIG_DIR, "agent.conf")
TOKEN_FILE = os.path.join(CONFIG_DIR, "token")
MAX_BACKOFF = 300
LOCK_FILE = "/var/lib/ospatch/agent.lock"

log = logging.getLogger("ospatch-agent")


def write_file(path, content, mode):
    temp = path + ".tmp"
    try:
        os.unlink(temp)
    except FileNotFoundError:
        pass
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "w") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    os.rename(temp, path)


def enroll(server):
    parts = urlsplit(server)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        print("--server는 http://주소:포트 형식이어야 합니다", file=sys.stderr)
        return 2
    os.makedirs(CONFIG_DIR, mode=0o755, exist_ok=True)
    # 서버가 토큰을 발급한 뒤 저장에 실패하지 않도록 쓰기 가능 여부를 먼저 확인한다.
    write_file(CONFIG_FILE, "[agent]\nserver = {}\n".format(server.rstrip("/")), 0o644)
    body = dict(inventory.identity(), machine_id=inventory.machine_id())
    result = Client(server).call("POST", "/agent/v1/enroll", body)
    write_file(TOKEN_FILE, result["token"] + "\n", 0o600)
    print("등록 완료: host_id={}, 상태={}".format(result["host_id"], result["status"]))
    if result["status"] == "pending":
        print("관리자가 TUI에서 승인하면 인벤토리 수집을 시작합니다.")
    return 0


def load():
    parser = configparser.RawConfigParser()
    try:
        with open(CONFIG_FILE, encoding="utf-8") as handle:
            parser.read_file(handle)
        with open(TOKEN_FILE, encoding="utf-8") as handle:
            token = handle.read().strip()
        return Client(parser.get("agent", "server"), token)
    except (OSError, configparser.Error) as exc:
        raise RuntimeError(
            "등록 정보를 읽을 수 없습니다({}). 'ospatch-agent enroll'을 먼저 실행하십시오".format(exc))


def stop(signum, frame):
    raise SystemExit(0)


def serve():
    """run을 실행하고, 끝나는 이유를 로그에 남긴다."""
    logs.setup_agent()
    signal.signal(signal.SIGTERM, stop)
    try:
        return run()
    except (SystemExit, KeyboardInterrupt):
        log.info("중지")
        return 0
    except (ApiError, OSError, RuntimeError) as exc:
        log.error("시작하거나 실행하지 못했습니다: %s", exc)
    except Exception:
        log.exception("예기치 못한 오류로 종료합니다")
    return 1


def run():
    client = load()
    os.makedirs(os.path.dirname(LOCK_FILE), mode=0o700, exist_ok=True)
    lock = open(LOCK_FILE, "w")  # 프로세스가 끝날 때까지 열어 둔다.
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise RuntimeError("Agent가 이미 실행 중입니다")
    machine_id = inventory.machine_id()
    jobs.cleanup()
    reporter = jobs.Reporter(load())
    reporter.start()
    last_inventory = None
    last_status = None
    http_timeout = 90
    failures = 0
    log.info("시작: 버전 %s, 서버 %s", __version__, client.server)
    while True:
        try:
            state = client.call(
                "POST", "/agent/v1/poll",
                {"machine_id": machine_id, "agent_version": __version__,
                 "active_jobs": jobs.unfinished()}, http_timeout)
            http_timeout = state["poll_timeout_seconds"] + 30
            if state["status"] != last_status:
                last_status = state["status"]
                log.info("서버 상태: %s", last_status)
            if state.get("job"):
                jobs.accept(state["job"], client.server)
                reporter.wake.set()
            due = (last_inventory is None
                   or time.monotonic() - last_inventory >= state["inventory_interval_seconds"])
            if last_status == "approved" and (due or state["collect_inventory"]):
                data = inventory.collect()
                client.call("PUT", "/agent/v1/inventory", data, 120)
                last_inventory = time.monotonic()
                log.info("인벤토리 전송 완료: 패키지 %d개", len(data["packages"]))
            if failures:
                log.info("Server 연결 복구")
            failures = 0
        except (ApiError, OSError, ValueError, KeyError, RuntimeError,
                subprocess.SubprocessError) as exc:
            failures += 1
            # 서버 재시작 직후 모든 Agent가 동시에 접속하지 않도록 무작위로 분산한다.
            delay = random.uniform(0.5, 1) * min(MAX_BACKOFF, 2 ** min(failures, 10))
            log.warning("%s (%.0f초 후 재시도)", exc, delay)
            time.sleep(delay)


def main():
    parser = argparse.ArgumentParser(prog="ospatch-agent")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command")
    commands.required = True
    enroll_parser = commands.add_parser("enroll", help="Patch Server에 등록")
    enroll_parser.add_argument("--server", required=True, help="예: http://10.0.0.10:11111")
    commands.add_parser("run", help="서비스 실행 (systemd가 사용)")
    job_parser = commands.add_parser("run-job", help="작업 하나를 실행 (Agent가 사용)")
    job_parser.add_argument("job_id")
    args = parser.parse_args()
    if os.geteuid() != 0:
        print("root 권한이 필요합니다. sudo로 실행하십시오.", file=sys.stderr)
        return 1
    try:
        if args.command == "enroll":
            return enroll(args.server)
        if args.command == "run-job":
            return runner.run_job(args.job_id)
        return serve()
    except (ApiError, OSError, RuntimeError) as exc:
        print("오류: {}".format(exc), file=sys.stderr)
        return 1
