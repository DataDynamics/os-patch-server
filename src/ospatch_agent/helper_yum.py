# -*- coding: utf-8 -*-
"""EL7용. yum API가 Python 2 전용이라 /usr/bin/python(2.7)으로 실행한다.

입출력 규칙은 helper_dnf.py와 같다. 이 파일만 Python 2 문법을 따른다.
"""
from __future__ import print_function

import fcntl
import json
import os
import sys

import yum
import yum.Errors
import yum.callbacks
import yum.rpmtrans

import durable


class Failure(Exception):
    def __init__(self, code, message):
        Exception.__init__(self, message)
        self.code = code
        self.text = message


def text(value):
    return value if isinstance(value, unicode) else str(value).decode("utf-8", "replace")  # noqa: F821


class Display(yum.rpmtrans.RPMBaseCallback):
    def __init__(self):
        yum.rpmtrans.RPMBaseCallback.__init__(self)
        self.errors = []
        self.flusher = durable.Flusher()

    def event(self, package, action, te_current, te_total, ts_current, ts_total):
        self.flusher.progress(te_current, te_total)
        if te_current == te_total:
            print("[%s/%s] %s %s" % (ts_current, ts_total, self.action.get(action, action), package))
            sys.stdout.flush()

    def scriptout(self, package, msgs):
        if msgs:
            print(msgs)
            sys.stdout.flush()

    def errorlog(self, msg):
        self.errors.append(text(msg))
        print(msg)
        sys.stdout.flush()


def protocol_stream():
    fd = os.dup(1)
    fcntl.fcntl(fd, fcntl.F_SETFD, fcntl.FD_CLOEXEC)
    os.dup2(2, 1)
    return os.fdopen(fd, "w")


def nevra(package):
    return [package.name, int(package.epoch), package.version, package.release, package.arch]


def prepare(base, request):
    base.conf.assumeyes = True
    base.conf.exclude = list(base.conf.exclude) + [str(p) for p in request["exclude"]]
    for source in request["sources"]:
        base.add_enable_repo(str(source["id"]), baseurls=[str(source["url"])], proxy="_none_")
    wanted = set(str(repo) for repo in request["repos"])
    wanted |= set(str(source["id"]) for source in request["sources"])
    missing = wanted - set(base.repos.repos)
    if missing:
        raise Failure("REPO_NOT_FOUND", u"repo가 없습니다: " + u", ".join(sorted(missing)))
    for repo in base.repos.repos.values():
        if wanted:
            repo.enable() if repo.id in wanted else repo.disable()
        repo.gpgcheck = False
        repo.repo_gpgcheck = False
        repo.metadata_expire = 0
        repo.mdpolicy = "group:main"
        repo.skip_if_unavailable = False
    if not base.repos.listEnabled():
        raise Failure("NO_REPO", u"활성화된 repo가 없습니다")
    try:
        base.repos.populateSack()
    except yum.Errors.RepoError as exc:
        raise Failure("REPO_UNAVAILABLE",
                      u"%s (사용할 repo만 지정해 다시 시도하십시오)" % text(exc))


def select(base, request):
    if request["mode"] == "security":
        raise Failure("NO_ADVISORY_DATA",
                      u"CentOS 7 repo에는 보안 권고 정보가 없어 보안 업데이트를 구분할 수 없습니다")
    if request["mode"] == "all":
        base.update()
    else:
        for name in request["packages"]:
            name = str(name)
            installed = base.rpmdb.searchNevra(name=name)
            if request["mode"] == "packages" and not installed:
                raise Failure("PACKAGE_NOT_FOUND", u"설치되어 있지 않습니다: " + text(name))
            if not base.pkgSack.searchNevra(name=name):
                raise Failure("PACKAGE_NOT_FOUND", u"repo에 없습니다: " + text(name))
            base.update(name=name) if installed else base.install(name=name)
    code, messages = base.buildTransaction()
    if code == 1:
        raise Failure("DEPSOLVE_FAILED", u"\n".join(text(m) for m in messages))


def main():
    out = protocol_stream()

    def send(**message):
        out.write(json.dumps(message) + "\n")
        out.flush()

    request = json.loads(sys.stdin.readline())
    base = yum.YumBase()
    try:
        base.preconf.debuglevel = 1
        base.doLock()
        prepare(base, request)
        select(base, request)
        members = base.tsInfo.getMembers()
        install = [m.po for m in members if m.ts_state in ("i", "u")]
        remove = [m.po for m in members if m.ts_state in ("e", "od", "ud")]
        send(type="plan", install=[nevra(p) + [p.repoid, int(p.size)] for p in install],
             remove=[nevra(p) for p in remove])
        answer = sys.stdin.readline().strip()
        if answer != ("test" if request["test"] else "go"):
            return
        send(type="stage", state="DOWNLOADING")
        problems = base.downloadPkgs(install)
        if problems:
            raise Failure("DOWNLOAD_FAILED", u"\n".join(
                u"%s: %s" % (text(p), u", ".join(text(e) for e in errors))
                for p, errors in problems.items()))
        if request["test"]:
            send(type="stage", state="TESTING")
            # processTransaction이 실제 설치 직전에 하는 시험과 같다.
            base._doTestTransaction(None, display=Display())
            send(type="done")
            return
        send(type="stage", state="INSTALLING")
        display = Display()
        base.processTransaction(callback=yum.callbacks.ProcessTransBaseCallback(),
                                rpmTestDisplay=Display(), rpmDisplay=display)
        last = base.history.last()
        send(type="done", transaction_id=str(last.tid) if last else None,
             warnings=display.errors[:50])
    except Failure as exc:
        send(type="error", code=exc.code, message=exc.text)
    except yum.Errors.LockError as exc:
        send(type="error", code="PKG_MANAGER_BUSY", message=text(exc))
    except yum.Errors.YumBaseError as exc:
        send(type="error", code="PKG_MANAGER_ERROR", message=text(exc))
    finally:
        base.closeRpmDB()
        base.doUnlock()


if __name__ == "__main__":
    main()
