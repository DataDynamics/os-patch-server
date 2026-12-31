from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.screen import Screen
from textual.widgets import DataTable, Footer, Header, Input, Static

from .account import AccountScreen, LoginScreen
from .campaigns import CampaignPlanScreen, CampaignScreen, CampaignsScreen
from .client import AdminClient, ApiError
from .common import ConfirmScreen, fill, local_time
from .jobs import JobScreen, JobsScreen, PlanScreen, SnapshotsScreen

STATUS = {
    "pending": ("승인 대기", "yellow"), "approved": ("승인", "green"), "retired": ("폐기", "dim"),
}
ACTIONS = {
    "approve": "승인", "inventory": "인벤토리 수집 요청",
    "reset-token": "토큰 초기화(재등록 필요)", "retire": "폐기",
}


def os_text(host: dict) -> Text:
    text = Text(f"{host['os_id']} {host['os_version']}")
    if host["os_id"] == "centos" and host["os_version"].split(".")[0] in ("7", "8"):
        text.append(" 지원 종료", "red")
    return text


def reboot_text(host: dict) -> Text:
    return {
        True: Text("필요", "yellow"), False: Text("불필요"), None: Text("알 수 없음", "dim"),
    }[host["reboot_required"]]


class ActionScreen(Screen):
    """서버 작업 키를 목록과 상세 화면에서 함께 사용한다."""

    BINDINGS = [
        Binding("a", "host('approve')", "승인"),
        Binding("p", "plan", "패치"),
        Binding("e", "reboot", "재부팅"),
        Binding("i", "host('inventory')", "인벤토리 수집"),
        Binding("t", "host('reset-token')", "토큰 초기화"),
        Binding("x", "host('retire')", "폐기"),
        Binding("r", "reload", "새로고침"),
        Binding("slash", "search", "검색"),
    ]

    def current_host(self) -> dict | None:
        raise NotImplementedError

    def action_reload(self) -> None:
        raise NotImplementedError

    def action_search(self) -> None:
        self.query_one(Input).focus()

    @on(Input.Submitted)
    def search_done(self) -> None:
        self.query_one(DataTable).focus()

    @work
    async def action_plan(self) -> None:
        host = self.current_host()
        if host is None:
            return
        try:
            snapshots = await self.app.client.snapshots(host["id"])
        except ApiError as exc:
            self.notify(str(exc), severity="error", markup=False)
            return
        request = await self.app.push_screen_wait(PlanScreen(host, snapshots))
        if request is None:
            return
        try:
            job_id = await self.app.client.create_plan(host["id"], request)
        except ApiError as exc:
            self.notify(str(exc), severity="error", markup=False)
            return
        self.app.push_screen(JobScreen(job_id))

    @work
    async def action_reboot(self) -> None:
        host = self.current_host()
        if host is None or not await self.app.push_screen_wait(ConfirmScreen(
            f"{host['hostname']} ({host['ip_address'] or '-'})\n\n서버를 재부팅합니다. 실행 중인 서비스가 "
            "모두 중단됩니다.\n실행하시겠습니까?")):
            return
        try:
            job_id = await self.app.client.reboot(host["id"])
        except ApiError as exc:
            self.notify(str(exc), severity="error", markup=False)
            return
        self.app.push_screen(JobScreen(job_id))

    @work
    async def action_host(self, action: str) -> None:
        host = self.current_host()
        if host is None:
            return
        label = ACTIONS[action]
        if action != "inventory" and not await self.app.push_screen_wait(
            ConfirmScreen(f"{host['hostname']} ({host['ip_address'] or '-'})\n\n{label} 하시겠습니까?")
        ):
            return
        try:
            await self.app.client.action(host["id"], action)
        except ApiError as exc:
            self.notify(str(exc), severity="error", markup=False)
            return
        self.notify(f"{host['hostname']}: {label} 완료", markup=False)
        self.action_reload()


class HostsScreen(ActionScreen):
    BINDINGS = [
        Binding("space", "mark", "선택"),
        Binding("m", "mark_all", "모두"),
        Binding("b", "campaign", "일괄 배포"),
        Binding("g", "campaigns", "배포 목록"),
        Binding("j", "jobs", "작업 이력"),
        Binding("s", "snapshots", "스냅샷"),
        Binding("l", "audit", "감사 로그"),
        Binding("c", "account", "계정"),
        Binding("q", "app.quit", "종료"),
        # 키는 그대로 동작하지만 하단 안내가 넘치지 않도록 서버 상세 화면에서만 표시한다.
        Binding("e", "reboot", "재부팅", show=False),
        Binding("i", "host('inventory')", "인벤토리 수집", show=False),
        Binding("t", "host('reset-token')", "토큰 초기화", show=False),
        Binding("x", "host('retire')", "폐기", show=False),
        Binding("r", "reload", "새로고침", show=False),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.hosts: dict[str, dict] = {}
        # 검색어를 바꿔도 선택이 유지되도록 서버 정보를 따로 보관한다.
        self.marked: dict[str, dict] = {}

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield Static(id="summary", markup=False)
        yield Input(placeholder="/ 검색: 호스트명, IP, OS", id="search")
        yield DataTable(cursor_type="row", zebra_stripes=True)
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one(DataTable)
        table.add_columns("선택", "연결", "상태", "호스트명", "IP", "OS", "패키지", "재부팅", "마지막 연락")
        table.focus()
        self.load()
        self.set_interval(self.app.refresh_seconds, self.load)

    def current_host(self) -> dict | None:
        table = self.query_one(DataTable)
        if not table.row_count:
            return None
        return self.hosts.get(table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value)

    def action_reload(self) -> None:
        self.load()

    @on(Input.Changed)
    def search_changed(self) -> None:
        self.load()

    @work(exclusive=True)
    async def load(self) -> None:
        summary = self.query_one("#summary", Static)
        try:
            hosts = await self.app.client.hosts(self.query_one(Input).value.strip())
        except ApiError as exc:
            # 오래된 목록을 최신 상태로 오해하지 않도록 오류를 계속 표시한다.
            summary.update(Text(f"갱신 실패, 아래 목록은 이전 정보입니다. {exc}", "bold red"))
            return
        self.hosts = {host["id"]: host for host in hosts}
        self.show()

    def show(self) -> None:
        hosts = list(self.hosts.values())
        active = [host for host in hosts if host["status"] != "retired"]
        online = sum(host["online"] for host in active)
        self.query_one("#summary", Static).update(
            f"선택 {len(self.marked)}  |  서버 {len(active)}  |  온라인 {online}  |  오프라인 {len(active) - online}  |  "
            f"승인 대기 {sum(host['status'] == 'pending' for host in active)}  |  "
            f"재부팅 필요 {sum(host['reboot_required'] is True for host in active)}"
        )
        fill(self.query_one(DataTable), [
            (host["id"], [
                Text("✔", "bold green") if host["id"] in self.marked else "",
                Text("● 온라인", "green") if host["online"] else Text("○ 오프라인", "red"),
                Text(*STATUS[host["status"]]), Text(host["hostname"]),
                Text(host["ip_address"] or "-"), os_text(host), str(host["package_count"]),
                reboot_text(host), local_time(host["last_seen_at"]),
            ]) for host in hosts
        ])

    @on(DataTable.RowSelected)
    def open_host(self) -> None:
        if host := self.current_host():
            self.app.push_screen(HostScreen(host))

    def action_mark(self) -> None:
        host = self.current_host()
        if host is None:
            return
        if self.marked.pop(host["id"], None) is None:
            if host["status"] != "approved":
                self.notify("승인된 서버만 선택할 수 있습니다", severity="warning")
                return
            self.marked[host["id"]] = host
        self.show()
        self.query_one(DataTable).action_cursor_down()

    def action_mark_all(self) -> None:
        """화면에 보이는 서버를 모두 선택한다. 이미 모두 선택했으면 해제한다."""
        shown = {key: host for key, host in self.hosts.items() if host["status"] == "approved"}
        if shown.keys() <= self.marked.keys():
            self.marked = {key: host for key, host in self.marked.items() if key not in shown}
        else:
            self.marked.update(shown)
        self.show()

    @work
    async def action_campaign(self) -> None:
        if not self.marked:
            self.notify("먼저 space로 서버를 선택하십시오", severity="warning")
            return
        try:
            snapshots = await self.app.client.snapshots()
            hosts = sorted(self.marked.values(), key=lambda host: host["hostname"])
            request = await self.app.push_screen_wait(CampaignPlanScreen(hosts, snapshots))
            if request is None:
                return
            campaign_id = await self.app.client.create_campaign(request)
        except ApiError as exc:
            self.notify(str(exc), severity="error", markup=False)
            return
        self.marked.clear()
        self.show()
        self.app.push_screen(CampaignScreen(campaign_id))

    def action_campaigns(self) -> None:
        self.app.push_screen(CampaignsScreen())

    def action_jobs(self) -> None:
        self.app.push_screen(JobsScreen())

    def action_snapshots(self) -> None:
        self.app.push_screen(SnapshotsScreen())

    def action_audit(self) -> None:
        self.app.push_screen(AuditScreen())

    @work
    async def action_account(self) -> None:
        try:
            session = await self.app.client.session()
        except ApiError as exc:
            self.notify(str(exc), severity="error", markup=False)
            return
        self.app.push_screen(AccountScreen(session))


class HostScreen(ActionScreen):
    BINDINGS = [Binding("j", "jobs", "작업 이력"), Binding("escape", "app.pop_screen", "뒤로")]

    def __init__(self, host: dict) -> None:
        super().__init__()
        self.host = host

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static(id="info", markup=False)
        yield Input(placeholder="/ 패키지 검색", id="search")
        yield DataTable(cursor_type="row", zebra_stripes=True)
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = self.host["hostname"]
        table = self.query_one(DataTable)
        table.add_columns("패키지", "버전", "아키텍처")
        table.focus()
        self.load()

    def action_jobs(self) -> None:
        self.app.push_screen(JobsScreen(self.host))

    def current_host(self) -> dict:
        return self.host

    def action_reload(self) -> None:
        self.load()

    @on(Input.Changed)
    def search_changed(self) -> None:
        self.load()

    @work(exclusive=True)
    async def load(self) -> None:
        info = self.query_one("#info", Static)
        try:
            self.host = host = await self.app.client.host(self.host["id"])
            packages = await self.app.client.packages(host["id"], self.query_one(Input).value.strip())
        except ApiError as exc:
            info.update(Text(f"조회 실패: {exc}", "bold red"))
            return
        repos = ", ".join(repo["id"] for repo in host["repos"] if repo["enabled"]) or "-"
        info.update(Text.assemble(
            f"호스트명  {host['hostname']} ({host['ip_address'] or '-'})   ",
            "상태  ", STATUS[host["status"]], "\n",
            "OS        ", os_text(host), f"   {host['arch']}   커널 {host['kernel'] or '-'}\n",
            "재부팅    ", reboot_text(host), f"   근거: {host['reboot_reason'] or '-'}\n",
            f"Agent     {host['agent_version']}   마지막 연락 {local_time(host['last_seen_at'])}   "
            f"인벤토리 {local_time(host['inventory_at'])}\n",
            f"활성 repo {repos}",
        ))
        fill(self.query_one(DataTable), [
            (str(index), [
                Text(p["name"]),
                Text((f"{p['epoch']}:" if p["epoch"] else "") + f"{p['version']}-{p['release']}"),
                Text(p["arch"]),
            ]) for index, p in enumerate(packages)
        ])


class AuditScreen(Screen):
    BINDINGS = [
        Binding("slash", "search", "검색"), Binding("n", "older", "이전 기록"),
        Binding("r", "reload", "처음부터"), Binding("escape", "app.pop_screen", "뒤로"),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.logs: list[dict] = []

    def compose(self) -> ComposeResult:
        yield Header()
        yield Input(placeholder="/ 검색: 작업자, 작업, 호스트명, 결과, IP", id="search")
        yield DataTable(cursor_type="row", zebra_stripes=True)
        yield Static(id="info", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = "감사 로그"
        table = self.query_one(DataTable)
        table.add_columns("시각", "작업자", "작업", "이름", "결과", "접속 IP")
        table.focus()
        self.load()

    def action_search(self) -> None:
        self.query_one(Input).focus()

    def action_reload(self) -> None:
        self.load()

    def action_older(self) -> None:
        if self.logs:
            self.load(self.logs[-1]["id"])

    @on(Input.Changed)
    def search_changed(self) -> None:
        self.load()

    @on(Input.Submitted)
    def search_done(self) -> None:
        self.query_one(DataTable).focus()

    @on(DataTable.RowHighlighted)
    def show_detail(self) -> None:
        """표에서 잘릴 수 있는 내용까지 모두 보여 준다."""
        row = self.query_one(DataTable).cursor_row
        # 목록을 바꾸는 동안에는 커서가 이전 목록의 위치일 수 있다.
        item = self.logs[row] if 0 <= row < len(self.logs) else None
        self.query_one("#info", Static).update(
            f"번호 {item['id']}   대상 {item['target']}\n결과 {item['detail'].get('status', '-')}" if item else "")

    @work(exclusive=True)
    async def load(self, before: int | None = None) -> None:
        try:
            logs = await self.app.client.audit(self.query_one(Input).value.strip(), before)
        except ApiError as exc:
            self.notify(str(exc), severity="error", markup=False)
            return
        if before and not logs:
            self.notify("더 오래된 기록이 없습니다")
            return
        self.logs = logs
        fill(self.query_one(DataTable), [
            (str(item["id"]), [
                local_time(item["created_at"]), Text(item["actor"]), Text(item["action"]),
                Text(item["detail"].get("hostname", "-")), Text(item["detail"].get("status", "-")),
                Text(item["source_ip"] or "-"),
            ]) for item in logs
        ])
        self.show_detail()


class PatchApp(App):
    TITLE = "OS Patch Server"
    ENABLE_COMMAND_PALETTE = False
    CSS = """
    #summary, #info { height: auto; padding: 0 1; background: $panel; }
    DataTable { height: 1fr; }
    ConfirmScreen, PlanScreen, CampaignPlanScreen, LoginScreen, AccountScreen { align: center middle; }
    #dialog { width: 76; max-height: 100%; height: auto; padding: 1 2; border: thick $warning; background: $surface; }
    #dialog Horizontal { height: auto; margin-top: 1; align-horizontal: right; }
    #dialog Button { margin-left: 2; }
    #dialog SelectionList { height: auto; max-height: 6; }
    #events { height: auto; max-height: 11; padding: 0 1; }
    """

    def __init__(self, client: AdminClient, refresh_seconds: int) -> None:
        super().__init__()
        self.client = client
        self.refresh_seconds = refresh_seconds

    def on_mount(self) -> None:
        self.client.on_login_required = self.require_login
        self.push_screen(HostsScreen())

    def require_login(self) -> None:
        """로그인 화면을 한 번만 띄운다. 보던 화면은 그대로 두고 로그인한 뒤 이어서 쓴다."""
        if not any(isinstance(screen, LoginScreen) for screen in self.screen_stack):
            self.title = self.TITLE
            self.push_screen(LoginScreen(), self.logged_in)

    @work
    async def logged_in(self, _: None) -> None:
        try:
            self.title = f"{self.TITLE} ({(await self.client.session())['username']})"
        except ApiError as exc:
            self.notify(str(exc), severity="error", markup=False)
            return
        for screen in self.screen_stack:
            for name in ("load", "action_load"):
                if loader := getattr(screen, name, None):
                    loader()
                    break

    async def on_unmount(self) -> None:
        await self.client.close()
