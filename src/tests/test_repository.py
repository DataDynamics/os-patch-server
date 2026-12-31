"""실제 RPM으로 반입을 확인한다. rpmbuild와 createrepo_c가 없으면 건너뛴다."""
import shutil
import subprocess

import pytest

pytest.importorskip("createrepo_c")
if not shutil.which("rpmbuild"):
    pytest.skip("rpmbuild 없음", allow_module_level=True)

from ospatch_server import db as dbm  # noqa: E402
from ospatch_server import snapshots  # noqa: E402
from ospatch_server.repository import Repository, RepositoryError  # noqa: E402
from ospatch_server.service import ServiceError  # noqa: E402

SPEC = """Name: {name}
Version: {version}
Release: 1
Summary: t
License: x
BuildArch: noarch
%description
{text}
%files
"""


@pytest.fixture(scope="module")
def rpms(tmp_path_factory):
    root = tmp_path_factory.mktemp("rpms")

    def build(name, version="1", text="t", folder="a"):
        spec = root / "x.spec"
        spec.write_text(SPEC.format(name=name, version=version, text=text))
        subprocess.run(["rpmbuild", "-bb", "--quiet", "--define", f"_topdir {root}/b", "--define",
                        f"_rpmdir {root}/{folder}", str(spec)], check=True, capture_output=True)
        return root / folder / "noarch" / f"{name}-{version}-1.noarch.rpm"

    return {"a": build("a"), "b": build("b"), "b2": build("b", "2"),
            "a-other": build("a", text="다른 내용", folder="other")}


@pytest.fixture
def env(tmp_path):
    dbm.migrate(tmp_path / "t.db")
    database = dbm.Database(tmp_path / "t.db")
    yield Repository(tmp_path / "repo", database, lambda text: None), tmp_path
    database.close()


def upload(repository, *paths, name="up-1"):
    return repository.import_rpms(list(paths), name, "any", "any", "any", "kim")


def make_mirror(env, rpms, *names, target="mirror", old=None):
    """createrepo_c 결과를 재사용해 미러를 만든다."""
    repository, tmp_path = env
    directory = tmp_path / target / "BaseOS"
    directory.mkdir(parents=True)
    for name in names:
        shutil.copy(rpms[name], directory)
    Repository._createrepo(directory)
    return directory


def mirror(env, name="m-1", target="mirror", **kwargs):
    repository, tmp_path = env
    return repository.import_mirror(tmp_path / target, name, "rocky", "9", "x86_64", "kim", **kwargs)


def pool_files(repository):
    return sorted(p for p in repository.pool.glob("*/*"))


def test_upload_and_delete(env, rpms):
    repository, _ = env
    info = upload(repository, rpms["a"], rpms["b"])
    assert info["package_count"] == 2
    published = repository.published / "up-1" / "main"
    assert (published / "repodata" / "repomd.xml").exists() and len(list(published.glob("*.rpm"))) == 2
    with repository.database.read() as db:
        assert db.execute("SELECT signed FROM snapshot_rpms").fetchall()[0][0] == 0
    upload(repository, rpms["a"], name="up-2")
    assert len(pool_files(repository)) == 2
    repository.delete("up-1", "kim")
    assert not published.exists() and len(pool_files(repository)) == 1
    with pytest.raises(RepositoryError):
        upload(repository, rpms["a"], name="up-1")


def test_rejects_same_nevra_with_other_content(env, rpms):
    repository, _ = env
    with pytest.raises(RepositoryError, match="내용이 다른"):
        upload(repository, rpms["a"], rpms["a-other"])
    upload(repository, rpms["a"])
    with pytest.raises(RepositoryError, match="Release"):
        upload(repository, rpms["a-other"], name="up-2")


def test_rejects_broken_rpm(env, rpms, tmp_path):
    repository, _ = env
    broken = tmp_path / "broken.rpm"
    data = bytearray(rpms["a"].read_bytes())
    data[-10] ^= 0xFF
    broken.write_bytes(data)
    with pytest.raises(RepositoryError, match="손상"):
        upload(repository, broken)
    assert not (repository.published / "up-1").exists()


@pytest.mark.parametrize("name", ["../x", "A", "", "a/b", ".hidden"])
def test_rejects_bad_name(env, rpms, name):
    with pytest.raises(RepositoryError):
        upload(env[0], rpms["a"], name=name)


def test_mirror_and_incremental(env, rpms):
    repository, tmp_path = env
    make_mirror(env, rpms, "a", "b")
    info = mirror(env)
    assert info["repos"] == ["baseos"] and info["package_count"] == 2
    # 새 메타데이터와 추가된 RPM만 있어도 이전 파일을 재사용해 완성한다.
    second = make_mirror(env, rpms, "a", "b", "b2", target="next")
    (second / rpms["a"].name).unlink()
    (second / rpms["b"].name).unlink()
    assert mirror(env, "m-2", "next")["package_count"] == 3
    assert (repository.published / "m-2" / "baseos" / rpms["a"].name).exists()


def test_mirror_detects_missing_and_broken_files(env, rpms):
    repository, _ = env
    directory = make_mirror(env, rpms, "a", "b")
    (directory / rpms["a"].name).unlink()
    with pytest.raises(RepositoryError, match="--allow-missing"):
        mirror(env)
    assert mirror(env, allow_missing=True)["package_count"] == 1
    (directory / rpms["a"].name).write_bytes(b"x")
    with pytest.raises(RepositoryError, match="손상"):
        mirror(env, "m-2")
    metadata = next((directory / "repodata").glob("*-filelists.xml*"))
    metadata.write_bytes(b"x")
    with pytest.raises(RepositoryError, match="손상"):
        mirror(env, "m-3")


def test_compatibility(env, rpms):
    repository, _ = env
    make_mirror(env, rpms, "a")
    mirror(env)
    upload(repository, rpms["b"])
    host = {"os_id": "rocky", "os_version": "9.4", "arch": "x86_64"}
    with repository.database.read() as db:
        found = snapshots.sources(db, ["m-1", "up-1"], host)
        assert [(s["path"], s["module_hotfixes"]) for s in found] == [
            ("/repos/m-1/baseos/", False), ("/repos/up-1/main/", True)]
        for bad in ({**host, "os_id": "centos"}, {**host, "os_version": "8.9"}):
            with pytest.raises(ServiceError):
                snapshots.sources(db, ["m-1"], bad)
        with pytest.raises(ServiceError):
            snapshots.sources(db, ["none"], host)
