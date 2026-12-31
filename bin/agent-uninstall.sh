#!/usr/bin/env bash
# Agent를 제거한다. 등록 정보, 작업 기록, 로그는 남기며, --purge를 붙이면 함께 지운다.
source "$(dirname "${BASH_SOURCE[0]}")/agent-common.sh"

# 실행 중에 자신의 파일을 지우므로 전체를 먼저 읽도록 함수로 둔다.
main() {
    [[ $# -eq 0 || ( $# -eq 1 && "$1" == "--purge" ) ]] || die "사용법: agent-uninstall.sh [--purge]"
    require_root
    require_agent
    if rpm -q ospatch-agent >/dev/null 2>&1; then
        die "RPM으로 설치한 Agent입니다. 'rpm -e ospatch-agent'로 제거하십시오."
    fi
    stop_for_change
    systemctl disable --quiet "$SERVICE" 2>/dev/null || true
    rm -f "$UNIT_FILE" "$COMMAND"
    rm -rf "$INSTALL_DIR" "$INSTALL_DIR.new" "$INSTALL_DIR.old"
    systemctl daemon-reload
    if [[ "${1:-}" == "--purge" ]]; then
        rm -rf "$CONFIG_DIR" "$STATE_DIR" "$LOG_DIR"
        echo "제거했습니다. 등록 정보, 작업 기록, 로그도 지웠습니다. TUI에서 이 서버를 폐기하십시오."
    else
        echo "제거했습니다. 등록 정보($CONFIG_DIR)와 작업 기록($STATE_DIR), 로그($LOG_DIR)는 남겨 두었습니다."
    fi
    exit 0
}
main "$@"
