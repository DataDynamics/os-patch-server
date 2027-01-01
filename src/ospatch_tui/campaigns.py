"""일괄 배포 화면."""
from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.screen import Screen
from textual.widgets import Checkbox, DataTable, Footer, Header, Input, RadioButton, RadioSet, SelectionList, Static

from .client import ApiError
from .common import LOAD, ConfirmScreen, fill, local_time
from .jobs import CHANGES, REFRESH_SECONDS, STATES, JobScreen, PlanScreen, describe

CAMPAIGN_STATES = {
    "PLANNING": ("변경 목록 계산 중", "cyan"), "REVIEW": ("승인 대기", "bold yellow"),
    "RUNNING": ("설치 중", "cyan"), "PAUSED": ("중단됨", "bold red"),
    "COMPLETED": ("완료", "green"), "CANCELLED": ("종료", "dim"),
}
FINAL = ("COMPLETED", "CANCELLED")
MEMBER_STATES = {
    **STATES, "PENDING": ("전달 대기", "yellow"), "PLAN_WAIT": ("계산 대기", "dim"),
    "PLANNING": ("계산 중", "cyan"), "PLAN_FAILED": ("계산 실패", "bold red"),
    "READY": ("설치 대기", "yellow"), "NO_CHANGE": ("변경 없음", "green"),
    "REBOOT_WAIT": ("재부팅 대기", "yellow"), "REBOOT_FAILED": ("재부팅 실패", "bold red"), "EXCLUDED": ("제외", "dim"),
}
REBOOTS = {"never": "하지 않음", "if_required": "필요한 서버만", "always": "설치한 서버 모두"}
ACTIONS = {"approve": "승인", "pause": "일시 중단", "resume": "재개", "cancel": "종료"}


def counts_text(counts: dict) -> Text:
    return Text("  ").join(
        Text.assemble(MEMBER_STATES[state], f" {counts[state]}")
        for state in MEMBER_STATES if counts.get(state))


class CampaignPlanScreen(PlanScreen):
    """미리 보기 조건에 배포 순서와 중단 기준을 더한 입력 화면."""

    def __init__(self, hosts: list[dict], snapshots: list[dict], reboot_enabled: bool) -> None:
        super().__init__(hosts[0], snapshots)
        self.hosts = hosts
        self.reboot_enabled = reboot_enabled

    def title_text(self) -> str:
        return f"일괄 배포: 서버 {len(self.hosts)}대 (먼저 변경 목록만 계산하고, 승인해야 설치)"

    def compose_top(self) -> ComposeResult:
        yield Input(placeholder="배포 이름, 예: 1월 정기 패치", id="name", max_length=100)

    def compose_bottom(self) -> ComposeResult:
        yield Static("카나리: 가장 먼저 설치해 확인할 서버")
        yield SelectionList(*[
            (Text(f"{h['hostname']}  {h['os_id']} {h['os_version']}"), h["id"], index == 0)
            for index, h in enumerate(self.hosts)], id="canary")
        yield Checkbox("카나리가 끝나면 멈추고 확인을 기다림", value=True, id="pause")
        yield Static("설치에 성공한 서버의 재부팅" if self.reboot_enabled else
                     "설치에 성공한 서버의 재부팅 (Patch Server의 reboot.enabled가 false라 선택할 수 없음)")
        with RadioSet(id="reboot", disabled=not self.reboot_enabled):
            for index, label in enumerate(REBOOTS.values()):
                yield RadioButton(label, value=index == 0)
        yield Static("동시에 설치할 서버 수 (재부팅이 끝날 때까지 포함)")
        yield Input("5", type="integer", id="parallel")
        yield Static("허용할 실패 수 (넘으면 자동 중단)")
        yield Input("0", type="integer", id="max_failures")

    def collect(self) -> dict | None:
        plan = super().collect()
        if plan is None:
            return None
        name = self.query_one("#name", Input).value.strip()
        try:
            parallel = int(self.query_one("#parallel", Input).value)
            max_failures = int(self.query_one("#max_failures", Input).value)
        except ValueError:
            parallel = max_failures = -1
        if not name or not 1 <= parallel <= 100 or max_failures < 0:
            self.notify("배포 이름, 동시 설치 수(1~100), 허용할 실패 수(0 이상)를 확인하십시오",
                        severity="error")
            return None
        return {"name": name, "host_ids": [h["id"] for h in self.hosts],
                "canary_host_ids": list(self.query_one("#canary", SelectionList).selected),
                "parallel": parallel, "max_failures": max_failures,
                "pause_after_canary": self.query_one("#pause", Checkbox).value,
                "reboot": list(REBOOTS)[self.query_one("#reboot", RadioSet).pressed_index], "plan": plan}


class CampaignsScreen(Screen):
    BINDINGS = [Binding("escape", "app.pop_screen", "뒤로"), Binding("r", "load", "새로고침")]

    def compose(self) -> ComposeResult:
        yield Header()
        yield DataTable(cursor_type="row", zebra_stripes=True)
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = "일괄 배포 (최근 50건)"
        self.query_one(DataTable).add_columns("생성 시각", "이름", "상태", "서버", "진행", "요청자", "내용")
        self.set_interval(self.app.refresh_seconds, self.action_load)

    def on_screen_resume(self) -> None:
        self.action_load()

    @work(exclusive=True, group=LOAD)
    async def action_load(self) -> None:
        try:
            campaigns = await self.app.client.campaigns()
        except ApiError as exc:
            self.notify(str(exc), severity="error", markup=False)
            return
        fill(self.query_one(DataTable), [
            (c["id"], [
                local_time(c["created_at"]), Text(c["name"]), Text(*CAMPAIGN_STATES[c["state"]]),
                str(c["host_count"]), counts_text(c["counts"]), Text(c["requested_by"]),
                Text(c["message"][:80]),
            ]) for c in campaigns
        ])

    @on(DataTable.RowSelected)
    def open_campaign(self, event: DataTable.RowSelected) -> None:
        self.app.push_screen(CampaignScreen(event.row_key.value))


class CampaignScreen(Screen):
    BINDINGS = [
        Binding("v", "packages", "패키지 목록"),
        Binding("u", "act('approve')", "승인하고 설치"),
        Binding("z", "act('pause')", "일시 중단"),
        Binding("y", "act('resume')", "재개"),
        Binding("x", "exclude", "서버 제외"),
        Binding("c", "act('cancel')", "배포 종료"),
        Binding("escape", "app.pop_screen", "뒤로"),
    ]

    def __init__(self, campaign_id: str) -> None:
        super().__init__()
        self.campaign_id = campaign_id
        self.campaign: dict | None = None

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static("불러오는 중", id="info", markup=False)
        yield DataTable(cursor_type="row", zebra_stripes=True)
        yield Footer()

    def on_mount(self) -> None:
        self.query_one(DataTable).add_columns(
            "순서", "호스트명", "OS", "상태", "변경", "재부팅", "내용")
        self.load()
        self.set_interval(REFRESH_SECONDS, self.refresh_running)

    def refresh_running(self) -> None:
        # 종료한 뒤에도 이미 전달된 설치의 결과는 계속 들어온다.
        if self.app.screen is self:
            self.load()

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        state = self.campaign["state"] if self.campaign else None
        if action == "act":
            allowed = {"approve": ("REVIEW",), "pause": ("RUNNING",), "resume": ("PAUSED",),
                       "cancel": ("PLANNING", "REVIEW", "RUNNING", "PAUSED")}
            return state in allowed[parameters[0]]
        if action == "exclude":
            return state is not None and state not in FINAL
        return True

    @work(exclusive=True, group=LOAD)
    async def load(self) -> None:
        info = self.query_one("#info", Static)
        try:
            c = await self.app.client.campaign(self.campaign_id)
        except ApiError as exc:
            info.update(Text(f"갱신 실패, 아래는 이전 정보입니다. {exc}", "bold red"))
            return
        self.campaign = c
        self.sub_title = f"일괄 배포 {c['name']}"
        canary = sum(h["canary"] for h in c["hosts"])
        reboot = sum(h["reboot_required"] is True for h in c["hosts"])
        lines = Text.assemble(
            f"{c['name']}   상태 ", CAMPAIGN_STATES[c["state"]], f"   {c['message']}\n",
            f"조건  {describe(c['params'])}\n",
            f"순서  카나리 {canary}대 → 나머지, 동시 {c['parallel']}대   허용 실패 {c['max_failures']}대   "
            f"재부팅 {REBOOTS[c['reboot']]}   요청 {c['requested_by']}   승인 {c['approved_by'] or '-'}\n",
            f"서버  {c['host_count']}대   ", counts_text(c["counts"]))
        if reboot:
            lines.append(f"\n아직 재부팅하지 않은 서버 {reboot}대", "bold yellow")
        for name in c["reports"]:
            lines.append(f"\n리포트  {name}")
        if c["state"] == "REVIEW":
            lines.append("\n아직 설치하지 않았습니다. v로 패키지 목록을 확인하고 u로 승인합니다.", "bold")
        info.update(lines)
        fill(self.query_one(DataTable), [
            (h["host_id"], [
                Text("카나리", "bold") if h["canary"] else "", Text(h["hostname"]),
                f"{h['os_id']} {h['os_version']}", Text(*MEMBER_STATES[h["state"]]),
                "-" if h["change_count"] is None else str(h["change_count"]),
                Text("필요", "yellow") if h["reboot_required"] else "-",
                Text((h["message"] or "-").splitlines()[0][:100]),
            ]) for h in c["hosts"]
        ])
        self.refresh_bindings()

    def selected(self) -> dict | None:
        table = self.query_one(DataTable)
        if not table.row_count:
            return None
        key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
        return next((h for h in self.campaign["hosts"] if h["host_id"] == key), None)

    @on(DataTable.RowSelected)
    def open_job(self) -> None:
        host = self.selected()
        if host and host["job_id"]:
            self.app.push_screen(JobScreen(host["job_id"]))

    def action_packages(self) -> None:
        self.app.push_screen(CampaignPackagesScreen(self.campaign_id))

    async def _confirm(self, message: str) -> bool:
        return await self.app.push_screen_wait(ConfirmScreen(message))

    @work
    async def action_act(self, action: str) -> None:
        c = self.campaign
        counts = c["counts"]
        message = f"{c['name']}: {ACTIONS[action]}\n\n"
        if action == "approve":
            canary = sum(h["canary"] and h["state"] == "READY" for h in c["hosts"])
            message += f"서버 {counts.get('READY', 0)}대에 설치합니다. 카나리 {canary}대부터 시작합니다.\n"
            message += f"설치 후 재부팅: {REBOOTS[c['reboot']]}\n"
            if not canary:
                message += "주의: 설치할 카나리가 없습니다.\n"
            if counts.get("PLAN_FAILED"):
                message += f"계산에 실패한 {counts['PLAN_FAILED']}대에는 설치하지 않습니다.\n"
        elif action == "resume":
            message += f"{c['message']}\n\n남은 서버 {counts.get('READY', 0)}대에 설치를 계속합니다.\n"
        else:
            message += "아직 전달하지 않은 작업은 회수하고, 이미 설치 중인 서버는 끝까지 진행합니다.\n"
            if action == "cancel":
                message += "종료한 배포는 다시 시작할 수 없습니다.\n"
        if await self._confirm(message + "\n실행하시겠습니까?"):
            await self._call(self.app.client.campaign_action(self.campaign_id, action))

    @work
    async def action_exclude(self) -> None:
        host = self.selected()
        if host and await self._confirm(f"{host['hostname']}을 이 배포에서 제외하시겠습니까?"):
            await self._call(self.app.client.exclude_host(self.campaign_id, host["host_id"]))

    async def _call(self, request) -> None:
        try:
            await request
        except ApiError as exc:
            self.notify(str(exc), severity="error", markup=False)
        self.load()


class CampaignPackagesScreen(Screen):
    BINDINGS = [Binding("escape", "app.pop_screen", "뒤로")]

    def __init__(self, campaign_id: str) -> None:
        super().__init__()
        self.campaign_id = campaign_id

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static("전체 서버의 변경 목록을 합친 결과입니다. 제거되는 패키지를 먼저 표시합니다", id="info")
        yield DataTable(cursor_type="row", zebra_stripes=True)
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = "일괄 배포 패키지"
        self.query_one(DataTable).add_columns("변경", "패키지", "아키텍처", "새 버전", "서버 수", "서버 예")
        self.query_one(DataTable).focus()
        self.load()

    @work(exclusive=True, group=LOAD)
    async def load(self) -> None:
        try:
            packages = await self.app.client.campaign_packages(self.campaign_id)
        except ApiError as exc:
            self.notify(str(exc), severity="error", markup=False)
            return
        fill(self.query_one(DataTable), [
            (str(index), [Text(*CHANGES[p["action"]]), Text(p["name"]), p["arch"], p["new_evr"] or "-",
                          str(p["host_count"]), Text(p["example_host"])])
            for index, p in enumerate(packages)
        ])
