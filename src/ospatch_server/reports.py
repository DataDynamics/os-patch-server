"""작업이 끝나면 대상 서버들의 결과를 모아 HTML 파일 하나로 만든다.

파일 하나만 옮겨서 볼 수 있도록 외부 파일을 참조하지 않는다.
"""
import json
import logging
import os
import re
from collections import Counter
from datetime import datetime
from html import escape
from pathlib import Path
from sqlite3 import Connection

from . import campaigns, jobs
from .db import Database
from .service import timestamp

log = logging.getLogger("ospatch")

TYPES = {jobs.PLAN: "정밀 점검", jobs.APPLY: "패치 설치", jobs.REBOOT: "재부팅"}
MODES = {"all": "전체 업데이트", "security": "보안 업데이트만", "packages": "지정한 패키지만 업데이트",
         "install": "지정한 패키지 설치"}
REBOOTS = {"never": "하지 않음", "if_required": "필요한 서버만", "always": "설치한 서버 모두"}
CAMPAIGN_STATES = {"REVIEW": "승인 대기", "COMPLETED": "완료", "CANCELLED": "종료"}
ACTIONS = {"install": "새로 설치", "upgrade": "업데이트", "downgrade": "다운그레이드", "remove": "제거"}
# 상태별 표시 이름과 색 구분. 실패를 먼저 보이도록 이 순서로 정렬한다.
STATES = {
    "FAILED": ("실패", "bad"), "REBOOT_FAILED": ("재부팅 실패", "bad"),
    "PLAN_FAILED": ("점검 실패", "bad"), "UNKNOWN": ("결과 확인 안 됨", "bad"),
    "SUCCEEDED": ("성공", "good"), "NO_CHANGE": ("변경 없음", "good"),
    "READY": ("설치하지 않음", "idle"), "REBOOT_WAIT": ("설치 성공, 재부팅 안 함", "warn"),
    "CANCELLED": ("설치하지 않음", "idle"), "EXPIRED": ("설치하지 않음(기한 만료)", "idle"),
    "PLAN_WAIT": ("점검하지 않음", "idle"), "EXCLUDED": ("제외", "idle"),
}

STYLE = """
body{font:14px/1.5 "Malgun Gothic","Apple SD Gothic Neo","Noto Sans KR",sans-serif;color:#1f2933;
max-width:1200px;margin:24px auto;padding:0 20px}
h1{font-size:22px;margin:0 0 4px}h2{font-size:17px;margin:28px 0 8px}
table{border-collapse:collapse;width:100%}th,td{border:1px solid #d5dbe1;padding:5px 8px;text-align:left;
vertical-align:top;overflow-wrap:anywhere}th{background:#eef2f5;white-space:nowrap}.info th{width:140px}
.good{color:#1a7f37}.bad{color:#c62828;font-weight:bold}.warn{color:#9a6700;font-weight:bold}.idle{color:#66727f}
.nowrap,.good,.bad{white-space:nowrap}.num{text-align:right;white-space:nowrap}details{margin:6px 0}summary{cursor:pointer;padding:4px 0}
.total span{display:inline-block;margin:0 20px 6px 0;font-size:16px}
@media print{body{max-width:none;margin:0}tr{page-break-inside:avoid}}
"""
# 인쇄할 때 접힌 서버별 내역까지 나오게 한다.
SCRIPT = "addEventListener('beforeprint',()=>document.querySelectorAll('details').forEach(d=>d.open=true))"


def _local(value: str | None) -> str:
    return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M:%S") if value else "-"


def _job(db: Connection, job_id: str | None) -> dict | None:
    if job_id is None:
        return None
    job = jobs.job_detail(db, job_id)
    job["result"] = job["result"] or {}
    job["started_at"] = job["dispatched_at"] or job["created_at"]
    return job


def _host(db: Connection, host_id: str, state: str, canary: bool, work: list[dict], message: str | None,
          show_plan: bool) -> dict:
    """서버 하나의 결과. work는 그 서버에서 실행한 작업을 순서대로 담은 목록이다."""
    host = db.execute("SELECT * FROM hosts WHERE id = ?", (host_id,)).fetchone()
    changing = [job for job in work if job["type"] == (jobs.PLAN if show_plan else jobs.APPLY)]
    done = [job for job in work if show_plan or state == "PLAN_FAILED" or job["type"] != jobs.PLAN]
    result = done[-1]["result"] if done else {}
    return {
        "hostname": host["hostname"], "ip": host["ip_address"] or "-",
        "os": f"{host['os_id']} {host['os_version']}", "state": state, "canary": canary,
        "changes": [change for job in changing for change in job["changes"]],
        "warnings": [text for job in done for text in job["result"].get("warnings", [])],
        "reboot_required": None if show_plan else result.get("reboot_required"),
        "reboot_reason": result.get("reboot_reason"),
        "started_at": done[0]["started_at"] if done else None,
        "finished_at": done[-1]["finished_at"] if done else None,
        "message": message, "codes": [job["failure_code"] for job in done if job["failure_code"]],
    }


def _condition(params: dict) -> str:
    text = MODES[params["mode"]]
    if params["packages"]:
        text += ": " + ", ".join(params["packages"])
    if params["exclude"]:
        text += " / 제외: " + ", ".join(params["exclude"])
    repos = ", ".join(params.get("snapshots", []) + params["repos"]) or "서버에서 활성화된 전체"
    return f"{text} / repo: {repos}"


def _collect_campaign(db: Connection, kind: str, campaign_id: str) -> dict | None:
    active = db.execute(
        f"SELECT 1 FROM jobs WHERE campaign_id = ? AND state != 'UNKNOWN' AND state NOT IN {jobs.FINAL_SQL}",
        (campaign_id,)).fetchone()
    if kind == "result" and active:
        return None  # 종료했어도 이미 시작한 서버의 결과까지 기다린다.
    detail = campaigns.detail(db, campaign_id)
    rows = {row["host_id"]: row for row in db.execute(
        "SELECT * FROM campaign_hosts WHERE campaign_id = ?", (campaign_id,))}
    hosts = []
    for member in detail["hosts"]:
        row = rows[member["host_id"]]
        columns = ("plan_job_id",) if kind == "plan" else campaigns.JOB_COLUMNS
        work = [job for column in columns if (job := _job(db, row[column]))]
        state = member["state"]
        if state == "READY" and kind == "plan":
            state = "PLAN_OK"
        hosts.append(_host(db, member["host_id"], state, member["canary"], work, member["message"],
                           kind == "plan"))
    info = [("작업 이름", detail["name"]), ("상태", f"{CAMPAIGN_STATES[detail['state']]} ({detail['message']})"
                                         if detail["state"] in CAMPAIGN_STATES else detail["message"]),
            ("조건", _condition(detail["params"])),
            ("점검 방식", "정밀 점검 (RPM을 내려받아 설치 시험)" if detail["params"].get("test")
             else "변경 목록만 계산"),
            ("설치 후 재부팅", REBOOTS[detail["reboot"]]), ("요청자", detail["requested_by"]),
            ("승인자", detail["approved_by"] or "-"), ("생성", _local(detail["created_at"]))]
    if kind == "result":
        info.append(("종료", _local(detail["finished_at"])))
    return {"name": detail["name"], "created_at": detail["created_at"], "info": info, "hosts": hosts,
            "show_plan": kind == "plan"}


def _collect_job(db: Connection, job_id: str) -> dict | None:
    job = _job(db, job_id)
    if job["type"] == jobs.PLAN and not job["params"].get("test"):
        return {}  # 목록만 계산한 미리 보기는 화면으로 충분하므로 만들지 않는다.
    show_plan = job["type"] == jobs.PLAN
    state = job["state"]
    if show_plan:
        state = "PLAN_FAILED" if state == "FAILED" else "PLAN_OK" if job["changes"] else "NO_CHANGE"
    info = [("작업", TYPES[job["type"]]), ("요청자", job["requested_by"]),
            ("시작", _local(job["started_at"])), ("종료", _local(job["finished_at"]))]
    if job["type"] != jobs.REBOOT:
        info.insert(1, ("조건", _condition(job["params"])))
    return {"name": f"{job['hostname']} {TYPES[job['type']]}", "created_at": job["created_at"], "info": info,
            "hosts": [_host(db, job["host_id"], state, False, [job], job["message"], show_plan)],
            "show_plan": show_plan}


def _table(headers: list[str], rows: list[list[str]], css: str = "") -> str:
    """rows의 값은 이미 HTML로 바꾼 문자열이다."""
    head = "".join(f"<th>{escape(text)}</th>" for text in headers)
    body = "".join("<tr>" + "".join(cell if cell.startswith("<td") else f"<td>{cell}</td>" for cell in row)
                   + "</tr>\n" for row in rows)
    return f'<table class="{css}"><thead><tr>{head}</tr></thead><tbody>\n{body}</tbody></table>\n'


def _number(value: int) -> str:
    return f'<td class="num">{value:,}</td>'


def _change_rows(changes: list[dict]) -> list[list[str]]:
    order = sorted(changes, key=lambda c: (c["action"] != "remove", c["name"], c["arch"], c["new_evr"]))
    return [[ACTIONS[c["action"]], escape(c["name"]), escape(c["arch"]), escape(c["old_evr"] or "-"),
             escape(c["new_evr"] or "-")] for c in order]


def render(data: dict) -> str:
    # 단일 작업은 종류에 따라 점검일 수도, 설치 결과일 수도 있다.
    title = "점검 리포트" if data["show_plan"] else "작업 결과 리포트"
    states = {**STATES, "PLAN_OK": ("점검 통과", "good")}
    order = {state: index for index, state in enumerate(states)}
    hosts = sorted(data["hosts"], key=lambda h: (order.get(h["state"], 99), h["hostname"]))

    def state(host: dict) -> str:
        name, css = states.get(host["state"], (host["state"], "warn"))
        return f'<span class="{css}">{escape(name)}</span>'

    counts = Counter(host["state"] for host in hosts)
    totals = "".join(f'<span class="{css}">{escape(name)} {counts[key]}대</span>'
                     for key, (name, css) in states.items() if counts[key])
    parts = [f"<h1>{title}: {escape(data['name'])}</h1>",
             f'<p class="idle">작성 {_local(timestamp())}</p>',
             '<table class="info">' + "".join(
                 f"<tr><th>{escape(key)}</th><td>{escape(str(value))}</td></tr>" for key, value in data["info"])
             + "</table>",
             f'<h2>요약</h2><p class="total"><span>전체 서버 {len(hosts)}대</span>{totals}</p>']
    waiting = [host for host in hosts if host["reboot_required"]]
    if waiting:
        parts.append(f'<p class="warn">재부팅해야 적용이 끝나는 서버가 {len(waiting)}대 있습니다: '
                     + escape(", ".join(host["hostname"] for host in waiting)) + "</p>")

    parts.append("<h2>서버별 결과</h2>")
    rows = []
    for host in hosts:
        reboot = {True: '<span class="warn">필요</span>', False: "불필요", None: "-"}[host["reboot_required"]]
        note = escape(host["message"] or "-").replace("\n", "<br>")
        if host["codes"]:
            note += f" ({escape(', '.join(host['codes']))})"
        rows.append([
            escape(host["hostname"]) + (" (카나리)" if host["canary"] else ""), f'<td class="nowrap">{escape(host["ip"])}</td>',
            escape(host["os"]), state(host), _number(len(host["changes"])), reboot,
            _local(host["started_at"]), _local(host["finished_at"]), note])
    changed = "변경 예정" if data["show_plan"] else "변경"
    parts.append(_table(["서버", "IP", "OS", "결과", changed, "재부팅", "시작", "종료", "내용"], rows))

    warned = [host for host in hosts if host["warnings"]]
    if warned:
        parts.append("<h2>주의 사항</h2>" + _table(["서버", "내용"], [
            [escape(host["hostname"]), "<br>".join(escape(text) for text in host["warnings"])]
            for host in warned]))

    packages = Counter((c["action"], c["name"], c["arch"], c["new_evr"])
                       for host in hosts for c in host["changes"])
    heading = "변경될 패키지" if data["show_plan"] else "변경된 패키지"
    parts.append(f"<h2>{heading} (전체 서버 합계 {len(packages):,}종)</h2>")
    if packages:
        parts.append(_table(["변경", "패키지", "아키텍처", "새 버전", "서버 수"], [
            [ACTIONS[action], escape(name), escape(arch), escape(evr or "-"), _number(count)]
            for (action, name, arch, evr), count in sorted(
                packages.items(), key=lambda item: (item[0][0] != "remove", item[0][1:]))]))
        parts.append("<h2>서버별 패키지 내역</h2>")
        for host in hosts:
            if host["changes"]:
                parts.append(f"<details><summary>{escape(host['hostname'])} ({len(host['changes']):,}개)</summary>"
                             + _table(["변경", "패키지", "아키텍처", "이전 버전", "새 버전"],
                                      _change_rows(host["changes"])) + "</details>")
    else:
        parts.append("<p>없습니다.</p>")
    return ('<!DOCTYPE html>\n<html lang="ko"><head><meta charset="utf-8">'
            f"<title>{title}: {escape(data['name'])}</title><style>{STYLE}</style></head><body>\n"
            + "\n".join(parts) + f"\n<script>{SCRIPT}</script></body></html>\n")


def _file_name(kind: str, subject_id: str, data: dict) -> str:
    """같은 작업은 항상 같은 이름이라, 다시 만들면 파일이 늘지 않고 갱신된다."""
    created = datetime.fromisoformat(data["created_at"]).astimezone().strftime("%Y%m%d-%H%M%S")
    name = re.sub(r"[^\w.-]+", "_", data["name"])[:50].strip("._") or "report"
    suffix = "점검" if data["show_plan"] else "결과"
    return f"{created}-{name}-{suffix}-{subject_id[:8]}.html"


def write_pending(database: Database, directory: Path) -> int:
    """대기 중인 리포트를 만들고 실패한 수를 돌려준다. 실패한 것은 대기열에 남아 다시 시도한다."""
    with database.read() as db:
        queue = [dict(row) for row in db.execute("SELECT * FROM report_queue ORDER BY seq")]
    failed = 0
    for item in queue:
        kind, subject_id = item["kind"], item["subject_id"]
        try:
            with database.read() as db:
                data = (_collect_job(db, subject_id) if kind == "job"
                        else _collect_campaign(db, kind, subject_id))
            if data is None:
                continue
            name = None
            if data:
                name = _file_name(kind, subject_id, data)
                directory.mkdir(parents=True, exist_ok=True, mode=0o700)
                temp = directory / f".{subject_id}.tmp"
                temp.write_text(render(data), encoding="utf-8")
                os.replace(temp, directory / name)
            with database.write() as db:
                if name:
                    db.execute("INSERT OR REPLACE INTO reports (kind, subject_id, file, created_at)"
                               " VALUES (?, ?, ?, ?)", (kind, subject_id, name, timestamp()))
                db.execute("DELETE FROM report_queue WHERE seq = ?", (item["seq"],))
            if name:
                log.info("리포트 작성: %s", directory / name)
        except Exception:
            # 하나가 실패해도 나머지는 만든다.
            failed += 1
            log.exception("리포트를 만들지 못했습니다. 다시 시도합니다: %s %s", kind, subject_id)
    return failed


def files(db: Connection, subject_id: str) -> list[str]:
    return [row["file"] for row in db.execute(
        "SELECT file FROM reports WHERE subject_id = ? ORDER BY created_at", (subject_id,))]
