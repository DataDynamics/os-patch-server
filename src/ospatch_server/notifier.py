import asyncio
import uuid
from collections import defaultdict


class Notifier:
    """long-poll 중인 Agent를 깨운다. API 프로세스가 하나라는 전제로 동작한다."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._waiters: dict[uuid.UUID, set[asyncio.Event]] = defaultdict(set)

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self, host_id: uuid.UUID) -> asyncio.Event:
        event = asyncio.Event()
        self._waiters[host_id].add(event)
        return event

    def unsubscribe(self, host_id: uuid.UUID, event: asyncio.Event) -> None:
        waiters = self._waiters.get(host_id)
        if waiters:
            waiters.discard(event)
            if not waiters:
                del self._waiters[host_id]

    def notify(self, host_id: uuid.UUID) -> None:
        """worker thread에서 호출해도 안전하다."""
        if self._loop:
            self._loop.call_soon_threadsafe(self._wake, host_id)

    def _wake(self, host_id: uuid.UUID) -> None:
        for event in self._waiters.get(host_id, ()):
            event.set()
