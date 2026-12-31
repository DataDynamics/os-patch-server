#!/usr/bin/env bash
# Agent 설치 파일(tar.gz)을 package/agent에 만든다. 모든 대상 OS에 같은 파일을 쓴다.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$ROOT/src/ospatch_agent/__init__.py")"
NAME="ospatch-agent-$VERSION"

temp="$(mktemp -d)"
trap 'rm -rf "$temp"' EXIT
install -d -m 0755 "$temp/$NAME" "$temp/$NAME/bin" "$temp/$NAME/lib" "$temp/$NAME/lib/ospatch_agent"
install -m 0755 "$ROOT"/bin/agent-*.sh "$temp/$NAME/bin/"
install -m 0644 "$ROOT"/src/ospatch_agent/*.py "$temp/$NAME/lib/ospatch_agent/"
install -m 0644 "$ROOT/src/packaging/agent/__main__.py" "$temp/$NAME/lib/"
install -m 0644 "$ROOT/src/packaging/agent/ospatch-agent.service" "$temp/$NAME/"

mkdir -p "$ROOT/package/agent"
tar -C "$temp" --owner=0 --group=0 -czf "$temp/$NAME.tar.gz" "$NAME"
# 예전 버전을 잘못 배포하지 않도록 이 스크립트가 만든 파일만 지운다.
rm -f "$ROOT"/package/agent/ospatch-agent-*.tar.gz "$ROOT"/package/agent/ospatch-agent-*.rpm
mv "$temp/$NAME.tar.gz" "$ROOT/package/agent/"
echo "$ROOT/package/agent/$NAME.tar.gz"
