import threading


class Presence:
    """Agent의 마지막 연락 정보를 메모리에 모은다. poll마다 DB에 쓰는 부하를 줄인다."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._latest: dict[str, dict] = {}
        self._dirty: set[str] = set()

    def touch(self, host_id: str, **fields) -> None:
        with self._lock:
            self._latest[host_id] = fields
            self._dirty.add(host_id)

    def get(self, host_id: str) -> dict:
        with self._lock:
            return dict(self._latest.get(host_id, {}))

    def last_seen(self) -> dict[str, str]:
        with self._lock:
            return {host_id: item["last_seen_at"] for host_id, item in self._latest.items()}

    def take_dirty(self) -> dict[str, dict]:
        with self._lock:
            taken = {host_id: self._latest[host_id] for host_id in self._dirty}
            self._dirty.clear()
            return taken

    def restore(self, host_ids) -> None:
        """저장에 실패한 항목을 다음 저장 대상으로 되돌린다."""
        with self._lock:
            self._dirty.update(host_ids)
