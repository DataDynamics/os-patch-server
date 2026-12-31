"""EL8~10용. dnf-automatic과 같은 방식으로 dnf API를 사용해 계획을 계산하고 설치한다.

표준 입력의 첫 줄로 요청 JSON을, 둘째 줄로 설치 승인(go)을 받는다. 표준 출력에는 한 줄에 하나씩 JSON만 쓴다.
dnf와 scriptlet의 출력은 모두 표준 오류(작업 로그)로 보낸다.
"""
import fcntl
import json
import os
import sys

import dnf
import dnf.exceptions
import dnf.yum.rpmtrans

import durable


class Failure(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class Display(dnf.yum.rpmtrans.TransactionDisplay):
    def __init__(self):
        super().__init__()
        self._last = None
        self._flusher = durable.Flusher()
        self.errors = []

    def progress(self, package, action, ti_done, ti_total, ts_done, ts_total):
        line = "[{}/{}] {} {}".format(
            ts_done, ts_total, dnf.transaction.ACTIONS.get(action, action), package)
        self._flusher.progress(ti_done, ti_total)
        if line != self._last:
            self._last = line
            print(line, flush=True)

    def scriptout(self, msgs):
        if msgs:
            print(msgs.decode("utf-8", "replace") if isinstance(msgs, bytes) else msgs, flush=True)

    def error(self, message):
        self.errors.append(str(message))
        print("오류: {}".format(message), flush=True)


def protocol_stream():
    """원래의 표준 출력을 따로 떼어 낸다. scriptlet이 띄운 데몬이 물려받지 않게 한다."""
    fd = os.dup(1)
    fcntl.fcntl(fd, fcntl.F_SETFD, fcntl.FD_CLOEXEC)
    os.dup2(2, 1)
    return os.fdopen(fd, "w")


def nevra(package):
    return [package.name, int(package.epoch), package.version, package.release, package.arch]


def prepare(base, request):
    conf = base.conf
    conf.read(priority=dnf.conf.PRIO_MAINCONFIG)
    conf.substitutions.update_from_etc("/")
    conf.assumeyes = True
    # 다른 dnf가 실행 중이면 무한정 기다리지 않고 바로 실패한다.
    conf.exit_on_lock = True
    base.init_plugins()
    base.pre_configure_plugins()
    base.read_all_repos()
    base.configure_plugins()
    if request["test"]:
        # 설치 시험까지만 하고 끝낸다. dnf는 이 표시가 있으면 아무것도 바꾸지 않는다.
        conf.tsflags = list(conf.tsflags) + ["test"]
    if request["exclude"]:
        conf.exclude_pkgs(request["exclude"])

    for source in request["sources"]:
        base.repos.add_new_repo(source["id"], conf, baseurl=[source["url"]],
                                module_hotfixes=source["module_hotfixes"], proxy="")
    wanted = set(request["repos"]) | {source["id"] for source in request["sources"]}
    missing = wanted - {repo.id for repo in base.repos.all()}
    if missing:
        raise Failure("REPO_NOT_FOUND", "repo가 없습니다: " + ", ".join(sorted(missing)))
    for repo in base.repos.all():
        if wanted:
            repo.enable() if repo.id in wanted else repo.disable()
        repo.gpgcheck = False
        repo.repo_gpgcheck = False
        repo.metadata_expire = 0
        # 접속되지 않는 repo를 건너뛰면 "업데이트 없음"으로 잘못 보일 수 있다.
        repo.skip_if_unavailable = False
    if not list(base.repos.iter_enabled()):
        raise Failure("NO_REPO", "활성화된 repo가 없습니다")
    try:
        base.fill_sack()
    except dnf.exceptions.RepoError as exc:
        raise Failure("REPO_UNAVAILABLE", "{} (사용할 repo만 지정해 다시 시도하십시오)".format(exc))


def select(base, request):
    if request["mode"] == "all":
        base.upgrade_all()
    elif request["mode"] in ("packages", "install"):
        install = request["mode"] == "install"
        for name in request["packages"]:
            try:
                # install은 이미 설치된 패키지면 최신 버전으로 올린다.
                base.install(name) if install else base.upgrade(name)
            except dnf.exceptions.MarkingError:
                raise Failure("PACKAGE_NOT_FOUND", ("repo에 없습니다: " if install else
                                                    "설치되어 있지 않거나 repo에 없습니다: ") + name)
    else:
        available = base.sack.query().available()
        if not available.filter(advisory_type=["security", "bugfix", "enhancement", "newpackage"]):
            raise Failure("NO_ADVISORY_DATA",
                          "repo에 보안 권고 정보(updateinfo)가 없어 보안 업데이트를 구분할 수 없습니다")
        secure = base.sack.query().upgrades().filter(advisory_type=["security"])
        for name, arch in sorted({(p.name, p.arch) for p in secure}):
            base.upgrade("{}.{}".format(name, arch))
    try:
        base.resolve()
    except dnf.exceptions.DepsolveError as exc:
        raise Failure("DEPSOLVE_FAILED", str(exc))


def main():
    out = protocol_stream()

    def send(**message):
        out.write(json.dumps(message) + "\n")
        out.flush()

    request = json.loads(sys.stdin.readline())
    try:
        with dnf.Base() as base:
            prepare(base, request)
            select(base, request)
            install = sorted(base.transaction.install_set) if base.transaction else []
            remove = sorted(base.transaction.remove_set) if base.transaction else []
            send(type="plan",
                 install=[nevra(p) + [p.reponame, p.downloadsize] for p in install],
                 remove=[nevra(p) for p in remove])
            # 실행기가 계획을 확인하고 계속하라고 답한 경우에만 설치한다.
            answer = sys.stdin.readline().strip()
            if answer != ("test" if request["test"] else "go"):
                return
            send(type="stage", state="DOWNLOADING")
            base.download_packages(install)
            if request["test"]:
                send(type="stage", state="TESTING")
                base.do_transaction()
                send(type="done")
                return
            send(type="stage", state="INSTALLING")
            display = Display()
            tid = base.do_transaction(display)
            send(type="done", transaction_id=str(tid) if tid is not None else None,
                 warnings=display.errors[:50])
    except Failure as exc:
        send(type="error", code=exc.code, message=str(exc))
    except dnf.exceptions.LockError as exc:
        send(type="error", code="PKG_MANAGER_BUSY", message=str(exc))
    except dnf.exceptions.DownloadError as exc:
        send(type="error", code="DOWNLOAD_FAILED", message=str(exc))
    except dnf.exceptions.Error as exc:
        send(type="error", code="PKG_MANAGER_ERROR", message=str(exc))


if __name__ == "__main__":
    main()
