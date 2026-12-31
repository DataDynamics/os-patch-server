#!/usr/bin/env bash
# EL 버전별 Agent RPM을 package/agent에 만든다. rpmbuild가 필요하다.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
command -v rpmbuild >/dev/null || { echo "오류: rpmbuild가 없습니다 (rpm-build 패키지)." >&2; exit 1; }
VERSION="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$ROOT/src/ospatch_agent/__init__.py")"

temp="$(mktemp -d)"
trap 'rm -rf "$temp"' EXIT
build() {
    rpmbuild -bb --quiet --define "_topdir $temp" --define "_rpmdir $temp/out" \
        --define "srcroot $ROOT/src" --define "binroot $ROOT/bin" --define "agent_version $VERSION" \
        --define "el $1" --define "python_path $2" --define "python_dep $3" \
        "$ROOT/src/packaging/agent/ospatch-agent.spec"
}
build 7 /usr/bin/python3 python3
build 8 /usr/libexec/platform-python platform-python
build 9 /usr/bin/python3 python3
build 10 /usr/bin/python3 python3
rm -f "$ROOT"/package/agent/*.rpm
mv "$temp"/out/noarch/*.rpm "$ROOT/package/agent/"
ls -1 "$ROOT/package/agent"/*.rpm
