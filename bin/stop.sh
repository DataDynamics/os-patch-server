#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

if ! pid="$(server_pid)"; then
    rm -f "$PID_FILE"
    echo "실행 중이 아닙니다."
    exit 0
fi
kill "$pid"
for _ in {1..20}; do
    if ! server_pid >/dev/null; then
        rm -f "$PID_FILE"
        echo "중지했습니다."
        exit 0
    fi
    sleep 1
done
die "20초 안에 종료되지 않았습니다 (PID $pid). 로그를 확인하십시오: $LOG_FILE"
