from datetime import datetime

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Static

# 갱신(exclusive)은 같은 그룹의 이전 작업을 취소한다. 확인 창의 응답을 기다리는 작업까지 취소하지 않도록 그룹을 나눈다.
LOAD = "load"


def local_time(value: str | None) -> str:
    return datetime.fromisoformat(value).astimezone().strftime("%m-%d %H:%M:%S") if value else "-"


def fill(table: DataTable, rows: list[tuple[str, list]]) -> None:
    """선택한 행과 스크롤 위치를 유지하면서 내용을 바꾼다."""
    selected = None
    if table.row_count:
        selected = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
    scroll_y = table.scroll_y
    table.clear()
    for key, cells in rows:
        table.add_row(*cells, key=key)
    keys = [key for key, _ in rows]
    if selected in keys:
        table.move_cursor(row=keys.index(selected), scroll=False)
        table.scroll_to(y=scroll_y, animate=False)


class ConfirmScreen(ModalScreen[bool]):
    BINDINGS = [Binding("escape", "dismiss(False)", "취소")]

    def __init__(self, message: str) -> None:
        super().__init__()
        self.message = message

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(self.message, markup=False)
            with Horizontal():
                yield Button("취소", id="no")
                yield Button("실행", id="yes", variant="error")

    @on(Button.Pressed)
    def pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")
