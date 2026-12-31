"""PostgreSQL이 필요하다. 전용 테스트 DB의 URL을 OSPATCH_TEST_DATABASE_URL로 지정한다."""
import os
import uuid

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.exc import DBAPIError  # noqa: E402

from ospatch_server.app import create_app  # noqa: E402
from ospatch_server.config import Config, load_config  # noqa: E402
from ospatch_server.db import make_sessions, migrate  # noqa: E402

URL = os.environ.get("OSPATCH_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="OSPATCH_TEST_DATABASE_URL 없음")
ADMIN = {"Authorization": "Bearer admin-secret", "X-Ospatch-Actor": "tester"}


@pytest.fixture(scope="module")
def sessions():
    migrate(URL)
    return make_sessions(URL)


@pytest.fixture
def client(sessions):
    config = Config.model_validate({"agent": {"poll_timeout_seconds": 1}})
    with TestClient(create_app(config, sessions, "admin-secret")) as test_client:
        yield test_client


def identity():
    return {"hostname": "h-" + uuid.uuid4().hex[:8], "os_id": "rocky", "os_version": "9.4",
            "arch": "x86_64", "agent_version": "0.1.0"}


def test_lifecycle(client, sessions):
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

    with pytest.raises(DBAPIError), sessions.begin() as db:
        db.execute(text("DELETE FROM audit_logs"))


def test_admin_requires_token(client):
    assert client.get("/admin/v1/hosts", headers={"Authorization": "Bearer x"}).status_code == 401


def test_default_config_is_valid():
    assert load_config().server.port == 8080
