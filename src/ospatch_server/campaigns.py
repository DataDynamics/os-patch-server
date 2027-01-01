"""일괄 배포. 미리 보기, 승인, 카나리, 단계 진행, 자동 중단 규칙."""
import json
import logging
import uuid
from sqlite3 import Connection

from . import jobs, snapshots
from .service import APPROVED, ServiceError, audit, get_host, timestamp

FINAL = ("COMPLETED", "CANCELLED")
FINAL_SQL = "('COMPLETED', 'CANCELLED')"
# 미리 보기는 서버를 바꾸지 않으므로 Patch Server의 부하만 고려한다.
PLAN_PARALLEL = 20
SYSTEM = "system"
JOB_COLUMNS = ("plan_job_id", "apply_job_id", "reboot_job_id")
# 더 진행할 것이 없는 서버 상태와, 자동 중단 기준에서 실패로 세는 상태
DONE = (*jobs.FINAL, "REBOOT_FAILED")
FAILURES = ("FAILED", "UNKNOWN", "REBOOT_FAILED")
log = logging.getLogger("ospatch")


def _get(db: Connection, campaign_id: str) -> dict:
    row = db.execute("SELECT * FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
    if row is None:
        raise ServiceError(404, "일괄 배포를 찾을 수 없습니다")
    campaign = dict(row)
    campaign["params"] = json.loads(campaign["params"])
    return campaign


def _member_state(row: dict) -> str:
    """설치 작업이 있으면 그 상태, 없으면 설치 전 단계를 돌려준다."""
    if row["excluded_reason"] is not None:
        return "EXCLUDED"
    if row["apply_state"]:
        return _reboot_state(row) if row["apply_state"] == "SUCCEEDED" else row["apply_state"]
    if row["plan_state"] is None:
        return "PLAN_WAIT"
    if row["plan_state"] not in jobs.FINAL:
        return "PLANNING"
    if row["plan_state"] != "SUCCEEDED":
        return "PLAN_FAILED"
    return "READY" if json.loads(row["plan_result"])["change_count"] else "NO_CHANGE"


def _reboot_state(row: dict) -> str:
    """설치에 성공한 서버의 상태. 재부팅까지 끝나야 성공으로 본다."""
    state = row["reboot_state"]
    if state is None:
        required = json.loads(row["apply_result"]).get("reboot_required")
        needed = row["reboot"] == "always" or (row["reboot"] == "if_required" and required)
        return "REBOOT_WAIT" if needed else "SUCCEEDED"
    if state in ("SUCCEEDED", "UNKNOWN"):
        return state
    return "REBOOT_FAILED" if state in jobs.FINAL else "REBOOTING"


def _members(db: Connection, campaign_id: str) -> list[dict]:
    members = [dict(row) for row in db.execute(
        "SELECT c.*, h.hostname, h.os_id, h.os_version, g.reboot,"
        " p.state AS plan_state, p.result AS plan_result, p.message AS plan_message,"
        " a.state AS apply_state, a.result AS apply_result, a.message AS apply_message,"
        " r.state AS reboot_state, r.message AS reboot_message"
        " FROM campaign_hosts c JOIN hosts h ON h.id = c.host_id"
        " JOIN campaigns g ON g.id = c.campaign_id LEFT JOIN jobs r ON r.id = c.reboot_job_id"
        " LEFT JOIN jobs p ON p.id = c.plan_job_id LEFT JOIN jobs a ON a.id = c.apply_job_id"
        " WHERE c.campaign_id = ? ORDER BY c.canary DESC, c.position", (campaign_id,))]
    for member in members:
        member["state"] = _member_state(member)
    return members


def _set_member(db: Connection, member: dict, column: str, value) -> None:
    db.execute(f"UPDATE campaign_hosts SET {column} = ? WHERE campaign_id = ? AND host_id = ?",
               (value, member["campaign_id"], member["host_id"]))


def _set_state(db: Connection, campaign: dict, state: str, message: str, actor: str,
               ip: str | None = None) -> None:
    db.execute("UPDATE campaigns SET state = ?, message = ?, finished_at = ? WHERE id = ?",
               (state, message, timestamp() if state in FINAL else None, campaign["id"]))
    audit(db, actor, "campaign.state", campaign["id"], ip, hostname=campaign["name"],
          status=f"{state}: {message}")
    log.info("일괄 배포 %r: %s, %s", campaign["name"], state, message)
    campaign["state"] = state


def _withdraw(db: Connection, campaign: dict, column: str, message: str) -> None:
    """Agent에 아직 전달하지 않은 작업을 회수한다. 이미 전달한 작업은 끝까지 진행된다."""
    for member in _members(db, campaign["id"]):
        if member[column.replace("job_id", "state")] == "PENDING":
            jobs.withdraw(db, member[column], message)
            _set_member(db, member, column, None)


def disable_reboots(db: Connection) -> None:
    """재부팅을 허용하지 않는 설정으로 시작할 때, 허용하던 때에 만든 재부팅이 실행되지 않게 한다."""
    for row in db.execute(
            f"SELECT id FROM campaigns WHERE reboot != 'never' AND state NOT IN {FINAL_SQL}").fetchall():
        campaign = _get(db, row["id"])
        _withdraw(db, campaign, "reboot_job_id", jobs.REBOOT_DISABLED)
        db.execute("UPDATE campaigns SET reboot = 'never' WHERE id = ?", (campaign["id"],))
        audit(db, SYSTEM, "campaign.reboot", campaign["id"], None, hostname=campaign["name"],
              status="재부팅 비활성화: 설치 후 재부팅하지 않음으로 변경")
        log.warning("재부팅이 비활성화되어 일괄 배포 %r에서 재부팅을 하지 않습니다", campaign["name"])
    for job in db.execute("SELECT id, hostname FROM jobs WHERE type = ? AND state = 'PENDING'",
                          (jobs.REBOOT,)).fetchall():
        jobs.withdraw(db, job["id"], jobs.REBOOT_DISABLED)
        audit(db, SYSTEM, "job.cancel", job["id"], None, hostname=job["hostname"], status="CANCELLED")
        log.warning("재부팅이 비활성화되어 대기 중인 재부팅을 취소했습니다: %s", job["hostname"])


def create(db: Connection, req: dict, actor: str, ip: str | None, *,
           reboot_enabled: bool = False) -> str:
    host_ids = list(dict.fromkeys(req["host_ids"]))
    canaries = set(req["canary_host_ids"])
    if not canaries <= set(host_ids):
        raise ServiceError(422, "카나리 서버는 배포 대상 중에서 골라야 합니다")
    if req["reboot"] != "never":
        jobs.require_reboot(reboot_enabled)
    ready = {snapshot["id"] for snapshot in snapshots.list_ready(db)}
    if missing := set(req["plan"]["snapshots"]) - ready:
        raise ServiceError(409, f"사용할 수 없는 스냅샷입니다: {', '.join(sorted(missing))}")
    for host_id in host_ids:
        host = get_host(db, host_id)
        if host["status"] != APPROVED:
            raise ServiceError(409, f"승인된 서버가 아닙니다: {host['hostname']}")
        other = db.execute(
            "SELECT c.name FROM campaign_hosts m JOIN campaigns c ON c.id = m.campaign_id"
            f" WHERE m.host_id = ? AND m.excluded_reason IS NULL AND c.state NOT IN {FINAL_SQL}",
            (host_id,)).fetchone()
        if other:
            raise ServiceError(
                409, f"{host['hostname']}은 끝나지 않은 일괄 배포 '{other['name']}'에 들어 있습니다")
    campaign = {"id": str(uuid.uuid4()), "name": req["name"]}
    db.execute(
        "INSERT INTO campaigns (id, name, state, message, params, parallel, max_failures,"
        " pause_after_canary, reboot, canary_done, requested_by, created_at)"
        " VALUES (?, ?, 'PLANNING', '', ?, ?, ?, ?, ?, ?, ?, ?)",
        (campaign["id"], req["name"], json.dumps(req["plan"], ensure_ascii=False), req["parallel"],
         req["max_failures"], req["pause_after_canary"], req["reboot"], not canaries, actor, timestamp()))
    db.executemany(
        "INSERT INTO campaign_hosts (campaign_id, host_id, position, canary) VALUES (?, ?, ?, ?)",
        [(campaign["id"], host_id, index, host_id in canaries)
         for index, host_id in enumerate(host_ids)])
    _set_state(db, campaign, "PLANNING", f"서버 {len(host_ids)}대의 변경 목록 계산 중", actor, ip)
    return campaign["id"]


def _require(campaign: dict, *states: str) -> None:
    if campaign["state"] not in states:
        raise ServiceError(409, "지금 상태에서는 할 수 없는 작업입니다. 화면을 새로고침하십시오")


def _settled(member: dict) -> bool:
    return member["state"] in DONE or (member["state"] == "UNKNOWN" and member["accepted"])


def _canaries(members: list[dict]) -> list[dict]:
    """실제로 설치하는 카나리. 변경이 없거나 제외된 서버는 검증에 쓸 수 없다."""
    return [m for m in members if m["canary"] and (m["state"] == "READY" or m["apply_state"])
            and m["state"] != "EXCLUDED"]


def act(db: Connection, campaign_id: str, action: str, actor: str, ip: str | None) -> None:
    campaign = _get(db, campaign_id)
    if action == "approve":
        _require(campaign, "REVIEW")
        db.execute("UPDATE campaigns SET approved_by = ? WHERE id = ?", (actor, campaign_id))
        _set_state(db, campaign, "RUNNING", f"승인: {actor}", actor, ip)
    elif action == "pause":
        _require(campaign, "RUNNING")
        _pause(db, campaign, f"일시 중단: {actor}", actor, ip)
    elif action == "resume":
        _require(campaign, "PAUSED")
        members = _members(db, campaign_id)
        for member in members:
            if member["state"] in (*FAILURES, "EXPIRED", "CANCELLED"):
                _set_member(db, member, "accepted", 1)
                member["accepted"] = 1
        if all(_settled(member) for member in _canaries(members)):
            db.execute("UPDATE campaigns SET canary_done = 1 WHERE id = ?", (campaign_id,))
        _set_state(db, campaign, "RUNNING", f"재개: {actor}", actor, ip)
    elif action == "cancel":
        _require(campaign, "PLANNING", "REVIEW", "RUNNING", "PAUSED")
        for column in JOB_COLUMNS:
            _withdraw(db, campaign, column, f"일괄 배포 종료: {actor}")
        _set_state(db, campaign, "CANCELLED", f"종료: {actor}", actor, ip)
    else:
        raise ServiceError(404, "알 수 없는 작업입니다")


def exclude(db: Connection, campaign_id: str, host_id: str, actor: str, ip: str | None) -> None:
    campaign = _get(db, campaign_id)
    _require(campaign, "PLANNING", "REVIEW", "RUNNING", "PAUSED")
    member = next((m for m in _members(db, campaign_id) if m["host_id"] == host_id), None)
    if member is None:
        raise ServiceError(404, "이 일괄 배포의 대상 서버가 아닙니다")
    if member["state"] == "EXCLUDED" or member["apply_state"] not in (None, "PENDING"):
        raise ServiceError(409, "이미 제외했거나 설치를 시작한 서버입니다")
    for column in ("plan_job_id", "apply_job_id"):
        if member[column.replace("job_id", "state")] == "PENDING":
            jobs.withdraw(db, member[column], f"일괄 배포에서 제외: {actor}")
    _set_member(db, member, "excluded_reason", f"관리자가 제외: {actor}")
    audit(db, actor, "campaign.exclude", campaign_id, ip, hostname=member["hostname"],
          status=campaign["name"])


def _pause(db: Connection, campaign: dict, message: str, actor: str = SYSTEM,
           ip: str | None = None) -> None:
    for column in ("apply_job_id", "reboot_job_id"):
        _withdraw(db, campaign, column, "일괄 배포가 중단되어 회수")
    _set_state(db, campaign, "PAUSED", message, actor, ip)


def _issue(db: Connection, campaign: dict, member: dict, expire_minutes: int,
           reboot_enabled: bool) -> bool:
    """작업을 하나 만든다. 다른 작업이 진행 중인 서버는 다음 차례에 다시 시도한다."""
    if jobs.active_job(db, member["host_id"]):
        return False
    try:
        if campaign["state"] == "PLANNING":
            if campaign["reboot"] != "never":
                # 설치한 뒤에야 재부팅할 수 없다는 것을 알게 되지 않도록 미리 확인한다.
                jobs.require_agent(get_host(db, member["host_id"]), jobs.REBOOT_AGENT_VERSION)
            params = dict(campaign["params"])
            if params["snapshots"]:
                # OS가 섞여 있어도 한 번에 배포할 수 있도록 서버마다 맞는 스냅샷만 쓴다.
                host = get_host(db, member["host_id"])
                params["snapshots"] = [
                    s["id"] for s in snapshots.list_ready(db)
                    if s["id"] in params["snapshots"] and snapshots.compatible(s, host)]
                if not params["snapshots"]:
                    raise ServiceError(409, "선택한 스냅샷 중 이 서버의 OS에 맞는 것이 없습니다")
            job_id = jobs.create_plan(db, member["host_id"], params, campaign["requested_by"], None,
                                      expire_minutes, campaign["id"])
            _set_member(db, member, "plan_job_id", job_id)
        elif member["state"] == "REBOOT_WAIT":
            job_id = jobs.create_reboot(db, member["host_id"], campaign["approved_by"], None,
                                        expire_minutes, campaign["id"],
                                        reboot_enabled=reboot_enabled)
            _set_member(db, member, "reboot_job_id", job_id)
        else:
            job_id, _ = jobs.create_apply(db, member["plan_job_id"], campaign["approved_by"], None,
                                          expire_minutes, campaign["id"])
            _set_member(db, member, "apply_job_id", job_id)
    except ServiceError as exc:
        _set_member(db, member, "excluded_reason", exc.message)
        return False
    return True


def advance(db: Connection, expire_minutes: int, *, reboot_enabled: bool = False) -> list[str]:
    """끝나지 않은 모든 일괄 배포를 진행시키고, 새 작업이 생긴 서버의 ID를 돌려준다.

    여러 번 호출해도 안전하다. 상태는 모두 DB에 있어 Server를 재시작해도 이어진다.
    """
    issued: list[str] = []
    for row in db.execute(
            "SELECT id FROM campaigns WHERE state IN ('PLANNING', 'RUNNING', 'PAUSED')"
            " ORDER BY created_at").fetchall():
        campaign = _get(db, row["id"])
        step = _advance_plan if campaign["state"] == "PLANNING" else _advance_apply
        issued += step(db, campaign, expire_minutes, reboot_enabled)
    return issued


def _issue_up_to(db: Connection, campaign: dict, members: list[dict], limit: int,
                 expire_minutes: int, reboot_enabled: bool) -> list[str]:
    issued: list[str] = []
    for member in members:
        if len(issued) >= limit:
            break
        if _issue(db, campaign, member, expire_minutes, reboot_enabled):
            issued.append(member["host_id"])
    return issued


def _advance_plan(db: Connection, campaign: dict, expire_minutes: int,
                  reboot_enabled: bool) -> list[str]:
    members = _members(db, campaign["id"])
    running = sum(m["state"] == "PLANNING" for m in members)
    issued = _issue_up_to(db, campaign, [m for m in members if m["state"] == "PLAN_WAIT"],
                          PLAN_PARALLEL - running, expire_minutes, reboot_enabled)
    states = [m["state"] for m in _members(db, campaign["id"])]
    if "PLAN_WAIT" not in states and "PLANNING" not in states:
        if "READY" in states:
            _set_state(db, campaign, "REVIEW", f"설치할 서버 {states.count('READY')}대, 승인 대기", SYSTEM)
        else:
            _set_state(db, campaign, "COMPLETED", "설치할 서버가 없습니다", SYSTEM)
    return issued


def _advance_apply(db: Connection, campaign: dict, expire_minutes: int,
                   reboot_enabled: bool) -> list[str]:
    members = _members(db, campaign["id"])
    waiting = [m for m in members if m["state"] == "READY"]
    active = [m for m in members if m["apply_state"] and m["state"] not in DONE
              and m["state"] not in ("UNKNOWN", "EXCLUDED")]
    unknown = [m for m in members if m["state"] == "UNKNOWN"]
    if not (waiting or active or unknown):
        counts = [m["state"] for m in members]
        _set_state(db, campaign, "COMPLETED",
                   f"성공 {counts.count('SUCCEEDED')}대, "
                   f"실패 {counts.count('FAILED') + counts.count('REBOOT_FAILED')}대", SYSTEM)
        return []
    if campaign["state"] == "PAUSED":
        return []

    failed = [m for m in members if m["state"] in FAILURES and not m["accepted"]]
    allowed = campaign["max_failures"] if campaign["canary_done"] else 0
    if len(failed) > allowed:
        names = ", ".join(m["hostname"] for m in failed[:5])
        stage = "" if campaign["canary_done"] else "카나리 "
        _pause(db, campaign, f"자동 중단: {stage}실패 또는 연락 두절 {len(failed)}대 ({names})")
        return []

    # 설치한 서버의 재부팅을 새 서버의 설치보다 먼저 한다. 동시 설치 수에는 이미 포함되어 있다.
    rebooting = _issue_up_to(db, campaign, [m for m in active if m["state"] == "REBOOT_WAIT"],
                             len(active), expire_minutes, reboot_enabled)
    if not campaign["canary_done"]:
        canaries = _canaries(members)
        if all(_settled(m) for m in canaries):
            db.execute("UPDATE campaigns SET canary_done = 1 WHERE id = ?", (campaign["id"],))
            if not canaries:
                _pause(db, campaign, "카나리로 확인할 서버가 없습니다. 나머지를 진행하려면 재개하십시오")
                return []
            if any(m["state"] != "SUCCEEDED" and not m["accepted"] for m in canaries):
                _pause(db, campaign, "설치하지 못한 카나리가 있습니다. 확인한 뒤 재개하십시오")
                return []
            if campaign["pause_after_canary"]:
                _pause(db, campaign, "카나리 설치 완료. 서비스를 확인한 뒤 재개하십시오")
                return []
        else:
            waiting = [m for m in waiting if m["canary"]]
    return rebooting + _issue_up_to(
        db, campaign, waiting, campaign["parallel"] - len(active), expire_minutes, reboot_enabled)


def _view(db: Connection, campaign: dict, members: list[dict]) -> dict:
    counts: dict[str, int] = {}
    for member in members:
        counts[member["state"]] = counts.get(member["state"], 0) + 1
    return {**campaign, "host_count": len(members), "counts": counts}


def list_campaigns(db: Connection, limit: int) -> list[dict]:
    return [_view(db, _get(db, row["id"]), _members(db, row["id"])) for row in db.execute(
        "SELECT id FROM campaigns ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()]


def detail(db: Connection, campaign_id: str) -> dict:
    members = _members(db, campaign_id)
    view = _view(db, _get(db, campaign_id), members)
    view["hosts"] = []
    for member in members:
        result = json.loads(member["apply_result"] or member["plan_result"] or "{}")
        view["hosts"].append({
            "host_id": member["host_id"], "hostname": member["hostname"], "os_id": member["os_id"],
            "os_version": member["os_version"], "canary": member["canary"],
            "state": member["state"], "change_count": result.get("change_count"),
            "reboot_required": (result.get("reboot_required") if member["apply_result"]
                                and member["reboot_state"] != "SUCCEEDED" else None),
            "job_id": member["reboot_job_id"] or member["apply_job_id"] or member["plan_job_id"],
            "message": (member["excluded_reason"] or member["reboot_message"]
                        or member["apply_message"] or member["plan_message"]),
        })
    return view


def packages(db: Connection, campaign_id: str) -> list[dict]:
    """설치할 서버의 변경 목록을 패키지별로 합친다. 승인 전 검토에 쓴다."""
    _get(db, campaign_id)
    return [dict(row) for row in db.execute(
        "SELECT p.action, p.name, p.arch, p.new_evr, count(DISTINCT m.host_id) AS host_count,"
        " min(h.hostname) AS example_host"
        " FROM campaign_hosts m JOIN job_package_changes p ON p.job_id = m.plan_job_id"
        " JOIN hosts h ON h.id = m.host_id"
        " WHERE m.campaign_id = ? AND m.excluded_reason IS NULL"
        " GROUP BY p.action, p.name, p.arch, p.new_evr"
        " ORDER BY p.action != 'remove', p.name, p.arch, p.new_evr", (campaign_id,))]
