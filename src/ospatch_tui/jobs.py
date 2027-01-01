"""패치 미리 보기, 설치, 작업 이력 화면."""
import re

from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import (
    Button, Checkbox, DataTable, Footer, Header, Input, RadioButton, RadioSet, SelectionList, Static)

from .client import ApiError
from .common import LOAD, ConfirmScreen, fill, local_time

TYPES = {"patch.plan": "미리 보기", "patch.apply": "설치", "host.reboot": "재부팅"}
STATES = {
    "PENDING": ("대기", "yellow"), "DISPATCHED": ("전달됨", "yellow"),
    "PRECHECK": ("사전 점검", "cyan"), "DOWNLOADING": ("다운로드", "cyan"),
    "INSTALLING": ("설치 중", "cyan"), "VERIFYING": ("결과 확인", "cyan"), "REBOOTING": ("재부팅 중", "cyan"),
    "UNKNOWN": ("알 수 없음", "bold red"), "SUCCEEDED": ("성공", "green"),
    "FAILED": ("실패", "bold red"), "CANCELLED": ("취소", "dim"), "EXPIRED": ("기한 만료", "dim"),
}
FINAL = ("SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED")
CHANGES = {"install": ("새로 설치", "green"), "upgrade": ("업데이트", ""),
           "downgrade": ("다운그레이드", "yellow"), "remove": ("제거", "red")}
MODES = ("all", "security", "packages", "install")
REFRESH_SECONDS = 2


def words(value: str) -> list[str]:
    return [word for word in re.split(r"[\s,]+", value) if word]


def describe(params: dict) -> str:
    if "mode" not in params:
        return "-"
    mode = {"all": "전체 업데이트", "security": "보안 업데이트만",
            "packages": "업데이트: " + ", ".join(params["packages"]),
            "install": "설치: " + ", ".join(params["packages"])}[params["mode"]]
    exclude = ", ".join(params["exclude"]) or "없음"
    snapshots = params.get("snapshots", [])
    repos = ", ".join(snapshots + params["repos"]) or "서버에서 활성화된 전체"
    if params.get("test"):
        mode += " (정밀 점검)"
    return f"{mode}   제외: {exclude}   repo: {repos}"


class PlanScreen(ModalScreen[dict | None]):
    BINDINGS = [Binding("escape", "dismiss(None)", "취소")]

    def __init__(self, host: dict, snapshots: list[dict]) -> None:
        super().__init__()
        self.host = host
        self.snapshots = snapshots

    def title_text(self) -> str:
        return f"{self.host['hostname']} 패치 미리 보기 (설치하지 않음)"

    def compose_top(self) -> ComposeResult:
        yield from ()

    def compose_bottom(self) -> ComposeResult:
        yield from ()

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="dialog"):
            yield Static(self.title_text(), markup=False)
            yield from self.compose_top()
            with RadioSet(id="mode"):
                yield RadioButton("전체 업데이트", value=True)
                yield RadioButton("보안 업데이트만 (보안 권고 정보가 있는 repo 필요)")
                yield RadioButton("지정한 패키지만 업데이트")
                yield RadioButton("지정한 패키지 설치 (없으면 새로 설치)")
            if self.snapshots:
                yield Static("사용할 스냅샷 (선택하면 서버의 기존 repo는 쓰지 않음)")
                yield SelectionList(*[
                    (Text(f"{s['id']}  RPM {s['package_count']}개"), s["id"]) for s in self.snapshots],
                    id="snapshots")
            else:
                yield Static("이 서버에 쓸 수 있는 스냅샷이 없어 서버에 설정된 repo를 사용합니다")
            yield Input(placeholder="패키지 이름 (지정한 패키지를 선택한 경우)", id="packages")
            yield Input(placeholder="제외할 패키지, 예: kernel* java*", id="exclude")
            yield Input(placeholder="함께 사용할 서버의 repo ID (스냅샷도 없으면 활성화된 전체)", id="repos")
            yield Checkbox("정밀 점검: RPM을 내려받아 설치 시험까지 함 (설치하지 않음)", id="test")
            yield from self.compose_bottom()
            with Horizontal():
                yield Button("취소", id="no")
                yield Button("미리 보기", id="yes", variant="primary")

    @on(Button.Pressed)
    def pressed(self, event: Button.Pressed) -> None:
        if event.button.id != "yes":
            self.dismiss(None)
        elif (request := self.collect()) is not None:
            self.dismiss(request)

    def collect(self) -> dict | None:
        """입력한 조건을 돌려준다. 잘못된 입력이면 알리고 None을 돌려준다."""
        mode = MODES[self.query_one("#mode", RadioSet).pressed_index]
        packages = words(self.query_one("#packages", Input).value)
        if (mode in ("packages", "install")) != bool(packages):
            self.notify("패키지 이름은 '지정한 패키지'를 선택했을 때만, 하나 이상 입력하십시오",
                        severity="error")
            return None
        selected = self.query_one("#snapshots", SelectionList).selected if self.snapshots else []
        return {"mode": mode, "packages": packages, "snapshots": list(selected),
                "exclude": words(self.query_one("#exclude", Input).value),
                "repos": words(self.query_one("#repos", Input).value),
                "test": self.query_one("#test", Checkbox).value}


class SnapshotsScreen(Screen):
    BINDINGS = [Binding("escape", "app.pop_screen", "뒤로"), Binding("r", "load", "새로고침")]

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static("반입과 삭제는 Patch Server에서 bin/server-repo.sh로 합니다", id="info")
        yield DataTable(cursor_type="row", zebra_stripes=True)
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = "스냅샷"
        self.query_one(DataTable).add_columns(
            "이름", "OS", "아키텍처", "종류", "RPM", "크기", "보안 권고", "반입 시각", "반입한 사람")
        self.query_one(DataTable).focus()
        self.action_load()

    @work(exclusive=True, group=LOAD)
    async def action_load(self) -> None:
        try:
            snapshots = await self.app.client.snapshots()
        except ApiError as exc:
            self.notify(str(exc), severity="error", markup=False)
            return
        fill(self.query_one(DataTable), [
            (s["id"], [
                Text(s["id"]), f"{s['os_id']} {s['os_major']}", s["arch"],
                {"mirror": "미러", "upload": "RPM 파일"}[s["kind"]], str(s["package_count"]),
                f"{s['size_bytes'] / 1e9:.2f}GB", "있음" if s["has_advisories"] else "정보 없음",
                local_time(s["created_at"]), Text(s["created_by"]),
            ]) for s in snapshots
        ])


class JobsScreen(Screen):
    BINDINGS = [Binding("escape", "app.pop_screen", "뒤로"), Binding("r", "load", "새로고침")]

    def __init__(self, host: dict | None = None) -> None:
        super().__init__()
        self.host = host

    def compose(self) -> ComposeResult:
        yield Header()
        yield DataTable(cursor_type="row", zebra_stripes=True)
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = f"{self.host['hostname'] if self.host else '전체'} 작업 이력 (최근 200건)"
        self.query_one(DataTable).add_columns(
            "요청 시각", "호스트명", "OS", "종류", "상태", "변경", "요청자", "내용")
        self.action_load()
        self.set_interval(self.app.refresh_seconds, self.action_load)

    def on_screen_resume(self) -> None:
        self.action_load()

    @work(exclusive=True, group=LOAD)
    async def action_load(self) -> None:
        try:
            jobs = await self.app.client.jobs(self.host["id"] if self.host else None)
        except ApiError as exc:
            self.notify(str(exc), severity="error", markup=False)
            return
        fill(self.query_one(DataTable), [
            (job["id"], [
                local_time(job["created_at"]), Text(job["hostname"]),
                f"{job['os_id']} {job['os_version']}", TYPES[job["type"]], Text(*STATES[job["state"]]),
                str(job["result"]["change_count"]) if job["result"] else "-",
                Text(job["requested_by"]), Text((job["message"] or "-").splitlines()[0][:80]),
            ]) for job in jobs
        ])

    @on(DataTable.RowSelected)
    def open_job(self, event: DataTable.RowSelected) -> None:
        self.app.push_screen(JobScreen(event.row_key.value))


class JobScreen(Screen):
    BINDINGS = [
        Binding("u", "apply", "이대로 설치"),
        Binding("o", "log", "설치 로그"),
        Binding("c", "cancel", "작업 취소"),
        Binding("escape", "app.pop_screen", "뒤로"),
    ]

    def __init__(self, job_id: str) -> None:
        super().__init__()
        self.job_id = job_id
        self.job: dict | None = None

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static("불러오는 중", id="info", markup=False)
        yield Static(id="events", markup=False)
        yield DataTable(cursor_type="row", zebra_stripes=True)
        yield Footer()

    def on_mount(self) -> None:
        self.query_one(DataTable).add_columns("변경", "패키지", "아키텍처", "현재 버전", "새 버전", "repo")
        self.load()
        self.set_interval(REFRESH_SECONDS, self.refresh_running)

    def refresh_running(self) -> None:
        if self.job is None or self.job["state"] not in FINAL:
            self.load()

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        job = self.job
        if action == "apply":
            return bool(job and job["type"] == "patch.plan" and job["state"] == "SUCCEEDED"
                        and job["result"]["change_count"] and not job["campaign_id"])
        if action == "cancel":
            return bool(job and job["state"] in ("PENDING", "UNKNOWN"))
        if action == "log":
            return bool(job)
        return True

    @work(exclusive=True, group=LOAD)
    async def load(self) -> None:
        info = self.query_one("#info", Static)
        try:
            job = await self.app.client.job(self.job_id)
        except ApiError as exc:
            info.update(Text(f"조회 실패: {exc}", "bold red"))
            return
        self.job = job
        result = job["result"] or {}
        self.sub_title = f"{job['hostname']} {TYPES[job['type']]}"
        lines = Text.assemble(
            f"{job['hostname']}   {job['os_id']} {job['os_version']}   {TYPES[job['type']]}   상태 ",
            STATES[job["state"]], f"   요청 {job['requested_by']}\n", f"조건  {describe(job['params'])}\n",
            "결과  ", (job["message"] or "진행 중", "bold red" if job["state"] == "FAILED" else ""),
            f" ({job['failure_code']})" if job["failure_code"] else "",
        )
        if result.get("download_bytes"):
            lines.append(f"\n다운로드 크기  약 {result['download_bytes'] / 1e6:,.1f}MB")
        if result.get("reboot_required") is not None:
            needed = result["reboot_required"]
            lines.append(f"\n재부팅  {'필요' if needed else '불필요'}",
                         "bold yellow" if needed else "")
        for name in job["reports"]:
            lines.append(f"\n리포트  {name}")
        for warning in result.get("warnings", []):
            lines.append(f"\n주의  {warning}", "yellow")
        if job["type"] == "patch.plan" and job["state"] == "SUCCEEDED" and job["changes"] and not job["campaign_id"]:
            lines.append("\n아직 설치하지 않았습니다. 목록을 확인하고 u를 누르면 설치합니다.", "bold")
        info.update(lines)
        self.query_one("#events", Static).update(Text("\n").join(
            Text.assemble(local_time(event["received_at"]), "  ", STATES[event["state"]], "  ",
                          event["message"].splitlines()[0] if event["message"] else "")
            for event in job["events"]))
        fill(self.query_one(DataTable), [
            (str(index), [Text(*CHANGES[c["action"]]), Text(c["name"]), c["arch"],
                          c["old_evr"] or "-", c["new_evr"] or "-", c["repo"] or "-"])
            for index, c in enumerate(job["changes"])
        ])
        self.refresh_bindings()

    @work
    async def action_apply(self) -> None:
        job = self.job
        removed = sum(change["action"] == "remove" for change in job["changes"])
        message = (f"{job['hostname']}에 패키지 {len(job['changes'])}개 변경을 적용합니다"
                   f"{f' (제거 {removed}개 포함)' if removed else ''}.\n\n"
                   "설치가 시작되면 취소할 수 없습니다. 실행하시겠습니까?")
        if not await self.app.push_screen_wait(ConfirmScreen(message)):
            return
        try:
            job_id = await self.app.client.apply(self.job_id)
        except ApiError as exc:
            self.notify(str(exc), severity="error", markup=False)
            return
        self.app.switch_screen(JobScreen(job_id))

    @work
    async def action_cancel(self) -> None:
        if not await self.app.push_screen_wait(ConfirmScreen("이 작업을 끝내시겠습니까?")):
            return
        try:
            await self.app.client.cancel(self.job_id)
        except ApiError as exc:
            self.notify(str(exc), severity="error", markup=False)
        self.load()

    def action_log(self) -> None:
        self.app.push_screen(LogScreen(self.job_id))


class LogScreen(Screen):
    BINDINGS = [Binding("escape", "app.pop_screen", "뒤로"), Binding("r", "load", "새로고침")]

    def __init__(self, job_id: str) -> None:
        super().__init__()
        self.job_id = job_id

    def compose(self) -> ComposeResult:
        yield Header()
        with VerticalScroll():
            yield Static(id="log", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = "설치 로그"
        self.query_one(VerticalScroll).focus()
        self.action_load()

    @work(exclusive=True, group=LOAD)
    async def action_load(self) -> None:
        try:
            log = await self.app.client.job_log(self.job_id)
        except ApiError as exc:
            log = f"조회 실패: {exc}"
        self.query_one("#log", Static).update(Text(log or "기록된 로그가 없습니다"))
