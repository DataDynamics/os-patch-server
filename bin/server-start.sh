#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
require_install
umask 077
mkdir -p "$ROOT/var/run" "$ROOT/log"

# 동시에 두 번 실행되는 것을 막는다.
exec 9>"$ROOT/var/run/start.lock"
flock -n 9 || die "다른 server-start.sh가 실행 중입니다."

if pid="$(server_pid)"; then
    echo "이미 실행 중입니다 (PID $pid)."
    exit 0
fi
"$PYTHON" -m ospatch_server check-config
"$PYTHON" -m ospatch_server migrate || die "DB 준비에 실패했습니다. config.yaml의 database.path와 디스크 여유 공간을 확인하십시오."

cd "$ROOT"
setsid "$PYTHON" -m ospatch_server serve >>"$CONSOLE_LOG" 2>&1 </dev/null 9>&- &
pid=$!
echo "$pid" >"$PID_FILE"
for _ in {1..30}; do
    if ! kill -0 "$pid" 2>/dev/null; then
        rm -f "$PID_FILE"
        tail -qn 15 "$CONSOLE_LOG" "$LOG_FILE" >&2 2>/dev/null || true
        die "서버가 시작 중 종료되었습니다."
    fi
    if "$PYTHON" -m ospatch_server health >/dev/null 2>&1 && kill -0 "$pid" 2>/dev/null; then
        echo "시작했습니다 (PID $pid). 로그: $LOG_FILE"
        exit 0
    fi
    sleep 1
done
die "서버가 응답하지 않습니다 (PID $pid). 로그: $LOG_FILE"
