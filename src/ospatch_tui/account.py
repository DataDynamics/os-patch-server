"""로그인과 본인 계정 화면."""
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static

from .client import ApiError

ROLES = {"viewer": "조회", "operator": "작업 생성", "approver": "승인과 실행", "admin": "서버 관리"}


class LoginScreen(ModalScreen[None]):
    BINDINGS = [Binding("escape", "app.quit", "종료")]

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static("OS Patch Server 로그인")
            yield Input(placeholder="계정", id="username", max_length=100)
            yield Input(placeholder="비밀번호", id="password", password=True, max_length=200)
            yield Static(id="error", markup=False)
            with Horizontal():
                yield Button("종료", id="no")
                yield Button("로그인", id="yes", variant="primary")

    @on(Input.Submitted, "#username")
    def next_field(self) -> None:
        self.query_one("#password").focus()

    @on(Button.Pressed, "#no")
    def leave(self) -> None:
        self.app.exit()

    @on(Button.Pressed, "#yes")
    @on(Input.Submitted, "#password")
    def submit(self) -> None:
        self.send()

    @work(exclusive=True)
    async def send(self) -> None:
        password = self.query_one("#password", Input)
        try:
            await self.app.client.login(
                self.query_one("#username", Input).value.strip(), password.value)
        except ApiError as exc:
            self.query_one("#error", Static).update(str(exc))
            password.value = ""
            password.focus()
            return
        self.dismiss()


class AccountScreen(ModalScreen[None]):
    BINDINGS = [Binding("escape", "dismiss", "닫기")]

    def __init__(self, session: dict) -> None:
        super().__init__()
        self.session = session

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            if not self.session["login"]:
                yield Static("계정이 없어 로그인 없이 쓰고 있습니다.\n\n"
                             "계정을 만들려면 Patch Server에서 bin/server-user.sh add를 실행하십시오.",
                             markup=False)
                with Horizontal():
                    yield Button("닫기", id="no")
                return
            roles = ", ".join(f"{role}({ROLES.get(role, role)})" for role in self.session["roles"])
            yield Static(f"계정  {self.session['username']}\n역할  {roles}\n\n비밀번호 변경", markup=False)
            yield Input(placeholder="현재 비밀번호", id="current", password=True, max_length=200)
            yield Input(placeholder="새 비밀번호 (8자 이상)", id="new", password=True, max_length=200)
            yield Input(placeholder="새 비밀번호 확인", id="again", password=True, max_length=200)
            yield Static(id="error", markup=False)
            with Horizontal():
                yield Button("닫기", id="no")
                yield Button("로그아웃", id="logout")
                yield Button("비밀번호 변경", id="yes", variant="primary")

    @on(Button.Pressed, "#no")
    def leave(self) -> None:
        self.dismiss()

    @on(Button.Pressed, "#logout")
    @work(exclusive=True)
    async def logout(self) -> None:
        try:
            await self.app.client.logout()
        except ApiError as exc:
            self.query_one("#error", Static).update(str(exc))
            return
        self.dismiss()
        self.app.require_login()

    @on(Button.Pressed, "#yes")
    @on(Input.Submitted, "#again")
    def submit(self) -> None:
        self.send()

    @work(exclusive=True)
    async def send(self) -> None:
        current, new, again = (self.query_one(name, Input).value for name in ("#current", "#new", "#again"))
        error = self.query_one("#error", Static)
        if new != again:
            error.update("새 비밀번호가 서로 다릅니다")
            return
        try:
            await self.app.client.change_password(current, new)
        except ApiError as exc:
            error.update(str(exc))
            return
        self.app.notify("비밀번호를 바꿨습니다")
        self.dismiss()
