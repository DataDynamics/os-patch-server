#!/usr/bin/env bash
# Agent를 설치하거나 업데이트한다. 압축을 푼 디렉터리에서 실행한다.
# 사용법: sudo bash bin/agent-install.sh [--server http://<Patch Server>:11111]
# /tmp가 noexec인 서버에서도 되도록 bash로 실행한다.
source "$(dirname "${BASH_SOURCE[0]}")/agent-common.sh"
SOURCE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
umask 022

server=""
if [[ $# -eq 2 && "$1" == "--server" && -n "$2" ]]; then
    server="$2"
elif [[ $# -ne 0 ]]; then
    die "사용법: agent-install.sh [--server http://<Patch Server>:11111]"
fi
[[ -f "$SOURCE/lib/ospatch_agent/main.py" ]] ||
    die "설치 파일이 없습니다. package/agent/ospatch-agent-<버전>.tar.gz를 대상 서버에서 풀고 실행하십시오."
require_root
command -v systemctl >/dev/null || die "systemd가 필요합니다."

# dnf를 쓰는 OS에서는 dnf 모듈이 있는 OS 기본 Python이어야 한다.
check="import sys; assert sys.version_info >= (3, 6)"
if command -v dnf >/dev/null; then
    check+="; import dnf"
fi
python=""
for candidate in /usr/libexec/platform-python /usr/bin/python3; do
    if [[ -x "$candidate" ]] && "$candidate" -s -c "$check" 2>/dev/null; then
        python="$candidate"
        break
    fi
done
[[ -n "$python" ]] ||
    die "사용할 수 있는 Python 3.6 이상이 없습니다. CentOS 7은 OS 패키지 python3를 먼저 설치하십시오(package/README.md 참고)."

stop_for_change
# 여기부터 실패하면 Agent가 멈춘 채로 남으므로 알린다.
trap 'echo "오류: 설치를 끝내지 못했습니다. 원인을 해결하고 다시 실행하십시오." >&2' ERR
if rpm -q ospatch-agent >/dev/null 2>&1; then
    echo "RPM으로 설치한 이전 Agent를 제거합니다. 등록 정보와 작업 기록은 유지됩니다."
    rpm -e ospatch-agent
fi

rm -rf "$INSTALL_DIR.new" "$INSTALL_DIR.old"
install -d -m 0755 "$INSTALL_DIR.new" "$INSTALL_DIR.new/ospatch_agent" "$INSTALL_DIR.new/bin" "$CONFIG_DIR"
install -d -m 0700 "$STATE_DIR" "$LOG_DIR"
install -m 0644 "$SOURCE/lib/__main__.py" "$INSTALL_DIR.new/"
install -m 0644 "$SOURCE"/lib/ospatch_agent/*.py "$INSTALL_DIR.new/ospatch_agent/"
install -m 0644 "$SOURCE/bin/agent-common.sh" "$INSTALL_DIR.new/bin/"
for name in start stop restart status recover uninstall; do
    install -m 0755 "$SOURCE/bin/agent-$name.sh" "$INSTALL_DIR.new/bin/"
done
cat >"$COMMAND.new" <<EOF
#!/bin/sh
export PYTHONIOENCODING=utf-8
exec $python -s -B $INSTALL_DIR "\$@"
EOF
chmod 0755 "$COMMAND.new"

if [[ -e "$INSTALL_DIR" ]]; then
    mv "$INSTALL_DIR" "$INSTALL_DIR.old"
fi
mv "$INSTALL_DIR.new" "$INSTALL_DIR"
mv -f "$COMMAND.new" "$COMMAND"
install -m 0644 "$SOURCE/$SERVICE" "$UNIT_FILE"
rm -rf "$INSTALL_DIR.old"
if command -v restorecon >/dev/null; then
    restorecon -R "$INSTALL_DIR" "$COMMAND" "$UNIT_FILE" "$CONFIG_DIR" "$STATE_DIR" "$LOG_DIR"
fi
systemctl daemon-reload
trap - ERR
echo "설치했습니다: ospatch-agent $("$COMMAND" --version), Python $python"

if [[ -s "$TOKEN_FILE" ]]; then
    [[ -z "$server" ]] || echo "이미 등록된 서버라 --server는 적용하지 않았습니다."
    if [[ $was_active -eq 1 || -n "$server" ]]; then
        "$INSTALL_DIR/bin/agent-start.sh"
    else
        echo "Agent는 중지된 상태입니다. 시작: sudo $INSTALL_DIR/bin/agent-start.sh"
    fi
elif [[ -n "$server" ]]; then
    "$COMMAND" enroll --server "$server"
    "$INSTALL_DIR/bin/agent-start.sh"
else
    echo "다음 단계: sudo ospatch-agent enroll --server http://<Patch Server>:11111"
    echo "          sudo $INSTALL_DIR/bin/agent-start.sh"
fi
