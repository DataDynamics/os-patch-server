"""패키지 목록 비교. 패키지는 (name, epoch, version, release, arch) 튜플로 다룬다."""
import hashlib
import json
from collections import defaultdict


def evr(package):
    _, epoch, version, release, _ = package
    return "{}{}-{}".format("{}:".format(epoch) if epoch else "", version, release)


def describe(before, after, repos=None):
    """두 목록의 차이를 이력 형식으로 바꾼다."""
    repos = repos or {}
    groups = defaultdict(lambda: ([], [], []))
    for package in before - after:
        groups[package[0], package[4]][0].append(package)
    for package in after - before:
        groups[package[0], package[4]][1].append(package)
    for package in before & after:
        if (package[0], package[4]) in groups:
            groups[package[0], package[4]][2].append(package)
    changes = []

    def add(action, name, arch, old, new):
        changes.append({
            "action": action, "name": name, "arch": arch, "old_evr": evr(old) if old else "",
            "new_evr": evr(new) if new else "", "repo": repos.get(new, "") if new else "",
        })

    for (name, arch), (removed, added, kept) in sorted(groups.items()):
        # 커널처럼 여러 버전이 공존하는 패키지는 짝을 지으면 엉뚱한 업그레이드로 보인다.
        if len(removed) == 1 and len(added) == 1 and not kept:
            add("upgrade", name, arch, removed[0], added[0])
            continue
        for package in sorted(added):
            add("install", name, arch, None, package)
        for package in sorted(removed):
            add("remove", name, arch, package, None)
    return changes


def plan_hash(install, remove):
    """설치하고 제거할 패키지만으로 계산한다. repo 이름이나 순서가 달라도 같은 계획이다."""
    data = {"install": sorted(map(list, install)), "remove": sorted(map(list, remove))}
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
