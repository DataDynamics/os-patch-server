"""RPM 저장소. 미러나 RPM 파일을 검증해 변경되지 않는 스냅샷으로 만든다.

pool/       내용(SHA-256)별로 한 번만 저장한 RPM
snapshots/  Agent에 공개하는 디렉터리. RPM은 pool의 하드링크다
staging/    작업 중인 스냅샷. 완성된 뒤에만 snapshots로 옮긴다
"""
import fcntl
import hashlib
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import createrepo_c as cr

from . import snapshots
from .db import Database

CHUNK = 1024 * 1024
# DB와 로그를 쓸 공간까지 채우지 않는다.
RESERVED_BYTES = 1024 ** 3
MAX_DEPTH = 5
ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{0,99}$")


class RepositoryError(Exception):
    pass


def hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def find_repos(root: Path) -> list[Path]:
    """repodata/repomd.xml이 있는 디렉터리를 찾는다. repo 안쪽은 더 찾지 않는다."""
    found = []
    for directory, names, _ in os.walk(root):
        path = Path(directory)
        if (path / "repodata" / "repomd.xml").is_file():
            found.append(path)
            names.clear()
        elif len(path.relative_to(root).parts) >= MAX_DEPTH:
            names.clear()
        names.sort()
    return found


def find_rpms(paths: list[Path]) -> list[Path]:
    found = []
    for path in paths:
        if path.is_dir():
            found += sorted(p for p in path.rglob("*.rpm") if p.is_file())
        elif path.suffix == ".rpm" and path.is_file():
            found.append(path)
        else:
            raise RepositoryError(f"RPM 파일이나 디렉터리가 아닙니다: {path}")
    return found


class Repository:
    def __init__(self, root: Path, database: Database, progress: Callable[[str], None] = print) -> None:
        self.root = root
        self.database = database
        self.progress = progress
        self.pool = root / "pool"
        self.published = root / "snapshots"
        self.staging = root / "staging"
        for path in (self.pool, self.published, self.staging):
            path.mkdir(parents=True, exist_ok=True, mode=0o700)

    @contextmanager
    def _exclusive(self) -> Iterator[None]:
        with (self.root / ".lock").open("w") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RepositoryError("다른 반입 또는 삭제 작업이 진행 중입니다") from None
            # 이전에 중단된 작업의 잔여물. RPM은 pool에 남아 있어 다시 복사하지 않는다.
            for leftover in self.staging.iterdir():
                shutil.rmtree(leftover)
            yield

    def _pool_path(self, sha256: str) -> Path:
        return self.pool / sha256[:2] / sha256

    def _check_space(self, size: int) -> None:
        if shutil.disk_usage(self.root).free < size + RESERVED_BYTES:
            raise RepositoryError(
                "디스크 여유 공간이 부족합니다. 공간을 확보한 뒤 같은 명령을 다시 실행하면 "
                "이미 복사한 RPM은 건너뜁니다")

    def _store(self, source: Path, expected: str | None = None) -> str:
        """파일을 pool에 넣고 SHA-256을 돌려준다. 복사한 내용 자체를 검사한다."""
        if expected and self._pool_path(expected).exists():
            return expected
        self._check_space(source.stat().st_size)
        temp = self.pool / f".tmp-{os.getpid()}"
        digest = hashlib.sha256()
        try:
            with source.open("rb") as reader, temp.open("wb") as writer:
                while chunk := reader.read(CHUNK):
                    digest.update(chunk)
                    writer.write(chunk)
                writer.flush()
                os.fsync(writer.fileno())
            sha256 = digest.hexdigest()
            if expected and sha256 != expected:
                raise RepositoryError(f"파일이 손상되었거나 메타데이터와 다릅니다: {source}")
            target = self._pool_path(sha256)
            target.parent.mkdir(exist_ok=True, mode=0o700)
            os.replace(temp, target)
            return sha256
        finally:
            temp.unlink(missing_ok=True)

    def _link(self, sha256: str, target: Path) -> int:
        target.parent.mkdir(parents=True, exist_ok=True)
        os.link(self._pool_path(sha256), target)
        return target.stat().st_size

    def import_mirror(self, source: Path, snapshot_id: str, os_id: str, os_major: str, arch: str,
                      actor: str, allow_missing: bool = False) -> dict:
        """메타데이터가 있는 미러나 마운트한 ISO를 반입한다.

        RPM이 빠져 있어도 이전에 반입한 적이 있으면 그 파일을 쓴다. 그래서 새 메타데이터와
        새로 추가된 RPM만 옮겨도 전체 스냅샷이 만들어진다.
        """
        self._check_id(snapshot_id)
        with self._exclusive():
            stage = self.staging / snapshot_id
            stage.mkdir()
            repos, count, size, advisories, missing = [], 0, 0, False, []
            for repo in find_repos(source):
                relative = repo.relative_to(source).as_posix()
                name = "main" if relative == "." else relative.removesuffix("/os").replace("/", "-")
                name = re.sub(r"[^A-Za-z0-9._-]", "_", name).lower()
                if name in repos:
                    raise RepositoryError(f"repo 이름이 겹칩니다: {name}")
                self.progress(f"[{name}] 메타데이터 확인")
                added, bytes_, has_advisories = self._import_repo(repo, stage / name, missing)
                repos.append(name)
                count, size, advisories = count + added, size + bytes_, advisories or has_advisories
                self.progress(f"[{name}] RPM {added}개")
            if missing and not allow_missing:
                raise RepositoryError(
                    f"메타데이터에 있는 RPM {len(missing)}개가 없습니다(예: {missing[0]}). 빠진 파일을 "
                    "채우거나, 최신 버전만 받은 미러라면 --allow-missing을 붙이십시오")
            if missing:
                self.progress(f"주의: RPM {len(missing)}개가 없어 해당 버전은 설치할 수 없습니다")
            if not count:
                raise RepositoryError("반입할 RPM이 없습니다")
            return self._publish(stage, dict(
                id=snapshot_id, kind="mirror", os_id=os_id, os_major=os_major, arch=arch, repos=repos,
                package_count=count, size_bytes=size, has_advisories=advisories), [], actor)

    def _import_repo(self, repo: Path, target: Path, missing: list[str]) -> tuple[int, int, bool]:
        target.mkdir(parents=True)
        repodata = target / "repodata"
        repodata.mkdir()
        shutil.copyfile(repo / "repodata" / "repomd.xml", repodata / "repomd.xml")
        repomd = cr.Repomd(str(repodata / "repomd.xml"))
        records = {}
        for record in repomd.records:
            relative = Path(record.location_href)
            if relative.parent != Path("repodata") or record.checksum_type != "sha256":
                raise RepositoryError(f"지원하지 않는 메타데이터입니다: {record.location_href}")
            source = repo / relative
            if not source.is_file():
                raise RepositoryError(f"메타데이터 파일이 없습니다: {source}")
            self._check_space(source.stat().st_size)
            shutil.copyfile(source, target / relative)
            if hash_file(target / relative) != record.checksum:
                raise RepositoryError(f"메타데이터 파일이 손상되었습니다: {source}")
            records[record.type] = target / relative
        if "primary" not in records:
            raise RepositoryError(f"primary 메타데이터가 없습니다: {repo}")

        packages = []

        def collect(package) -> None:
            packages.append((package.location_href, package.location_base, package.checksum_type,
                             package.pkgId))

        cr.xml_parse_primary(str(records["primary"]), pkgcb=collect, do_files=False)
        count = size = 0
        for index, (href, base, checksum_type, checksum) in enumerate(packages, 1):
            relative = Path(href)
            if base or relative.is_absolute() or ".." in relative.parts or relative.suffix != ".rpm":
                raise RepositoryError(f"허용하지 않는 RPM 경로입니다: {base or ''}{href}")
            if checksum_type != "sha256" or not re.fullmatch(r"[0-9a-f]{64}", checksum):
                raise RepositoryError(f"SHA-256이 아닌 체크섬은 지원하지 않습니다: {href}")
            source = repo / relative
            if not self._pool_path(checksum).exists() and not source.is_file():
                missing.append(href)
                continue
            self._store(source, checksum)
            size += self._link(checksum, target / relative)
            count += 1
            if index % 1000 == 0:
                self.progress(f"  {index}/{len(packages)}")
        return count, size, "updateinfo" in records

    def import_rpms(self, paths: list[Path], snapshot_id: str, os_id: str, os_major: str, arch: str,
                    actor: str) -> dict:
        """RPM 파일을 검사하고 메타데이터를 새로 만든다. 서명은 요구하지 않고 기록만 한다."""
        self._check_id(snapshot_id)
        files = find_rpms(paths)
        if not files:
            raise RepositoryError("RPM 파일이 없습니다")
        with self._exclusive():
            stage = self.staging / snapshot_id
            target = stage / "main"
            target.mkdir(parents=True)
            rpms: dict[str, dict] = {}
            size = 0
            for path in files:
                signed = self._check_rpm(path)
                package = cr.package_from_rpm(str(path))
                if package.arch in ("src", "nosrc"):
                    self.progress(f"소스 RPM 제외: {path.name}")
                    continue
                if arch != "any" and package.arch not in (arch, "noarch") and not (
                        arch == "x86_64" and package.arch in ("i686", "i586", "i386")):
                    raise RepositoryError(f"아키텍처가 {arch}와 다릅니다: {path.name}")
                nevra = package.nevra()
                sha256 = self._store(path)
                if nevra in rpms:
                    if rpms[nevra]["sha256"] != sha256:
                        raise RepositoryError(f"같은 버전인데 내용이 다른 RPM이 있습니다: {nevra}")
                    continue
                rpms[nevra] = {"nevra": nevra, "sha256": sha256, "signed": signed}
                size += self._link(sha256, target / f"{nevra.replace(':', '_')}.rpm")
            if not rpms:
                raise RepositoryError("설치할 수 있는 RPM이 없습니다")
            with self.database.read() as db:
                conflict = snapshots.find_conflict(db, rpms.values())
            if conflict:
                raise RepositoryError(
                    f"{conflict['nevra']}은 스냅샷 {conflict['snapshot_id']}에 다른 내용으로 이미 있습니다. "
                    "다시 빌드한 RPM은 Release 값을 올리십시오")
            self.progress(f"RPM {len(rpms)}개, 서명 없음 {sum(not r['signed'] for r in rpms.values())}개")
            self._createrepo(target)
            return self._publish(stage, dict(
                id=snapshot_id, kind="upload", os_id=os_id, os_major=os_major, arch=arch,
                repos=["main"], package_count=len(rpms), size_bytes=size, has_advisories=False),
                list(rpms.values()), actor)

    @staticmethod
    def _check_rpm(path: Path) -> bool:
        """손상 여부를 검사하고 서명이 있는지 돌려준다."""
        try:
            check = subprocess.run(["rpm", "-K", "--nosignature", str(path)],
                                   capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"})
            info = subprocess.run(
                ["rpm", "-qp", "--nosignature", "--qf",
                 "%|DSAHEADER?{1}:{%|RSAHEADER?{1}:{%|SIGGPG?{1}:{%|SIGPGP?{1}:{0}|}|}|}|", str(path)],
                capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"})
        except FileNotFoundError:
            raise RepositoryError("rpm 명령이 필요합니다") from None
        if check.returncode or info.returncode:
            detail = (check.stdout + check.stderr + info.stderr).strip()
            raise RepositoryError(f"손상되었거나 RPM이 아닙니다: {path.name}: {detail[:300]}")
        return info.stdout == "1"

    @staticmethod
    def _createrepo(target: Path) -> None:
        # EL7의 yum이 읽을 수 있도록 gzip과 sqlite 메타데이터를 만든다.
        result = subprocess.run(
            [str(Path(sys.executable).parent / "createrepo_c"), "--quiet", "--checksum=sha256",
             "--general-compress-type=gz", "--database", "."],
            cwd=target, capture_output=True, text=True)
        if result.returncode:
            raise RepositoryError(f"메타데이터 생성 실패: {result.stderr.strip()[:500]}")

    def _check_id(self, snapshot_id: str) -> None:
        if not ID_PATTERN.match(snapshot_id):
            raise RepositoryError("스냅샷 이름은 영문 소문자, 숫자, 점, 밑줄, 하이픈만 쓸 수 있습니다")
        with self.database.read() as db:
            if snapshots.exists(db, snapshot_id):
                raise RepositoryError(f"이미 사용한 스냅샷 이름입니다: {snapshot_id}")

    def _publish(self, stage: Path, info: dict, rpms: list[dict], actor: str) -> dict:
        target = self.published / info["id"]
        with self.database.write() as db:
            snapshots.add(db, info, rpms, actor)
            # DB 기록이 확정되기 전에는 Agent가 이 스냅샷을 사용할 수 없으므로 먼저 옮겨도 안전하다.
            if target.exists():
                shutil.rmtree(target)
            os.rename(stage, target)
        self._collect_garbage()
        return info

    def delete(self, snapshot_id: str, actor: str) -> None:
        with self._exclusive():
            with self.database.write() as db:
                snapshots.delete(db, snapshot_id, actor)
            shutil.rmtree(self.published / snapshot_id, ignore_errors=True)
            self._collect_garbage()

    def _collect_garbage(self) -> None:
        for path in self.pool.glob("*/*"):
            if path.stat().st_nlink == 1:
                path.unlink()
