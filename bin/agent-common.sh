# shellcheck shell=bash
# 대상 서버의 agent-*.sh가 source로 불러오는 공통 설정. Agent 설치 파일에 포함된다.
set -euo pipefail

SERVICE=ospatch-agent.service
UNIT_FILE=/etc/systemd/system/$SERVICE
COMMAND=/usr/bin/ospatch-agent
INSTALL_DIR=/usr/lib/ospatch-agent
CONFIG_DIR=/etc/ospatch
CONFIG_FILE=$CONFIG_DIR/agent.conf
TOKEN_FILE=$CONFIG_DIR/token
STATE_DIR=/var/lib/ospatch
LOG_DIR=/var/log/ospatch

die() { echo "오류: $*" >&2; exit 1; }

require_root() {
    [[ $EUID -eq 0 ]] || die "root 권한이 필요합니다. sudo로 실행하십시오."
}

require_agent() {
    [[ -x "$COMMAND" ]] || die "Agent가 설치되지 않았습니다. 대상 서버에서 실행하는 스크립트입니다."
}

# Agent를 멈춘다. 패치 작업이 진행 중이면 Agent를 되돌리고 중단한다.
# 작업은 별도 unit이고 실행 중에 프로그램 파일을 읽으므로 그동안 파일을 바꾸면 안 된다.
stop_for_change() {
    was_active=0
    if systemctl is-active --quiet "$SERVICE"; then
        was_active=1
        systemctl stop "$SERVICE"
    fi
    local running
    running="$(systemctl list-units --no-legend --state=activating,active,deactivating 'ospatch-job-*')"
    if [[ -n "$running" ]]; then
        [[ $was_active -eq 0 ]] || systemctl start "$SERVICE"
        die "패치 작업이 진행 중입니다. 끝난 뒤 다시 실행하십시오."
    fi
}
