"""백업과 복구 테스트."""
import shutil
import sqlite3
import tarfile

import pytest
from test_campaigns import PLAN, Fleet
from test_jobs import CHANGE, result

from ospatch_server import backups, db as dbm, jobs, service

CONFIG = "server:\n  port: 12345\n"


@pytest.fixture
def place(tmp_path):
    (tmp_path / "config.yaml").write_text(CONFIG)
    fleet = Fleet(tmp_path / "db" / "t.db", count=3)
    fleet.root = tmp_path
    fleet.save = lambda **kw: backups.create(
        tmp_path / "db" / "t.db", tmp_path / "config.yaml", tmp_path / "backup", **kw)
    fleet.restore = lambda source, target="db/t.db", **kw: backups.restore(
        source, tmp_path / target, tmp_path / "repo", tmp_path / "saved", "os:root", **kw)
    yield fleet
    fleet.database.close()


def reopen(fleet, target="db/t.db"):
    fleet.database.close()
    fleet.database = dbm.Database(fleet.root / target)


def test_round_trip_discards_later_changes(place):
    plan = place.finish_plan()
    source = place.save()
    assert source.stat().st_mode & 0o777 == 0o600
    place.write(service.host_action, place.ids[1], "retire", "kim", None)
    summary = place.restore(source)
    reopen(place)
    assert summary["jobs"] == 0 and place.job(plan)["changes"]
    with place.database.read() as db:
        assert service.get_host(db, place.ids[1])["status"] == "approved"
        assert db.execute("SELECT count(*) FROM hosts WHERE inventory_requested_at IS NULL").fetchone()[0] == 0
        assert service.list_audit(db, 1)[0]["action"] == "server.restore"
    # 교체하기 전의 DB는 WAL까지 보관되어 그대로 열 수 있다.
    old = sqlite3.connect(summary["saved"] / "t.db")
    assert old.execute("SELECT count(*) FROM hosts WHERE status = 'retired'").fetchone()[0] == 1
    old.close()
    assert not list((place.root / "db").glob(".restore-*"))


def idle(place):
    return next(i for i in place.ids if i not in place.active())


def test_nothing_starts_by_itself_after_restore(place):
    place.ready(canary=1, pause_after_canary=False)
    canary = place.active()[0]
    sent = place.write(jobs.dispatch, canary, [], True)["id"]
    place.report(sent, "PRECHECK", token=place.tokens[canary])
    silent = place.write(jobs.create_plan, idle(place), PLAN, "kim", None, 60)
    place.write(jobs.dispatch, idle(place), [], True)
    place.restore(place.save())
    reopen(place)
    assert place.state == "PAUSED" and place.active() == [canary]
    assert place.job(sent)["state"] == "UNKNOWN"
    assert place.job(silent)["failure_code"] == "SERVER_RESTORED"
    assert place.advance() == [] and place.state == "PAUSED"
    assert all(place.write(jobs.dispatch, host_id, [sent], True) is None for host_id in place.ids)
    # 설치는 Server와 관계없이 계속되므로, 늦게 도착한 결과로 이력을 바로잡는다.
    place.report(sent, "INSTALLING", start=2, result=result(changes=[CHANGE]), token=place.tokens[canary])
    assert place.job(sent)["state"] == "SUCCEEDED" and len(place.job(sent)["changes"]) == 1
    place.report(sent, result=result(success=False), token=place.tokens[canary])
    assert place.job(sent)["state"] == "SUCCEEDED" and place.advance() == [] and place.state == "PAUSED"


def test_pending_job_is_cancelled(place):
    plan = place.plan()
    place.restore(place.save())
    reopen(place)
    assert place.job(plan)["state"] == "CANCELLED"


def test_new_server_with_config(place):
    source = place.save()
    config = place.root / "new.yaml"
    assert backups.config_text(source) == CONFIG
    summary = place.restore(source, "new/deep/t.db", config_path=config)
    assert summary["saved"] is None and config.read_text() == CONFIG
    assert config.stat().st_mode & 0o777 == 0o644
    reopen(place, "new/deep/t.db")
    assert place.job  # 새 위치에서 열린다


def test_old_format_and_old_schema(place, tmp_path):
    old = tmp_path / "ospatch-20260101-000000.db"
    dbm.backup(tmp_path / "db" / "t.db", old)
    db = sqlite3.connect(old)
    db.executescript("DROP TRIGGER campaigns_report; DROP TRIGGER jobs_report; DROP TRIGGER jobs_report_late;"
                     "DROP TABLE report_queue; DROP TABLE reports; PRAGMA user_version = 5;")
    db.close()
    place.restore(old)
    reopen(place)
    with pytest.raises(backups.BackupError):
        place.restore(old, config_path=tmp_path / "config.yaml")


def test_missing_snapshot_is_reported(place):
    from test_campaigns import snapshots
    info = {"id": "r9", "kind": "mirror", "os_id": "rocky", "os_major": "9", "arch": "x86_64",
            "repos": ["base"], "package_count": 1, "size_bytes": 1, "has_advisories": False}
    place.write(snapshots.add, info, [], "kim")
    source = place.save()
    assert place.restore(source)["missing_snapshots"] == ["r9"]
    (place.root / "repo/snapshots/r9").mkdir(parents=True)
    assert place.restore(source)["missing_snapshots"] == []


@pytest.mark.parametrize("damage", ["truncate", "flip", "text", "other-db", "not-db", "newer", "no-member"])
def test_bad_backup_changes_nothing(place, tmp_path, damage):
    source, bad = place.save(), tmp_path / "bad.tar.gz"
    data = source.read_bytes()
    if damage == "truncate":
        bad.write_bytes(data[:len(data) // 2])
    elif damage == "flip":
        bad.write_bytes(data[:-3000] + bytes([data[-3000] ^ 0xFF]) + data[-2999:])
    elif damage == "text":
        bad.write_text("hello")
    elif damage == "no-member":
        with tarfile.open(bad, "w:gz") as tar:
            tar.add(tmp_path / "config.yaml", "config.yaml")
    else:
        bad = tmp_path / "bad.db"
        if damage == "not-db":
            bad.write_bytes(b"x" * 9000)
        else:
            db = sqlite3.connect(bad)
            db.execute("CREATE TABLE x (a)")
            db.close()
            if damage == "newer":
                shutil.copy(tmp_path / "db/t.db", bad)
                db = sqlite3.connect(bad)
                db.execute("PRAGMA user_version = 999")
                db.close()
    before = (tmp_path / "db/t.db").read_bytes()
    with pytest.raises((backups.BackupError, dbm.DatabaseError, OSError)):
        place.restore(bad)
    assert (tmp_path / "db/t.db").read_bytes() == before and not (tmp_path / "saved").exists()
    assert not list((tmp_path / "db").glob(".restore-*"))


def test_keep_removes_only_old_backups(place, tmp_path):
    folder = tmp_path / "backup"
    folder.mkdir()
    names = ["ospatch-20200101-000000.tar.gz", "ospatch-20210101-000000.db", "ospatch-20220101-000000.tar.gz"]
    for name in [*names, "memo.txt", "ospatch-important.tar.gz"]:
        (folder / name).touch()
    (folder / "replaced-20200101").mkdir()
    new = place.save(keep=2)
    assert {path.name for path in folder.iterdir()} == {
        names[2], new.name, "memo.txt", "ospatch-important.tar.gz", "replaced-20200101"}
