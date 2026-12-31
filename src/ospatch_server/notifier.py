import asyncio
from collections import defaultdict


class Notifier:
    """long-poll 중인 Agent를 깨운다. API 프로세스가 하나라는 전제로 동작한다."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._waiters: dict[str, set[asyncio.Event]] = defaultdict(set)
        self._closed = False

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self, host_id: str) -> asyncio.Event:
        event = asyncio.Event()
        if self._closed:
            # 종료 중에 다시 접속한 Agent를 기다리게 하면 강제로 끊긴다.
            event.set()
        self._waiters[host_id].add(event)
        return event

    def unsubscribe(self, host_id: str, event: asyncio.Event) -> None:
        waiters = self._waiters.get(host_id)
        if waiters:
            waiters.discard(event)
            if not waiters:
                del self._waiters[host_id]

    def notify(self, host_id: str) -> None:
        """worker thread에서 호출해도 안전하다."""
        if self._loop:
            self._loop.call_soon_threadsafe(self._wake, host_id)

    def close(self) -> None:
        """종료할 때 대기 중인 poll을 모두 정상 응답으로 끝낸다."""
        if self._loop:
            self._loop.call_soon_threadsafe(self._wake_all)

    def _wake_all(self) -> None:
        self._closed = True
        for host_id in list(self._waiters):
            self._wake(host_id)

    def _wake(self, host_id: str) -> None:
        for event in self._waiters.get(host_id, ()):
            event.set()
