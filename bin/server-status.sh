#!/usr/bin/env bash
# 종료 코드: 0 정상, 1 프로세스는 있으나 응답 이상, 3 중지 또는 미설치
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
if [[ ! -x "$PYTHON" ]]; then
    echo "상태: 미설치 (bin/server-install.sh를 실행하십시오)"
    exit 3
fi

if ! pid="$(server_pid)"; then
    echo "상태: 중지"
    exit 3
fi
echo "PID: $pid (실행 시간 $(ps -o etime= -p "$pid" | tr -d ' '))"
echo "로그: $LOG_FILE"
if version="$("$PYTHON" -m ospatch_server health 2>&1)"; then
    echo "상태: 정상 (버전 $version, DB 연결됨)"
else
    echo "상태: 응답 이상 ($version)"
    exit 1
fi
