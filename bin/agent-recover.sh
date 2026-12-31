#!/usr/bin/env bash
# 설치 중 전원이 끊긴 서버의 RPM DB를 설치 직전 상태로 되돌린다. 그 뒤 TUI에서 다시 패치한다.
# 이미 바뀐 파일은 그대로 두며, 다시 패치하면 바뀌던 패키지를 모두 새로 설치해 상태가 맞춰진다.
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/agent-common.sh"

require_root
require_agent
[[ $# -eq 0 ]] || die "사용법: sudo agent-recover.sh"

shopt -s nullglob
backups=("$STATE_DIR"/jobs/*/rpmdb)
[[ ${#backups[@]} -eq 1 ]] || die "되돌릴 RPM DB 백업이 없습니다. 설치가 중단된 서버에서만 실행합니다."
backup="${backups[0]}"
[[ -e "$(dirname "$backup")/result.json" ]] ||
    die "작업이 끝났는지 아직 확인하지 못했습니다. 부팅 직후라면 1분 뒤 다시 실행하십시오."

stop_for_change
trap '[[ $was_active -eq 0 ]] || systemctl start "$SERVICE"' EXIT

# 설치 스크립트가 만든 라이브러리 목록(ld.so.cache)이 비면 네트워크 등 여러 서비스가 시작되지 못한다.
ldconfig

dbpath="$(cat "$backup/.dbpath")"
[[ "$dbpath" == /*/* ]] || die "RPM DB 경로가 올바르지 않습니다: $dbpath"
broken="$dbpath.broken-$(date +%Y%m%d%H%M%S)"
rm -rf "$dbpath.restore"
cp -a "$backup" "$dbpath.restore"
rm -f "$dbpath.restore/.dbpath"
# 이 스크립트가 도중에 중단되었으면 이미 옮겨져 있다.
[[ ! -d "$dbpath" ]] || mv "$dbpath" "$broken"
mv "$dbpath.restore" "$dbpath"
if command -v restorecon >/dev/null; then
    restorecon -R "$dbpath"
fi
# yum이 중단된 트랜잭션을 이어서 하라고 안내하지 않게 한다. 되돌린 DB와 맞지 않는다.
rm -f /var/lib/yum/transaction-all.* /var/lib/yum/transaction-done.*

if [[ "$(LC_ALL=C rpm -q rpm 2>&1 || true)" == *"NSS library"* ]]; then
    # EL7: 버전이 서로 맞아야 하는 nss 라이브러리 중 일부만 바뀌면 rpm이 실행되지 않는다.
    # rpm2cpio는 같은 오류를 내면서도 파일을 꺼내므로 새 라이브러리로 rpm을 실행해 마저 설치한다.
    echo "nss 라이브러리를 복구합니다."
    # /tmp는 noexec일 수 있어 라이브러리를 불러오지 못한다.
    temp="$(mktemp -d -p "$INSTALL_DIR")"
    mapfile -t rpms < <(find /var/cache/yum -name 'nss-*.rpm' -o -name 'nspr-*.rpm')
    [[ ${#rpms[@]} -gt 0 ]] || die "/var/cache/yum에 nss RPM이 없습니다. 같은 버전의 nss와 nspr RPM을 넣고 다시 실행하십시오."
    for file in "${rpms[@]}"; do
        (cd "$temp" && rpm2cpio "$file" 2>/dev/null | cpio -idmu --quiet) || true
    done
    LD_LIBRARY_PATH="$temp/usr/lib64" rpm -U --replacepkgs --nosignature "${rpms[@]}"
    rm -rf "$temp"
fi

errors="$(LC_ALL=C rpm -qa 2>&1 >/dev/null | grep '^error:' || true)"
[[ -z "$errors" ]] || die "RPM이 아직 정상이 아닙니다: $errors"
rm -rf "$backup"
sync
echo "RPM DB를 되돌렸습니다(패키지 $(rpm -qa | wc -l)개). 이전 DB: $broken"
echo "TUI에서 미리 보기부터 다시 실행해 설치하십시오. 설치가 끝나기 전에 재부팅하지 마십시오."
