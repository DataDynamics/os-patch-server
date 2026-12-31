#!/usr/bin/env bash
# RPM 반입, 목록, 삭제. 사용법은 bin/server-repo.sh import --help 참고
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
require_install
umask 077

mounts=()
cleanup() {
    local dir
    for dir in "${mounts[@]}"; do
        umount "$dir" && rmdir "$dir"
    done
}
trap cleanup EXIT

args=()
for arg in "$@"; do
    if [[ "$arg" == *.iso && -f "$arg" ]]; then
        [[ $EUID -eq 0 ]] || die "ISO를 마운트하려면 root 권한이 필요합니다."
        dir="$(mktemp -d)"
        mount -o loop,ro "$arg" "$dir" || { rmdir "$dir"; die "ISO를 마운트하지 못했습니다: $arg"; }
        mounts+=("$dir")
        arg="$dir"
    fi
    args+=("$arg")
done

# ISO 때문에 root로 실행해도 DB와 RPM은 Server를 실행하는 사용자의 소유로 만든다.
run=()
owner="$(stat -c %U "$ROOT/var")"
if [[ $EUID -eq 0 && "$owner" != root ]]; then
    run=(runuser -u "$owner" --)
fi
"${run[@]}" "$PYTHON" -m ospatch_server repo "${args[@]}"
