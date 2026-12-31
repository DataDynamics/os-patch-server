#!/usr/bin/env bash
# 종료 코드: 0 실행 중, 3 중지 또는 미설치
source "$(dirname "${BASH_SOURCE[0]}")/agent-common.sh"

if [[ ! -x /usr/bin/ospatch-agent ]]; then
    echo "상태: 미설치"
    exit 3
fi
echo "버전: $(/usr/bin/ospatch-agent --version)"
echo "Patch Server: $(sed -n 's/^server *= *//p' "$CONFIG_FILE" 2>/dev/null || true)"
[[ -e "$TOKEN_FILE" ]] && echo "등록: 완료" || echo "등록: 안 됨"
echo "자동 시작: $(systemctl is-enabled "$SERVICE" 2>/dev/null || true)"
if systemctl is-active --quiet "$SERVICE"; then
    echo "상태: 실행 중"
else
    echo "상태: 중지"
    exit 3
fi
