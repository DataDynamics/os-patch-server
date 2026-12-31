# shellcheck shell=bash
# 대상 서버의 agent-*.sh가 source로 불러오는 공통 설정. Agent RPM에 포함된다.
set -euo pipefail

SERVICE=ospatch-agent.service
CONFIG_FILE=/etc/ospatch/agent.conf
TOKEN_FILE=/etc/ospatch/token

die() { echo "오류: $*" >&2; exit 1; }

require_root() {
    [[ $EUID -eq 0 ]] || die "root 권한이 필요합니다. sudo로 실행하십시오."
}

require_agent() {
    [[ -x /usr/bin/ospatch-agent ]] || die "Agent가 설치되지 않았습니다. 대상 서버에서 실행하는 스크립트입니다."
}
