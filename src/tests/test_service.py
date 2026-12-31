"""DB와 업무 규칙 테스트. 표준 라이브러리만으로 실행된다."""
import sqlite3
import stat
import threading
import uuid
from ipaddress import ip_network

import pytest

from ospatch_server import db as dbm
from ospatch_server import service
from ospatch_server.presence import Presence


@pytest.fixture
def path(tmp_path):
    target = tmp_path / "data" / "t.db"
    dbm.migrate(target)
    return target


@pytest.fixture
def database(path):
    database = dbm.Database(path)
    yield database
    database.close()


def request(**extra):
    return {"machine_id": uuid.uuid4().hex, "hostname": "Web-01", "os_id": "rocky",
            "os_version": "9.4", "arch": "x86_64", "agent_version": "0.1.0", **extra}


def inventory(req, count=2):
    package = {"epoch": 0, "version": "1", "release": "1", "arch": "x86_64"}
    packages = [{"name": f"pkg{i}", **package} for i in range(count)]
    return {**req, "kernel": "5.14", "boot_id": "b", "reboot_required": True, "reboot_reason": "r",
            "repos": [{"id": "base", "name": "기본", "enabled": True, "url": ""}],
            "packages": packages + packages[:1]}


def enroll(database, req, **kwargs):
    with database.write() as db:
        return service.enroll(db, req, "10.0.0.5", **kwargs)


def act(database, host_id, action):
    with database.write() as db:
        service.host_action(db, host_id, action, "tester", None)


def test_migrate_is_repeatable_and_private(path):
    dbm.migrate(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_newer_database_is_rejected(path):
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version = 999")
    db.close()
    with pytest.raises(dbm.DatabaseError):
        dbm.migrate(path)
    with pytest.raises(dbm.DatabaseError):
        dbm.Database(path)


def test_close_from_another_thread(path):
    database, errors = dbm.Database(path), []

    def close():
        try:
            database.close()
        except sqlite3.Error as exc:
            errors.append(exc)

    thread = threading.Thread(target=close)
    thread.start()
    thread.join()
    assert errors == []


def test_failed_migration_rolls_back(tmp_path, monkeypatch):
    target = tmp_path / "bad.db"
    monkeypatch.setattr(dbm, "_migrations", lambda: [(1, "CREATE TABLE a (x); BROKEN;")])
    with pytest.raises(sqlite3.Error):
        dbm.migrate(target)
    db = sqlite3.connect(target)
    assert db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0
    assert db.execute("PRAGMA user_version").fetchone()[0] == 0
    db.close()


def test_lifecycle(database):
    req = request()
    first = enroll(database, req)
    assert first["status"] == "pending"
    with pytest.raises(service.ServiceError) as caught:
        enroll(database, req)
    assert caught.value.status == 409

    token, host_id = first["token"], first["host_id"]
    with pytest.raises(service.ServiceError) as caught, database.write() as db:
        service.save_inventory(db, token, inventory(req))
    assert caught.value.status == 403

    act(database, host_id, "approve")
    with database.read() as db:
        assert service.needs_inventory(service.poll(db, token, req["machine_id"]))
        with pytest.raises(service.ServiceError):
            service.poll(db, token, "0" * 32)
    with database.write() as db:
        service.save_inventory(db, token, inventory(req, 5))
    with database.write() as db:
        service.save_inventory(db, token, inventory(req))
    with database.read() as db:
        assert not service.needs_inventory(service.poll(db, token, req["machine_id"]))
        assert [p["name"] for p in service.list_packages(db, host_id)] == ["pkg0", "pkg1"]
    act(database, host_id, "inventory")
    with database.read() as db:
        assert service.needs_inventory(service.poll(db, token, req["machine_id"]))
        assert [p["name"] for p in service.list_packages(db, host_id, "PKG1")] == ["pkg1"]

    act(database, host_id, "reset-token")
    with pytest.raises(service.ServiceError) as caught, database.read() as db:
        service.poll(db, token, req["machine_id"])
    assert caught.value.status == 401
    assert enroll(database, req)["host_id"] == host_id
    act(database, host_id, "retire")
    with database.read() as db:
        actions = [row["action"] for row in service.list_audit(db, 100)]
    assert actions == ["host.retire", "host.enroll", "host.reset-token", "host.inventory",
                       "host.approve", "host.enroll"]


def test_presence_and_list(database):
    req = request()
    host_id = enroll(database, req)["host_id"]
    presence = Presence()
    with database.read() as db:
        assert not service.list_hosts(db, presence, 120)[0]["online"]
    seen = {"last_seen_at": service.timestamp(), "ip_address": "10.9.9.9", "agent_version": "2"}
    presence.touch(host_id, **seen)
    with database.read() as db:
        host = service.list_hosts(db, presence, 120, "WEB")[0]
        assert host["online"] and host["agent_version"] == "2" and host["repos"] == []
        assert host["reboot_required"] is None and host["package_count"] == 0
        assert service.list_hosts(db, presence, 120, "100%") == []
    with database.write() as db:
        service.save_presence(db, presence.take_dirty())
    assert presence.take_dirty() == {}
    with database.read() as db:
        assert service.list_hosts(db, Presence(), 120, "10.9.9")[0]["online"]


def test_auto_approve(database):
    network = [ip_network("10.0.0.0/24")]
    assert enroll(database, request(), auto_approve_cidrs=network)["status"] == "approved"


@pytest.mark.parametrize("ip, allowed", [
    ("127.0.0.1", True), ("::ffff:127.0.0.1", True), ("::1", True),
    ("10.0.0.5", False), ("testclient", False), ("", False), (None, False),
])
def test_in_networks(ip, allowed):
    networks = [ip_network("127.0.0.1/32"), ip_network("::1/128")]
    assert service.in_networks(networks, ip) is allowed


@pytest.mark.parametrize("sql", ["DELETE FROM audit_logs", "UPDATE audit_logs SET actor = 'x'"])
def test_audit_is_append_only(database, sql):
    enroll(database, request())
    with pytest.raises(sqlite3.IntegrityError), database.write() as db:
        db.execute(sql)


def test_concurrent_writes(database):
    same, errors, done = request(), [], []

    def work(index):
        try:
            done.append(enroll(database, same if index % 2 else request()))
        except service.ServiceError as exc:
            errors.append(exc.status)

    threads = [threading.Thread(target=work, args=(i,)) for i in range(40)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(done) == 21 and errors == [409] * 19


def test_backup_while_writing(database, path, tmp_path):
    enroll(database, request())
    target = tmp_path / "backup" / "b.db"
    with database.write() as db:
        service.enroll(db, request(), None)
        dbm.backup(path, target)  # 커밋 전 내용은 포함되지 않아야 한다
    copy = dbm.Database(target)
    with copy.read() as db:
        assert db.execute("SELECT count(*) FROM hosts").fetchone()[0] == 1
    copy.close()
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_audit_search_and_paging(database):
    with database.write() as db:
        for number in range(3):
            service.audit(db, "kim", "host.approve", str(number), "10.0.0.1", "web-1", "approved")
        service.audit(db, "lee", "host.retire", "9", None, "db-1", "retired")
        rows = service.list_audit(db, 2, "HOST.approve")
        assert [row["target"] for row in rows] == ["2", "1"]
        assert [row["target"] for row in service.list_audit(db, 2, "host.approve", rows[-1]["id"])] == ["0"]
        assert [row["target"] for row in service.list_audit(db, 9, "db-1")] == ["9"]
        assert service.list_audit(db, 9, "%") == []
