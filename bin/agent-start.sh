#!/usr/bin/env bash
# Agent를 시작하고, 재부팅 후에도 자동으로 시작되게 한다.
source "$(dirname "${BASH_SOURCE[0]}")/agent-common.sh"
require_agent
require_root
[[ -s "$TOKEN_FILE" ]] ||
    die "등록되지 않았습니다. 'sudo ospatch-agent enroll --server http://<Patch Server>:11111'을 먼저 실행하십시오."

if systemctl is-active --quiet "$SERVICE"; then
    echo "이미 실행 중입니다."
    exit 0
fi
systemctl enable --quiet "$SERVICE"
systemctl start "$SERVICE"
# 시작 직후 종료되는 경우를 확인한다.
sleep 2
systemctl is-active --quiet "$SERVICE" ||
    die "시작 직후 종료되었습니다. $LOG_DIR/agent.log 또는 'journalctl -u ospatch-agent'를 확인하십시오."
echo "시작했습니다. 로그: $LOG_DIR/agent.log"
