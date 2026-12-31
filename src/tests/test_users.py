"""계정, 역할, 로그인 테스트. HTTP API로 확인한다."""
import re
import uuid

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402
from test_campaigns import PLAN, Fleet  # noqa: E402

from ospatch_server import service, users  # noqa: E402
from ospatch_server.app import create_app  # noqa: E402
from ospatch_server.config import Config  # noqa: E402

PASSWORD = "correct-horse"


class Site:
    def __init__(self, path, **admin):
        self.fleet = Fleet(path / "t.db", count=2)
        self.database = self.fleet.database
        config = Config.model_validate({"repo": {"path": str(path / "repo")}, "admin": admin})
        self.app = create_app(config, self.database)
        self.http = TestClient(self.app, client=("127.0.0.1", 50000))

    def add(self, name, roles):
        self.fleet.write(users.add, name, users.hash_password(PASSWORD), users.parse_roles(roles), "os:root")

    def login(self, name, password=PASSWORD):
        response = self.http.post("/admin/v1/login", json={"username": name, "password": password})
        assert response.status_code == 200, response.text
        return {"Authorization": "Bearer " + response.json()["token"]}

    def call(self, method, path, auth=None, **kwargs):
        return self.http.request(method, "/admin/v1/" + path, headers=auth or {}, **kwargs)

    def campaign(self, auth):
        return self.call("POST", "campaigns", auth, json={
            "name": "c", "host_ids": self.fleet.ids, "canary_host_ids": self.fleet.ids[:1], "parallel": 1,
            "max_failures": 0, "pause_after_canary": True, "reboot": "never", "plan": PLAN})


@pytest.fixture(autouse=True)
def fast_hash(monkeypatch):
    monkeypatch.setattr(users, "ITERATIONS", 1000)


@pytest.fixture
def site(tmp_path):
    site = Site(tmp_path)
    yield site
    site.database.close()


def test_without_accounts_no_login_is_needed(site):
    assert site.call("GET", "session", {"X-Ospatch-Actor": "kim"}).json() == {
        "username": "kim", "roles": list(users.ROLES), "login": False}
    assert site.campaign(None).status_code == 201
    site.add("kim", "viewer")
    assert site.call("GET", "hosts").status_code == 401
    site.fleet.write(users.set_disabled, "kim", True, "os:root")
    assert site.call("GET", "hosts").status_code == 401  # 모두 중지해도 다시 열리지 않는다


def admin_routes(app):
    # FastAPI 버전에 따라 라우터가 중첩될 수 있어 비어 있지 않은지도 확인한다.
    found = [(method, route.path) for route in app.routes if route.path.startswith("/admin/")
             for method in route.methods - {"HEAD"}]
    assert len(found) > 20
    return found


def test_every_admin_route_is_protected(site):
    site.add("view", "viewer")
    auth = site.login("view")
    bodies = {
        "/admin/v1/campaigns": {"name": "c", "host_ids": site.fleet.ids, "canary_host_ids": [],
                                "parallel": 1, "plan": PLAN},
        "/admin/v1/hosts/{host_id}/plans": PLAN}
    for method, path in admin_routes(site.app):
        if path == "/admin/v1/login":
            continue
        for action in (("approve", "pause", "resume", "cancel") if "campaigns/{campaign_id}/{action}" in path
                       else ("approve", "inventory", "retire", "reset-token")):
            url = re.sub(r"{\w+}", str(uuid.uuid4()), path.replace("{action}", action))
            assert site.http.request(method, url, json=bodies.get(path)).status_code == 401, (method, url)
            if method != "GET" and path not in ("/admin/v1/logout", "/admin/v1/password"):
                response = site.http.request(method, url, json=bodies.get(path), headers=auth)
                assert response.status_code == 403, (method, url, response.text)


def test_roles_and_self_approval(site):
    for name, roles in (("op", "operator"), ("both", "operator,approver"), ("ap", "approver"), ("ad", "admin")):
        site.add(name, roles)
    op, both, ap, ad = (site.login(name) for name in ("op", "both", "ap", "ad"))
    host = site.fleet.ids[0]

    assert site.campaign(ap).status_code == 403 and site.campaign(ad).status_code == 403
    campaign = site.campaign(both).json()["id"]
    site.fleet.campaign = campaign
    site.fleet.plan_all()
    assert site.fleet.state == "REVIEW"
    path = f"campaigns/{campaign}/"
    assert site.call("POST", path + "approve", op).status_code == 403
    denied = site.call("POST", path + "approve", both)
    assert denied.status_code == 403 and "본인" in denied.json()["detail"]
    assert site.fleet.state == "REVIEW"
    # 다른 사람 이름을 헤더로 보내도 로그인한 계정으로 판단한다.
    assert site.call("POST", path + "approve", {**both, "X-Ospatch-Actor": "ap"}).status_code == 403
    assert site.call("POST", path + "approve", ap).status_code == 204
    assert site.fleet.view()["approved_by"] == "ap"
    assert site.call("POST", path + "pause", op).status_code == 204
    assert site.call("POST", path + "resume", both).status_code == 403
    assert site.call("POST", path + "resume", op).status_code == 403
    assert site.call("POST", path + "cancel", both).status_code == 204

    assert site.call("POST", f"hosts/{host}/inventory", op).status_code == 204
    assert site.call("POST", f"hosts/{host}/retire", both).status_code == 403
    assert site.call("POST", f"hosts/{host}/reset-token", ad).status_code == 204


def test_single_host_install_needs_another_person(site):
    site.add("both", "operator,approver")
    site.add("ap", "approver")
    both, ap = site.login("both"), site.login("ap")
    host = site.fleet.host_id
    plan = site.call("POST", f"hosts/{host}/plans", both, json=PLAN).json()["id"]
    site.fleet.finish(host, changes=[{"action": "upgrade", "name": "bash", "arch": "x86_64", "old_evr": "1",
                                      "new_evr": "2", "repo": "b"}], plan_sha256="abc")
    assert site.call("POST", f"jobs/{plan}/apply", both).status_code == 403
    assert site.call("POST", f"jobs/{plan}/apply", ap).status_code == 201
    other = site.fleet.ids[1]
    assert site.call("POST", f"hosts/{other}/reboot", ap).status_code == 403
    assert site.call("POST", f"hosts/{other}/reboot", both).status_code == 201


def test_self_approval_can_be_allowed(tmp_path):
    site = Site(tmp_path, allow_self_approval=True)
    site.add("solo", "operator,approver")
    auth = site.login("solo")
    site.fleet.campaign = campaign = site.campaign(auth).json()["id"]
    site.fleet.plan_all()
    assert site.call("POST", f"campaigns/{campaign}/approve", auth).status_code == 204
    site.database.close()


def test_account_changes_apply_at_once(site):
    site.add("kim", "admin")
    auth, second = site.login("kim"), site.login("kim")
    site.fleet.write(users.set_roles, "kim", ["viewer"], "os:root")
    assert site.call("POST", f"hosts/{site.fleet.host_id}/retire", auth).status_code == 403
    body = {"current": PASSWORD, "new": "short"}
    assert site.call("POST", "password", auth, json=body).status_code == 422
    assert site.call("POST", "password", auth, json={"current": "x", "new": "new-password"}).status_code == 403
    assert site.call("POST", "password", auth, json={"current": PASSWORD, "new": "new-password"}).status_code == 204
    assert site.call("GET", "hosts", auth).status_code == 200
    assert site.call("GET", "hosts", second).status_code == 401
    again = site.login("kim", "new-password")
    assert site.call("POST", "logout", again).status_code == 204
    assert site.call("GET", "hosts", again).status_code == 401
    site.fleet.write(users.set_disabled, "kim", True, "os:root")
    assert site.call("GET", "hosts", auth).status_code == 401
    assert site.call("POST", "login", json={"username": "kim", "password": "new-password"}).status_code == 401


def test_session_expires(site, monkeypatch):
    site.add("kim", "viewer")
    auth = site.login("kim")
    now = users.time.monotonic()
    monkeypatch.setattr(users.time, "monotonic", lambda: now + 13 * 3600)
    assert site.call("GET", "hosts", auth).status_code == 401


def test_repeated_failures_are_locked_and_logged(site, monkeypatch):
    site.add("kim", "viewer")
    for name in ("kim", "my-secret-typed-here"):
        codes = [site.call("POST", "login", json={"username": name, "password": "wrong"}).status_code
                 for _ in range(6)]
        assert codes == [401] * 5 + [429]
    assert site.call("POST", "login", json={"username": "kim", "password": PASSWORD}).status_code == 429
    with site.database.read() as db:
        logs = service.list_audit(db, 100, "auth.login")
        assert [(row["actor"], row["detail"]["status"]) for row in logs] == (
            [("unknown", "failed")] * 5 + [("kim", "failed")] * 5)
        assert service.list_audit(db, 100, "secret") == []
    now = users.time.monotonic()
    monkeypatch.setattr(users.time, "monotonic", lambda: now + users.LOCK_SECONDS + 1)
    site.login("kim")


def test_remote_address_is_refused_even_with_password(site):
    site.add("kim", "admin")
    remote = TestClient(site.app, client=("10.0.0.5", 50000))
    body = {"username": "kim", "password": PASSWORD}
    assert remote.post("/admin/v1/login", json=body).status_code == 403
    assert remote.get("/admin/v1/hosts", headers=site.login("kim")).status_code == 403


@pytest.mark.parametrize("name", ["system", "unknown", "agent", "Kim", "a b", "", "1a", "a" * 33, "kim\n"])
def test_bad_names(site, name):
    with pytest.raises(service.ServiceError):
        site.add(name, "viewer")


@pytest.mark.parametrize("roles", ["", "root", "viewer,root"])
def test_bad_roles(roles):
    with pytest.raises(service.ServiceError):
        users.parse_roles(roles)


def test_audit_search_and_paging(site):
    site.add("kim", "viewer")
    auth = site.login("kim")
    rows = site.call("GET", "audit", auth, params={"q": "HOST.approve"}).json()
    assert len(rows) == 2 and all(row["action"] == "host.approve" for row in rows)
    older = site.call("GET", "audit", auth, params={"before": rows[0]["id"], "q": "host.approve"}).json()
    assert [row["id"] for row in older] == [rows[1]["id"]]
    assert site.call("GET", "audit", auth, params={"q": "%"}).json() == []
