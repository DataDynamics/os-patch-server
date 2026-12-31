#!/usr/bin/env bash
# package/wheels의 파일만 사용해 설치한다. 인터넷이 필요 없으며 다시 실행해도 안전하다.
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

BASE_PYTHON="${OSPATCH_PYTHON:-python3.12}"
command -v "$BASE_PYTHON" >/dev/null || die "$BASE_PYTHON 이 없습니다. package/README.md를 참고하십시오."
"$BASE_PYTHON" -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))' || die "Python 3.12가 필요합니다."
compgen -G "$ROOT/package/wheels/*.whl" >/dev/null ||
    die "package/wheels가 비어 있습니다. 인터넷이 되는 PC에서 bin/download-packages.sh를 실행하십시오."

umask 077
mkdir -p "$ROOT/var/run" "$ROOT/log" "$ROOT/db"
# 다른 OS 계정도 자기 계정으로 TUI를 실행할 수 있도록 프로그램만 읽기를 허용한다.
umask 022
[[ -x "$PYTHON" ]] || "$BASE_PYTHON" -m venv "$VENV"
"$PYTHON" -m pip install --quiet --disable-pip-version-check --no-index \
    --find-links "$ROOT/package/wheels" -r "$ROOT/package/requirements.txt"
chmod go+x "$ROOT/var"
chmod -R go+rX "$VENV"

echo "설치 완료. bin/server-start.sh로 시작하십시오."
