#!/usr/bin/env bash
# 백업 파일로 DB를 되돌린다. Server를 멈춘 뒤 실행한다. 사용법은 --help 참고
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
require_install
umask 077
if [[ " $* " != *" -h "* && " $* " != *" --help "* ]]; then
    # root 소유로 만들면 이후 server-start.sh가 이 파일을 열지 못한다.
    run_as_owner mkdir -p "$ROOT/var/run"
    run_as_owner touch "$ROOT/var/run/start.lock"
    # 복구하는 동안 Server가 시작되지 않게 한다.
    exec 9>"$ROOT/var/run/start.lock"
    flock -n 9 || die "server-start.sh 또는 다른 복구가 실행 중입니다."
    if server_pid >/dev/null || run_as_owner "$PYTHON" -m ospatch_server health >/dev/null 2>&1; then
        die "Server가 실행 중입니다. bin/server-stop.sh로 멈춘 뒤 다시 실행하십시오."
    fi
fi
run_as_owner "$PYTHON" -m ospatch_server restore "$@"
