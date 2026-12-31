#!/usr/bin/env bash
# Agent를 중지한다. 재부팅하면 다시 시작된다. 계속 꺼 두려면 --disable을 붙인다.
source "$(dirname "${BASH_SOURCE[0]}")/agent-common.sh"
[[ $# -eq 0 || ( $# -eq 1 && "$1" == "--disable" ) ]] || die "사용법: agent-stop.sh [--disable]"
require_agent
require_root

if [[ "${1:-}" == "--disable" ]]; then
    systemctl disable --quiet "$SERVICE"
fi
systemctl stop "$SERVICE"
if systemctl is-enabled --quiet "$SERVICE" 2>/dev/null; then
    echo "중지했습니다. 재부팅하면 다시 시작됩니다."
else
    echo "중지했습니다. 재부팅해도 시작되지 않습니다."
fi
