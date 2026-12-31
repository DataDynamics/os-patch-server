#!/usr/bin/env bash
# 실행 중에도 사용할 수 있다. 결과는 var/backup에 저장된다.
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
require_install
umask 077
"$PYTHON" -m ospatch_server backup
