"""HTTP API 테스트. fastapi 등 Server 의존성이 없으면 건너뛴다."""
import asyncio
import uuid

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

from ospatch_server.app import create_app  # noqa: E402
from ospatch_server.config import DEFAULT_CONFIG, Config, load_config  # noqa: E402
from ospatch_server import snapshots  # noqa: E402
from ospatch_server.db import Database, migrate  # noqa: E402
from ospatch_server.notifier import Notifier  # noqa: E402

ADMIN = {"X-Ospatch-Actor": "tester"}


@pytest.fixture
def client(tmp_path):
    migrate(tmp_path / "test.db")
    config = Config.model_validate(
        {"agent": {"poll_timeout_seconds": 1}, "repo": {"path": str(tmp_path / "repo")}})
    app = create_app(config, Database(tmp_path / "test.db"))
    with TestClient(app, client=("127.0.0.1", 50000)) as test_client:
        yield test_client


def identity():
    return {"hostname": "h-" + uuid.uuid4().hex[:8], "os_id": "rocky", "os_version": "9.4",
            "arch": "x86_64", "agent_version": "0.1.0"}


def test_lifecycle(client):
    machine, who = uuid.uuid4().hex, identity()
    enrolled = client.post("/agent/v1/enroll", json={**who, "machine_id": machine})
    assert enrolled.status_code == 201 and enrolled.json()["status"] == "pending"
    host = enrolled.json()["host_id"]
    auth = {"Authorization": "Bearer " + enrolled.json()["token"]}
    poll_body = {"machine_id": machine, "agent_version": "0.1.0"}

    assert client.post("/agent/v1/enroll", json={**who, "machine_id": machine}).status_code == 409
    assert client.post("/agent/v1/poll", json=poll_body,
                       headers={"Authorization": "Bearer no"}).status_code == 401
    assert client.post("/agent/v1/poll", json={**poll_body, "machine_id": "0" * 32},
                       headers=auth).status_code == 403
    assert client.post("/agent/v1/poll", json=poll_body, headers=auth).json()["status"] == "pending"

    package = {"name": "bash", "epoch": 0, "version": "5", "release": "1", "arch": "x86_64"}
    data = {**who, "kernel": "5.14", "boot_id": "b", "reboot_required": None, "reboot_reason": "",
            "repos": [], "packages": [package, package]}
    assert client.put("/agent/v1/inventory", json=data, headers=auth).status_code == 403
    assert client.post(f"/admin/v1/hosts/{host}/approve", headers=ADMIN).status_code == 204
    assert client.post("/agent/v1/poll", json=poll_body, headers=auth).json()["collect_inventory"]
    assert client.put("/agent/v1/inventory", json=data, headers=auth).status_code == 204
    assert not client.post("/agent/v1/poll", json=poll_body, headers=auth).json()["collect_inventory"]

    listed = client.get("/admin/v1/hosts", params={"q": who["hostname"]}, headers=ADMIN).json()
    assert [(h["id"], h["online"], h["package_count"]) for h in listed] == [(host, True, 1)]

    # 토큰 초기화 후 재등록해도 같은 서버로 이어진다.
    assert client.post(f"/admin/v1/hosts/{host}/reset-token", headers=ADMIN).status_code == 204
    assert client.post("/agent/v1/poll", json=poll_body, headers=auth).status_code == 401
    again = client.post("/agent/v1/enroll", json={**who, "machine_id": machine})
    assert again.status_code == 201 and again.json()["host_id"] == host


def test_admin_is_limited_by_address(client):
    remote = TestClient(client.app, client=("10.0.0.5", 50000))
    assert remote.get("/admin/v1/hosts").status_code == 403
    assert client.get("/admin/v1/hosts").status_code == 200


def test_snapshot_plan(client, tmp_path):
    def host(version, os_version="9.4"):
        machine = uuid.uuid4().hex
        body = {**identity(), "os_version": os_version, "agent_version": version, "machine_id": machine}
        enrolled = client.post("/agent/v1/enroll", json=body).json()
        client.post(f"/admin/v1/hosts/{enrolled['host_id']}/approve", headers=ADMIN)
        poll = {"machine_id": machine, "agent_version": version, "active_jobs": []}
        auth = {"Authorization": "Bearer " + enrolled["token"]}
        return enrolled["host_id"], lambda: client.post("/agent/v1/poll", json=poll, headers=auth).json()

    database = Database(tmp_path / "test.db")
    info = {"id": "r9", "kind": "mirror", "os_id": "rocky", "os_major": "9", "arch": "x86_64",
            "repos": ["baseos"], "package_count": 1, "size_bytes": 1, "has_advisories": True}
    with database.write() as db:
        snapshots.add(db, info, [], "kim")
    database.close()
    repodata = tmp_path / "repo" / "snapshots" / "r9" / "baseos" / "repodata"
    repodata.mkdir(parents=True)
    (repodata / "repomd.xml").write_text("<repomd/>")
    remote = TestClient(client.app, client=("10.0.0.5", 50000))
    assert remote.get("/repos/r9/baseos/repodata/repomd.xml").text == "<repomd/>"
    for path in ("/repos/", "/repos/../pool/x", "/repos/%2e%2e/%2e%2e/test.db"):
        assert remote.get(path).status_code == 404

    current, poll = host("0.3.0")
    old, _ = host("0.2.0")
    other, _ = host("0.3.0", "8.10")
    assert len(client.get("/admin/v1/snapshots", params={"host_id": current}).json()) == 1
    assert client.get("/admin/v1/snapshots", params={"host_id": other}).json() == []

    def plan(target, **body):
        return client.post(f"/admin/v1/hosts/{target}/plans", json=body, headers=ADMIN)

    assert plan(current, mode="install").status_code == 422
    assert plan(old, snapshots=["r9"]).status_code == 409
    assert plan(other, snapshots=["r9"]).status_code == 409
    assert plan(current, snapshots=["r9"]).status_code == 201
    job = poll()["job"]
    assert job["params"]["sources"] == [
        {"id": "ospatch-r9-baseos", "path": "/repos/r9/baseos/", "module_hotfixes": False}]


def test_default_config_is_valid():
    config = load_config(DEFAULT_CONFIG)
    assert config.reboot.enabled is False and Config().reboot.enabled is False
    assert config.local_url().endswith(f":{config.server.port}")


@pytest.mark.parametrize("value", ["true", 1, None])
def test_reboot_option_must_be_boolean(value):
    with pytest.raises(ValueError):
        Config.model_validate({"reboot": {"enabled": value}})


def test_reboot_option(tmp_path):
    """허용하던 때에 만든 재부팅까지, 비활성화하고 재시작하면 어떤 경로로도 전달되지 않는다."""
    migrate(tmp_path / "test.db")

    def start(**options):
        config = Config.model_validate({
            "agent": {"poll_timeout_seconds": 1}, "repo": {"path": str(tmp_path / "repo")}, **options})
        return TestClient(create_app(config, Database(tmp_path / "test.db")), client=("127.0.0.1", 50000))

    machine = uuid.uuid4().hex
    body = {"machine_id": machine, "agent_version": "0.4.0", "active_jobs": []}
    with start(reboot={"enabled": True}) as client:
        assert client.get("/admin/v1/settings").json() == {"reboot_enabled": True}
        enrolled = client.post("/agent/v1/enroll", json={
            **identity(), "agent_version": "0.4.0", "machine_id": machine}).json()
        host, auth = enrolled["host_id"], {"Authorization": "Bearer " + enrolled["token"]}
        client.post(f"/admin/v1/hosts/{host}/approve", headers=ADMIN)
        job = client.post(f"/admin/v1/hosts/{host}/reboot", headers=ADMIN).json()["id"]
    with start() as client:
        assert client.get("/admin/v1/settings").json() == {"reboot_enabled": False}
        assert client.get(f"/admin/v1/jobs/{job}").json()["state"] == "CANCELLED"
        assert client.post("/agent/v1/poll", json=body, headers=auth).json()["job"] is None
        denied = client.post(f"/admin/v1/hosts/{host}/reboot", headers=ADMIN)
        assert denied.status_code == 403 and "reboot.enabled" in denied.json()["detail"]
        campaign = {"name": "c", "host_ids": [host], "canary_host_ids": [host], "plan": {"mode": "all"}}
        for policy, status in (("always", 403), ("if_required", 403), ("never", 201)):
            assert client.post("/admin/v1/campaigns", json={**campaign, "reboot": policy},
                               headers=ADMIN).status_code == status
    with start(reboot={"enabled": True}) as client:
        client.post(f"/admin/v1/jobs/{client.get('/admin/v1/jobs').json()[0]['id']}/cancel", headers=ADMIN)
        assert client.post(f"/admin/v1/hosts/{host}/reboot", headers=ADMIN).status_code == 201
        assert client.post("/agent/v1/poll", json=body, headers=auth).json()["job"]["type"] == "host.reboot"


def test_campaign_api(client):
    machine = uuid.uuid4().hex
    enrolled = client.post("/agent/v1/enroll", json={
        **identity(), "agent_version": "0.3.0", "machine_id": machine}).json()
    host = enrolled["host_id"]
    client.post(f"/admin/v1/hosts/{host}/approve", headers=ADMIN)
    auth = {"Authorization": "Bearer " + enrolled["token"]}
    body = {"name": "정기", "host_ids": [host], "canary_host_ids": [host], "plan": {"mode": "all"}}
    assert client.post("/admin/v1/campaigns", json={**body, "parallel": 0}).status_code == 422
    remote = TestClient(client.app, client=("10.0.0.5", 50000))
    assert remote.post("/admin/v1/campaigns", json=body).status_code == 403
    path = "/admin/v1/campaigns/" + client.post(
        "/admin/v1/campaigns", json=body, headers=ADMIN).json()["id"]

    def run_job(kind):
        job = client.post("/agent/v1/poll", headers=auth, json={
            "machine_id": machine, "agent_version": "0.3.0", "active_jobs": []}).json()["job"]
        assert job["type"] == kind
        change = {"action": "upgrade", "name": "bash", "arch": "x86_64", "old_evr": "1", "new_evr": "2"}
        client.put(f"/agent/v1/jobs/{job['id']}/report", headers=auth, json={"result": {
            "success": True, "message": "ok", "changes": [change], "plan_sha256": "a"}})
        return job["id"]

    plan = run_job("patch.plan")
    assert client.get(path).json()["state"] == "REVIEW"
    assert client.get(path + "/packages").json()[0]["host_count"] == 1
    assert client.post(f"/admin/v1/jobs/{plan}/apply").status_code == 409
    assert client.post(path + "/pause").status_code == 409
    assert client.post(path + "/approve", headers=ADMIN).status_code == 204
    run_job("patch.apply")
    done = client.get(path).json()
    assert done["state"] == "COMPLETED" and done["approved_by"] == "tester"
    assert client.get("/admin/v1/campaigns").json()[0]["counts"] == {"SUCCEEDED": 1}


def test_poll_does_not_wait_during_shutdown():
    async def scenario():
        notifier = Notifier()
        notifier.bind(asyncio.get_running_loop())
        waiting = notifier.subscribe("a")
        notifier.close()
        await asyncio.wait_for(waiting.wait(), 1)
        await asyncio.wait_for(notifier.subscribe("a").wait(), 1)
    asyncio.run(scenario())
