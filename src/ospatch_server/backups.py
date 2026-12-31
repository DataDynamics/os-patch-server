"""백업과 복구. 백업 파일에는 DB와 config.yaml이 들어가며 repo/의 RPM은 들어가지 않는다."""
import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tarfile
import tempfile
from contextlib import closing
from datetime import datetime
from pathlib import Path

from . import __version__, db as dbm, jobs, snapshots
from .service import APPROVED, audit, timestamp

DB_NAME, CONFIG_NAME, MANIFEST_NAME = "ospatch.db", "config.yaml", "manifest.json"
NAME = re.compile(r"ospatch-\d{8}-\d{6}\.(tar\.gz|db)")


class BackupError(Exception):
    pass


def _sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _sync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def create(db_path: Path, config_path: Path, directory: Path, keep: int | None = None) -> Path:
    """실행 중에도 쓸 수 있다. 완성된 파일만 최종 이름을 갖는다."""
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = directory / f"ospatch-{datetime.now():%Y%m%d-%H%M%S}.tar.gz"
    with tempfile.TemporaryDirectory(prefix=".backup-", dir=directory) as name:
        work = Path(name)
        dbm.backup(db_path, work / DB_NAME)
        shutil.copyfile(config_path, work / CONFIG_NAME)
        (work / MANIFEST_NAME).write_text(json.dumps({
            "version": __version__, "created_at": timestamp(),
            "sha256": {item: _sha256(work / item) for item in (DB_NAME, CONFIG_NAME)},
        }, indent=2), encoding="utf-8")
        temp = work / "archive"
        with tarfile.open(temp, "w:gz") as tar:
            for item in (MANIFEST_NAME, CONFIG_NAME, DB_NAME):
                tar.add(work / item, item)
        temp.chmod(0o600)
        _sync(temp)
        os.replace(temp, target)
        _sync(directory)
    if keep:
        ours = sorted(path for path in directory.iterdir() if NAME.fullmatch(path.name))
        for old in ours[:-keep]:
            old.unlink()
    return target


def _unpack(source: Path, work: Path) -> Path | None:
    """검증한 DB를 work에 꺼내고, 백업에 설정이 있으면 그 경로를 돌려준다."""
    if source.suffix == ".db":  # 0.5.0까지의 백업
        shutil.copyfile(source, work / DB_NAME)
        return None
    try:
        with tarfile.open(source, "r:gz") as tar:
            manifest = json.load(tar.extractfile(MANIFEST_NAME))
            for item in (DB_NAME, CONFIG_NAME):
                with tar.extractfile(item) as member, (work / item).open("wb") as out:
                    shutil.copyfileobj(member, out)
                if _sha256(work / item) != manifest["sha256"][item]:
                    raise BackupError(f"백업 파일이 손상되었습니다: {item}")
    except (tarfile.TarError, EOFError, KeyError, ValueError, TypeError, AttributeError) as exc:
        raise BackupError(f"백업 파일을 읽을 수 없습니다: {exc}") from exc
    return work / CONFIG_NAME


def config_text(source: Path) -> str:
    """백업에 들어 있는 config.yaml의 내용."""
    with tempfile.TemporaryDirectory() as name:
        config = _unpack(source, Path(name))
        if config is None:
            raise BackupError("이 백업에는 설정 파일이 없습니다")
        return config.read_text(encoding="utf-8")


def _check(path: Path) -> None:
    try:
        with closing(sqlite3.connect(path)) as db:
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise BackupError("백업한 DB가 손상되었습니다")
            db.execute("SELECT 1 FROM hosts, jobs, audit_logs LIMIT 1")
    except sqlite3.Error as exc:
        raise BackupError(f"OS Patch Server의 DB가 아니거나 손상되었습니다: {exc}") from exc


def _settle(db: sqlite3.Connection, source: Path, actor: str) -> dict:
    """백업 이후의 일을 알 수 없으므로, 복구하자마자 패치나 재부팅이 저절로 시작되지 않게 한다."""
    unfinished = db.execute(
        f"SELECT id FROM jobs WHERE state NOT IN {jobs.FINAL_SQL}").fetchall()
    for job in unfinished:
        jobs.settle_restored(db, job["id"])
    paused = db.execute(
        "UPDATE campaigns SET state = 'PAUSED', message = ? WHERE state = 'RUNNING'",
        ("DB를 복구하면서 일시 중단했습니다. 서버 상태를 확인한 뒤 재개하십시오",)).rowcount
    db.execute("UPDATE hosts SET inventory_requested_at = ? WHERE status = ?", (timestamp(), APPROVED))
    audit(db, actor, "server.restore", source.name[:200], None, hostname="-",
          status=f"jobs {len(unfinished)}, campaigns {paused}")
    return {"jobs": len(unfinished), "campaigns": paused}


def _save_current(files: list[Path], directory: Path) -> Path | None:
    existing = [path for path in files if path.exists()]
    if not existing:
        return None
    directory.mkdir(parents=True, mode=0o700)
    for path in existing:
        shutil.copy2(path, directory / path.name)
        _sync(directory / path.name)
    _sync(directory)
    return directory


def restore(source: Path, db_path: Path, repo_root: Path, saved_root: Path, actor: str,
            config_path: Path | None = None) -> dict:
    """Server를 멈춘 상태에서 실행한다. config_path를 주면 백업의 설정으로 바꾼다."""
    db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    repo_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (repo_root / ".lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BackupError("RPM 반입 또는 삭제 작업이 진행 중입니다") from None
        with tempfile.TemporaryDirectory(prefix=".restore-", dir=db_path.parent) as name:
            work = Path(name)
            restored = work / DB_NAME
            config = _unpack(source, work)
            if config_path and config is None:
                raise BackupError("이 백업에는 설정 파일이 없습니다")
            _check(restored)
            dbm.migrate(restored)
            database = dbm.Database(restored)
            try:
                with database.write() as db:
                    summary = _settle(db, source, actor)
                    ready = snapshots.list_ready(db)
            finally:
                database.close()
            # WAL 없이 파일 하나로 만들어야 이름만 바꿔 교체할 수 있다.
            with closing(sqlite3.connect(restored)) as db:
                db.execute("PRAGMA journal_mode = DELETE")
            restored.chmod(0o600)
            _sync(restored)

            wal = [db_path.with_name(db_path.name + suffix) for suffix in ("-wal", "-shm")]
            files = [db_path, *wal, *([config_path] if config_path else [])]
            saved = _save_current(files, saved_root / f"replaced-{datetime.now():%Y%m%d-%H%M%S-%f}")
            # 이전 DB의 WAL이 남으면 새 DB에 잘못 적용되므로 먼저 지운다.
            for path in wal:
                path.unlink(missing_ok=True)
            os.replace(restored, db_path)
            _sync(db_path.parent)
            if config_path:
                temp = config_path.with_name(config_path.name + ".tmp")
                shutil.copyfile(config, temp)
                # 다른 OS 계정도 TUI를 실행하려면 읽을 수 있어야 한다. 설정에는 비밀값이 없다.
                temp.chmod(config_path.stat().st_mode & 0o777 if config_path.exists() else 0o644)
                _sync(temp)
                os.replace(temp, config_path)
    missing = [item["id"] for item in ready if not (repo_root / "snapshots" / item["id"]).is_dir()]
    return {**summary, "saved": saved, "missing_snapshots": missing}
