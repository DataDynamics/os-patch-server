"""SQLite 접근. EL9의 SQLite 3.34에서도 동작하도록 STRICT와 RETURNING은 쓰지 않는다."""
import os
import sqlite3
import threading
from contextlib import closing, contextmanager
from pathlib import Path

MIGRATIONS = Path(__file__).parent / "migrations"


class DatabaseError(Exception):
    pass


def _connect(path: Path) -> sqlite3.Connection:
    # mode=rw: 경로가 틀렸을 때 빈 DB를 새로 만들지 않는다.
    db = sqlite3.connect(
        f"{path.resolve().as_uri()}?mode=rw", uri=True, timeout=30, isolation_level=None,
        # 연결을 동시에 공유하지는 않지만, 연 스레드와 닫는 스레드가 다를 수 있다.
        check_same_thread=False,
    )
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    # 정전 시에도 완료된 이력을 잃지 않도록 커밋마다 디스크에 기록한다.
    db.execute("PRAGMA synchronous = FULL")
    return db


def _migrations() -> list[tuple[int, str]]:
    return [
        (int(path.name.split("_")[0]), path.read_text(encoding="utf-8"))
        for path in sorted(MIGRATIONS.glob("*.sql"))
    ]


def _version(db: sqlite3.Connection) -> int:
    return db.execute("PRAGMA user_version").fetchone()[0]


def migrate(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # 토큰 해시와 이력이 있으므로 소유자만 읽을 수 있게 만든다.
    os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
    with closing(_connect(path)) as db:
        db.execute("PRAGMA journal_mode = WAL")
        # 테이블을 다시 만드는 변경이 있어 검사를 미루고, 커밋하기 전에 전체를 확인한다.
        db.execute("PRAGMA foreign_keys = OFF")
        current = _version(db)
        steps = _migrations()
        if current > steps[-1][0]:
            raise DatabaseError(f"DB 버전({current})이 프로그램보다 새롭습니다. 프로그램을 업데이트하십시오")
        for number, sql in steps:
            if number > current:
                try:
                    db.executescript(
                        f"BEGIN IMMEDIATE;\n{sql}\nPRAGMA user_version = {number};")
                    if db.execute("PRAGMA foreign_key_check").fetchone():
                        raise DatabaseError(f"DB 변환 {number}단계에서 참조가 맞지 않아 되돌립니다")
                    db.execute("COMMIT")
                except (sqlite3.Error, DatabaseError):
                    if db.in_transaction:
                        db.execute("ROLLBACK")
                    raise


def backup(path: Path, target: Path) -> None:
    """실행 중에도 일관된 사본을 만든다. 완성된 파일만 최종 이름을 갖는다."""
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = target.with_name(target.name + ".tmp")
    temp.unlink(missing_ok=True)
    os.close(os.open(temp, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600))
    try:
        with closing(_connect(path)) as source, closing(_connect(temp)) as copy:
            source.backup(copy)
            # 사본 하나만 옮기면 되도록 WAL 파일이 필요 없는 형식으로 바꾼다.
            copy.execute("PRAGMA journal_mode = DELETE")
            result = copy.execute("PRAGMA integrity_check").fetchone()[0]
            if result != "ok":
                raise DatabaseError(f"백업 무결성 검사 실패: {result}")
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)


class Database:
    def __init__(self, path: Path) -> None:
        self._path = path
        # SQLite의 잠금 대기는 재시도 방식이라 특정 요청이 오래 밀릴 수 있어 먼저 줄을 세운다.
        self._write_lock = threading.Lock()
        # 연결을 하나 열어 두어 요청이 끝날 때마다 WAL이 정리되는 비용을 없앤다.
        self._keeper = _connect(path)
        expected = _migrations()[-1][0]
        if _version(self._keeper) != expected:
            self._keeper.close()
            raise DatabaseError("DB 스키마 버전이 맞지 않습니다. bin/server-start.sh로 실행하십시오")

    @contextmanager
    def _transaction(self, begin: str):
        with closing(_connect(self._path)) as db:
            db.execute(begin)
            try:
                yield db
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")

    def read(self):
        return self._transaction("BEGIN")

    @contextmanager
    def write(self):
        """쓰기 잠금을 먼저 얻으므로 조회 후 수정하는 과정에 다른 쓰기가 끼어들지 못한다."""
        with self._write_lock, self._transaction("BEGIN IMMEDIATE") as db:
            yield db

    def close(self) -> None:
        self._keeper.close()
