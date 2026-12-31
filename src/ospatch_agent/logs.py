"""대상 서버에 남기는 로그 파일.

agent.log  Agent의 시작과 중지, 접속 상태, 작업 접수와 보고
job.log    패치 작업의 진행 단계, 실제로 바뀐 패키지, 결과

작업은 별도 프로세스라서 파일을 나눈다. 두 프로세스가 한 파일을 교체하면 기록을 잃을 수 있다.
"""
import logging
import logging.handlers
import os
import sys

LOG_DIR = "/var/log/ospatch"
MAX_BYTES = 10 * 1024 * 1024
BACKUP_COUNT = 5
TYPES = {"patch.plan": "미리 보기", "patch.apply": "설치", "host.reboot": "재부팅"}
ACTIONS = {"install": "새로 설치", "upgrade": "업데이트", "downgrade": "다운그레이드", "remove": "제거"}


def _file_handler(name):
    """로그를 쓸 수 없어도 패치 기능은 동작해야 하므로 실패하면 None을 돌려준다."""
    try:
        os.makedirs(LOG_DIR, mode=0o700, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            os.path.join(LOG_DIR, name), maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT,
            encoding="utf-8")
    except OSError as exc:
        print("로그 파일을 열 수 없습니다: {}".format(exc), file=sys.stderr)
        return None
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    return handler


def setup_agent():
    """파일과 표준 오류(journald)에 함께 남긴다."""
    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    handlers = [console, _file_handler("agent.log")]
    logging.basicConfig(level=logging.INFO, handlers=[h for h in handlers if h])


class JobLog:
    """작업 하나의 기록. 한 서버에서 작업은 하나씩만 실행된다."""

    def __init__(self, job_id):
        self.job_id = job_id
        self.handler = _file_handler("job.log")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self.handler:
            self.handler.close()

    def write(self, message, level=logging.INFO):
        if self.handler:
            text = "[{}] {}".format(self.job_id[:8], message)
            self.handler.handle(logging.LogRecord("job", level, "", 0, text, None, None))

    def start(self, spec):
        params = spec["params"]
        if spec["type"] == "host.reboot":
            self.write("시작: 재부팅, 작업 ID {}".format(spec["id"]))
            return
        repos = params.get("snapshots", []) + params.get("repos", [])
        self.write("시작: {}, 작업 ID {}, 방식 {}, 패키지 {}, 제외 {}, repo {}".format(
            TYPES.get(spec["type"], spec["type"]), spec["id"], params.get("mode", "-"),
            " ".join(params.get("packages", [])) or "-", " ".join(params.get("exclude", [])) or "-",
            " ".join(repos) or "서버에서 활성화된 전체"))

    def result(self, spec_type, result):
        # 미리 보기의 목록은 예정일 뿐이므로 실제로 바뀐 것만 남긴다.
        if spec_type != "patch.plan":
            for change in result["changes"]:
                self.write("{}: {}.{} {} -> {}".format(
                    ACTIONS[change["action"]], change["name"], change["arch"],
                    change["old_evr"] or "없음", change["new_evr"] or "없음"))
        for warning in result.get("warnings", []):
            self.write("주의: " + warning, logging.WARNING)
        if result.get("reboot_required"):
            self.write("재부팅 필요: {}".format(result.get("reboot_reason") or "-"), logging.WARNING)
        if result["success"]:
            self.write("성공: " + result["message"])
        else:
            self.write("실패({}): {}".format(result["code"], result["message"]), logging.ERROR)
