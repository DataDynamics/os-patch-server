# shellcheck shell=bash
# 다른 스크립트가 source로 불러오는 공통 설정.
set -euo pipefail

# 심볼릭 링크를 거쳐 실행해도 같은 경로가 되어야 실행 중인 서버를 찾을 수 있다.
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
VENV="$ROOT/var/venv"
PYTHON="$VENV/bin/python"
PID_FILE="$ROOT/var/run/server.pid"
LOG_FILE="$ROOT/log/server.log"
# 로그 설정 전에 발생한 오류처럼 표준 출력으로 나온 내용을 남긴다.
CONSOLE_LOG="$ROOT/log/console.log"
export OSPATCH_CONFIG="${OSPATCH_CONFIG:-$ROOT/config/config.yaml}"
export PYTHONPATH="$ROOT/src"
export PYTHONUTF8=1

die() { echo "오류: $*" >&2; exit 1; }

require_install() {
    [[ -x "$PYTHON" ]] || die "설치되지 않았습니다. bin/server-install.sh를 먼저 실행하십시오."
}

# root로 실행해도 DB와 RPM은 Server를 실행하는 사용자의 소유로 만든다.
run_as_owner() {
    local owner
    owner="$(stat -c %U "$ROOT/var")"
    if [[ $EUID -eq 0 && "$owner" != root ]]; then
        # 감사 로그에는 실제로 실행한 계정을 남긴다.
        SUDO_USER="${SUDO_USER:-root}" runuser -u "$owner" -- "$@"
    else
        "$@"
    fi
}

# 실행 중인 서버의 PID를 출력한다. PID가 다른 프로세스에 재사용된 경우는 제외한다.
server_pid() {
    local pid
    [[ -s "$PID_FILE" ]] || return 1
    pid="$(<"$PID_FILE")"
    [[ "$pid" =~ ^[0-9]+$ && -r "/proc/$pid/cmdline" ]] || return 1
    [[ "$(tr '\0' ' ' <"/proc/$pid/cmdline" 2>/dev/null)" == "$PYTHON -m ospatch_server serve "* ]] || return 1
    echo "$pid"
}
