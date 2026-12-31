"""스냅샷 정보와 서버 호환성 규칙."""
import json
from collections.abc import Iterable
from sqlite3 import Connection

from .service import ServiceError, audit, timestamp

ANY = "any"


def exists(db: Connection, snapshot_id: str) -> bool:
    return db.execute("SELECT 1 FROM snapshots WHERE id = ?", (snapshot_id,)).fetchone() is not None


def find_conflict(db: Connection, rpms: Iterable[dict]) -> dict | None:
    for rpm in rpms:
        row = db.execute(
            "SELECT snapshot_id, nevra FROM snapshot_rpms WHERE nevra = ? AND sha256 != ? LIMIT 1",
            (rpm["nevra"], rpm["sha256"])).fetchone()
        if row:
            return dict(row)
    return None


def add(db: Connection, info: dict, rpms: list[dict], actor: str) -> None:
    db.execute(
        "INSERT INTO snapshots (id, kind, os_id, os_major, arch, repos, package_count, size_bytes,"
        " has_advisories, created_by, created_at) VALUES (:id, :kind, :os_id, :os_major, :arch,"
        " :repos, :package_count, :size_bytes, :has_advisories, :actor, :now)",
        {**info, "repos": json.dumps(info["repos"]), "actor": actor, "now": timestamp()})
    db.executemany(
        "INSERT INTO snapshot_rpms (snapshot_id, nevra, sha256, signed) VALUES (?, ?, ?, ?)",
        [(info["id"], rpm["nevra"], rpm["sha256"], rpm["signed"]) for rpm in rpms])
    audit(db, actor, "snapshot.import", info["id"], None, hostname="-", status=info["kind"])


def _view(row) -> dict:
    snapshot = dict(row)
    snapshot["repos"] = json.loads(snapshot["repos"])
    snapshot["has_advisories"] = bool(snapshot["has_advisories"])
    return snapshot


def list_ready(db: Connection) -> list[dict]:
    return [_view(row) for row in db.execute(
        "SELECT * FROM snapshots WHERE deleted_at IS NULL ORDER BY created_at DESC")]


def compatible(snapshot: dict, host: dict) -> bool:
    return (snapshot["os_id"] in (ANY, host["os_id"])
            and snapshot["os_major"] in (ANY, host["os_version"].split(".")[0])
            and snapshot["arch"] in (ANY, host["arch"]))


def sources(db: Connection, snapshot_ids: list[str], host: dict) -> list[dict]:
    """작업에 넣을 repo 주소. 주소의 앞부분은 Agent가 알고 있는 Server 주소를 쓴다."""
    result = []
    for snapshot_id in dict.fromkeys(snapshot_ids):
        row = db.execute("SELECT * FROM snapshots WHERE id = ? AND deleted_at IS NULL",
                         (snapshot_id,)).fetchone()
        if row is None:
            raise ServiceError(409, f"사용할 수 없는 스냅샷입니다: {snapshot_id}")
        snapshot = _view(row)
        if not compatible(snapshot, host):
            raise ServiceError(
                409, f"스냅샷 {snapshot_id}은 {snapshot['os_id']} {snapshot['os_major']} "
                     f"{snapshot['arch']}용이라 {host['os_id']} {host['os_version']} {host['arch']}에 "
                     "사용할 수 없습니다")
        for repo in snapshot["repos"]:
            result.append({"id": f"ospatch-{snapshot_id}-{repo}", "path": f"/repos/{snapshot_id}/{repo}/",
                           "module_hotfixes": snapshot["kind"] == "upload"})
    return result


def delete(db: Connection, snapshot_id: str, actor: str) -> None:
    if db.execute("SELECT 1 FROM snapshots WHERE id = ? AND deleted_at IS NULL",
                  (snapshot_id,)).fetchone() is None:
        raise ServiceError(404, f"스냅샷이 없습니다: {snapshot_id}")
    for row in db.execute("SELECT hostname, params FROM jobs WHERE state NOT IN"
                          " ('SUCCEEDED', 'FAILED', 'CANCELLED', 'EXPIRED')"):
        if snapshot_id in json.loads(row["params"]).get("snapshots", []):
            raise ServiceError(409, f"{row['hostname']}의 진행 중인 작업이 사용하고 있어 삭제할 수 없습니다")
    for row in db.execute(
            "SELECT name, params FROM campaigns WHERE state NOT IN ('COMPLETED', 'CANCELLED')"):
        if snapshot_id in json.loads(row["params"])["snapshots"]:
            raise ServiceError(409, f"끝나지 않은 일괄 배포 '{row['name']}'이 사용하고 있어 삭제할 수 없습니다")
    db.execute("UPDATE snapshots SET deleted_at = ? WHERE id = ?", (timestamp(), snapshot_id))
    audit(db, actor, "snapshot.delete", snapshot_id, None, hostname="-", status="deleted")
