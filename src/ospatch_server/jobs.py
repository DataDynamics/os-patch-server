"""패치 작업의 생성, 전달, 상태 변경, 이력 규칙."""
import json
import uuid
from datetime import datetime, timedelta, timezone
from sqlite3 import Connection

from . import snapshots
from .service import APPROVED, ServiceError, audit, authenticate, timestamp

PLAN = "patch.plan"
APPLY = "patch.apply"
REBOOT = "host.reboot"
# 뒤로 가는 상태 변경을 막기 위한 순서. 늦게 도착한 이벤트는 기록만 한다.
PROGRESS = ("PENDING", "DISPATCHED", "PRECHECK", "DOWNLOADING", "INSTALLING", "REBOOTING",
            "VERIFYING")
FINAL = ("SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED")
FINAL_SQL = "('SUCCEEDED', 'FAILED', 'CANCELLED', 'EXPIRED')"
MIN_AGENT_VERSION = (0, 2, 0)
# 이전 Agent는 스냅샷 조건을 모르고 서버의 repo를 사용하므로 작업을 만들지 않는다.
SNAPSHOT_AGENT_VERSION = (0, 3, 0)
REBOOT_AGENT_VERSION = (0, 4, 0)
# 이전 Agent는 정밀 점검 요청을 무시하고 목록만 계산한다.
TEST_AGENT_VERSION = (0, 5, 0)
REBOOT_DISABLED = ("재부팅이 비활성화되어 있습니다. Patch Server의 config.yaml에서 reboot.enabled를"
                   " 확인하십시오")


def _event(db: Connection, job_id: str, state: str, message: str) -> None:
    db.execute(
        "INSERT INTO job_events (job_id, state, message, received_at) VALUES (?, ?, ?, ?)",
        (job_id, state, message, timestamp()))


def _finish(db: Connection, job_id: str, state: str, code: str | None, message: str,
            result: dict | None = None) -> None:
    db.execute(
        "UPDATE jobs SET state = ?, failure_code = ?, message = ?, result = ?, finished_at = ?"
        " WHERE id = ?",
        (state, code, message, json.dumps(result, ensure_ascii=False) if result else None,
         timestamp(), job_id))
    _event(db, job_id, state, message)


def _get(db: Connection, job_id: str) -> dict:
    row = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise ServiceError(404, "작업을 찾을 수 없습니다")
    return dict(row)


def active_job(db: Connection, host_id: str) -> dict | None:
    row = db.execute(
        f"SELECT * FROM jobs WHERE host_id = ? AND state NOT IN {FINAL_SQL}", (host_id,)).fetchone()
    return dict(row) if row else None


def _at_least(agent_version: str, minimum: tuple) -> bool:
    try:
        return tuple(int(part) for part in agent_version.split(".")) >= minimum
    except ValueError:
        return False


def require_agent(host, minimum: tuple) -> None:
    if not _at_least(host["agent_version"], minimum):
        raise ServiceError(409, f"Agent {host['agent_version']}은 이 작업을 지원하지 않습니다. "
                                f"Agent를 {'.'.join(map(str, minimum))} 이상으로 업데이트하십시오")


def _create(db: Connection, host_id: str, kind: str, params: dict, actor: str, ip: str | None,
            expire_minutes: int, plan_job_id: str | None = None,
            campaign_id: str | None = None) -> str:
    host = db.execute("SELECT * FROM hosts WHERE id = ?", (host_id,)).fetchone()
    if host is None:
        raise ServiceError(404, "서버를 찾을 수 없습니다")
    if host["status"] != APPROVED:
        raise ServiceError(409, "승인된 서버에서만 작업할 수 있습니다")
    minimum = MIN_AGENT_VERSION
    if kind == REBOOT:
        minimum = REBOOT_AGENT_VERSION
    elif kind == PLAN and params.get("test"):
        minimum = TEST_AGENT_VERSION
    elif params.get("snapshots") or params["mode"] == "install":
        minimum = SNAPSHOT_AGENT_VERSION
    require_agent(host, minimum)
    params = {**params, "sources": snapshots.sources(db, params.get("snapshots", []), dict(host))}
    if active_job(db, host_id):
        raise ServiceError(409, "이 서버에서 진행 중인 작업이 있습니다")
    job_id = str(uuid.uuid4())
    expires = datetime.now(timezone.utc) + timedelta(minutes=expire_minutes)
    db.execute(
        "INSERT INTO jobs (id, host_id, type, state, params, plan_job_id, hostname, os_id,"
        " os_version, requested_by, created_at, expires_at, campaign_id)"
        " VALUES (?, ?, ?, 'PENDING', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (job_id, host_id, kind, json.dumps(params, ensure_ascii=False), plan_job_id,
         host["hostname"], host["os_id"], host["os_version"], actor, timestamp(),
         timestamp(expires), campaign_id))
    _event(db, job_id, "PENDING", f"작업 생성: {actor}")
    audit(db, actor, f"job.{kind}", job_id, ip, hostname=host["hostname"], status="PENDING")
    return job_id


def create_plan(db: Connection, host_id: str, params: dict, actor: str, ip: str | None,
                expire_minutes: int, campaign_id: str | None = None) -> str:
    return _create(db, host_id, PLAN, params, actor, ip, expire_minutes, None, campaign_id)


def require_reboot(enabled: bool) -> None:
    if not enabled:
        raise ServiceError(403, REBOOT_DISABLED)


def create_reboot(db: Connection, host_id: str, actor: str, ip: str | None, expire_minutes: int,
                  campaign_id: str | None = None, *, reboot_enabled: bool = False) -> str:
    require_reboot(reboot_enabled)
    return _create(db, host_id, REBOOT, {}, actor, ip, expire_minutes, None, campaign_id)


def create_apply(db: Connection, plan_id: str, actor: str, ip: str | None,
                 expire_minutes: int, campaign_id: str | None = None) -> tuple[str, str]:
    plan = _get(db, plan_id)
    if plan["type"] != PLAN or plan["state"] != "SUCCEEDED":
        raise ServiceError(409, "완료된 미리 보기 작업만 설치할 수 있습니다")
    if plan["campaign_id"] != campaign_id:
        raise ServiceError(409, "일괄 배포의 미리 보기는 그 배포에서만 설치할 수 있습니다")
    result = json.loads(plan["result"])
    if not result["change_count"]:
        raise ServiceError(409, "변경할 패키지가 없습니다")
    # 검토한 내용 그대로 설치하도록 조건과 해시를 함께 넘긴다. Agent가 다시 계산해 비교한다.
    params = {**json.loads(plan["params"]), "plan_sha256": result["plan_sha256"]}
    job_id = _create(db, plan["host_id"], APPLY, params, actor, ip, expire_minutes, plan_id,
                     campaign_id)
    return job_id, plan["host_id"]


def withdraw(db: Connection, job_id: str, message: str) -> None:
    """아직 전달하지 않은 작업을 취소한다."""
    if _get(db, job_id)["state"] != "PENDING":
        raise ServiceError(409, "이미 서버에 전달한 작업입니다")
    _finish(db, job_id, "CANCELLED", None, message)


def settle_restored(db: Connection, job_id: str) -> None:
    """DB를 복구할 때 끝나지 않은 작업을 정리한다. 어떤 작업도 다시 전달되지 않게 한다."""
    if _get(db, job_id)["state"] == "PENDING":
        _finish(db, job_id, "CANCELLED", None, "DB를 복구하면서 취소했습니다")
    elif db.execute("SELECT 1 FROM job_events WHERE job_id = ? AND agent_seq IS NOT NULL",
                    (job_id,)).fetchone():
        # 이미 시작한 작업은 Server와 관계없이 계속되므로 나중에 올 결과를 받을 수 있게 둔다.
        db.execute("UPDATE jobs SET state = 'UNKNOWN' WHERE id = ?", (job_id,))
        _event(db, job_id, "UNKNOWN", "DB를 복구해 결과를 확인하지 못했습니다")
    else:
        _finish(db, job_id, "FAILED", "SERVER_RESTORED",
                "DB를 복구해 결과를 알 수 없습니다. 대상 서버의 /var/lib/ospatch/jobs/를 확인하십시오")


def cancel(db: Connection, job_id: str, actor: str, ip: str | None) -> None:
    job = _get(db, job_id)
    if job["state"] == "PENDING":
        _finish(db, job_id, "CANCELLED", None, f"취소: {actor}")
    elif job["state"] == "UNKNOWN":
        # 폐기했거나 돌아오지 않는 서버의 작업을 관리자가 끝낸다.
        _finish(db, job_id, "FAILED", "CLOSED_BY_ADMIN", f"결과를 확인하지 못한 채 종료: {actor}")
    else:
        raise ServiceError(409, "이미 서버에 전달되었거나 끝난 작업은 취소할 수 없습니다")
    audit(db, actor, "job.cancel", job_id, ip, hostname=job["hostname"], status=_get(db, job_id)["state"])


def needs_dispatch(job: dict | None, active_jobs: list[str] | None, first: bool) -> bool:
    """쓰기 잠금 없이 판단하는 사전 조건. 최종 판단은 dispatch가 한다."""
    if job is None or active_jobs is None or job["id"] in active_jobs:
        return False
    return job["state"] in ("PENDING", "DISPATCHED", "UNKNOWN") or first


def dispatch(db: Connection, host_id: str, active_jobs: list[str], first: bool, *,
             reboot_enabled: bool = False) -> dict | None:
    """Agent에 줄 작업을 정한다.

    응답이 유실될 수 있으므로 Agent가 보고한 적 없는 작업은 다시 전달한다.
    first는 요청을 받은 직후인지를 뜻한다. 오래 대기한 요청의 active_jobs는 낡은 정보다.
    """
    job = active_job(db, host_id)
    if job is None or job["id"] in active_jobs:
        return None
    reported = db.execute(
        "SELECT 1 FROM job_events WHERE job_id = ? AND agent_seq IS NOT NULL", (job["id"],)
    ).fetchone()
    if reported:
        if first:
            _finish(db, job["id"], "FAILED", "AGENT_LOST_JOB",
                    "Agent에 진행 중인 기록이 없습니다. Agent를 재설치했거나 Server의 DB를 복구한"
                    " 경우이니 서버 상태를 확인하십시오")
        return None
    if timestamp() > job["expires_at"]:
        _finish(db, job["id"], "EXPIRED", None, "시작 기한이 지났습니다")
        return None
    if job["type"] == REBOOT and not reboot_enabled:
        # 허용하던 때에 전달했지만 Agent가 받지 못한 작업이다. 다시 전달하지 않는다.
        # 낡은 active_jobs로는 Agent가 받았는지 알 수 없으므로 다음 요청에서 판단한다.
        if first or job["state"] == "PENDING":
            _finish(db, job["id"], "CANCELLED", None, REBOOT_DISABLED)
            db.execute("UPDATE campaign_hosts SET reboot_job_id = NULL WHERE reboot_job_id = ?",
                       (job["id"],))
        return None
    if job["state"] != "DISPATCHED":
        db.execute("UPDATE jobs SET state = 'DISPATCHED', dispatched_at = ? WHERE id = ?",
                   (timestamp(), job["id"]))
        _event(db, job["id"], "DISPATCHED", "Agent에 전달")
    return {"id": job["id"], "type": job["type"], "params": json.loads(job["params"])}


def report(db: Connection, token: str, job_id: str, req: dict) -> dict:
    """Agent의 이벤트, 로그, 결과를 저장한다. 같은 내용을 여러 번 보내도 결과가 같다."""
    host = authenticate(db, token)
    job = _get(db, job_id)
    if job["host_id"] != host["id"]:
        raise ServiceError(404, "작업을 찾을 수 없습니다")
    state = job["state"]
    for event in req["events"]:
        added = db.execute(
            "INSERT OR IGNORE INTO job_events (job_id, agent_seq, state, message, agent_time,"
            " received_at) VALUES (?, ?, ?, ?, ?, ?)",
            (job_id, event["seq"], event["state"], event["message"], event["time"], timestamp()),
        ).rowcount
        if added and state not in FINAL and (
                state == "UNKNOWN" or PROGRESS.index(event["state"]) > PROGRESS.index(state)):
            state = event["state"]
            db.execute("UPDATE jobs SET state = ? WHERE id = ?", (state, job_id))

    log = req["log"]
    if log and log["length"]:
        db.execute("INSERT OR IGNORE INTO job_logs (job_id, offset, end_offset, data)"
                   " VALUES (?, ?, ?, ?)",
                   (job_id, log["offset"], log["offset"] + log["length"], log["data"]))

    result = req["result"]
    if result and state not in FINAL:
        db.executemany(
            "INSERT OR IGNORE INTO job_package_changes"
            " (job_id, action, name, arch, old_evr, new_evr, repo) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(job_id, c["action"], c["name"], c["arch"], c["old_evr"], c["new_evr"], c["repo"])
             for c in result["changes"]])
        summary = {key: value for key, value in result.items()
                   if key not in ("success", "code", "message", "changes")}
        summary["change_count"] = len(result["changes"])
        _finish(db, job_id, "SUCCEEDED" if result["success"] else "FAILED",
                result["code"], result["message"], summary)
        if job["type"] in (APPLY, REBOOT):
            db.execute("UPDATE hosts SET inventory_requested_at = ? WHERE id = ?",
                       (timestamp(), host["id"]))
    offset = db.execute("SELECT coalesce(max(end_offset), 0) FROM job_logs WHERE job_id = ?",
                        (job_id,)).fetchone()[0]
    return {"log_offset": offset}


def sweep(db: Connection, last_seen: dict[str, str], unknown_after_seconds: int) -> None:
    """만료된 대기 작업을 끝내고, 연락이 끊긴 서버의 작업을 UNKNOWN으로 바꾼다."""
    now = datetime.now(timezone.utc)
    limit = timestamp(now - timedelta(seconds=unknown_after_seconds))
    rows = db.execute(
        "SELECT j.*, h.last_seen_at FROM jobs j JOIN hosts h ON h.id = j.host_id"
        f" WHERE j.state NOT IN {FINAL_SQL} AND j.state != 'UNKNOWN'").fetchall()
    for job in rows:
        if job["state"] == "PENDING":
            if timestamp(now) > job["expires_at"]:
                _finish(db, job["id"], "EXPIRED", None, "시작 기한이 지났습니다")
            continue
        seen = max(last_seen.get(job["host_id"], ""), job["last_seen_at"] or "", job["dispatched_at"])
        if seen < limit:
            db.execute("UPDATE jobs SET state = 'UNKNOWN' WHERE id = ?", (job["id"],))
            _event(db, job["id"], "UNKNOWN", "Agent와 연락이 끊겨 결과를 알 수 없습니다")


def _view(row) -> dict:
    job = dict(row)
    job["params"] = json.loads(job["params"])
    job["result"] = json.loads(job["result"]) if job["result"] else None
    return job


def list_jobs(db: Connection, host_id: str | None, limit: int) -> list[dict]:
    return [_view(row) for row in db.execute(
        "SELECT * FROM jobs WHERE (:id IS NULL OR host_id = :id)"
        " ORDER BY created_at DESC, id LIMIT :limit", {"id": host_id, "limit": limit})]


def job_detail(db: Connection, job_id: str) -> dict:
    job = _view(_get(db, job_id))
    job["events"] = [dict(row) for row in db.execute(
        "SELECT state, message, agent_time, received_at FROM job_events WHERE job_id = ? ORDER BY id",
        (job_id,))]
    job["changes"] = [dict(row) for row in db.execute(
        "SELECT action, name, arch, old_evr, new_evr, repo FROM job_package_changes"
        " WHERE job_id = ? ORDER BY name, arch, old_evr", (job_id,))]
    return job


def job_log(db: Connection, job_id: str) -> str:
    _get(db, job_id)
    return "".join(row[0] for row in db.execute(
        "SELECT data FROM job_logs WHERE job_id = ? ORDER BY offset", (job_id,)))
