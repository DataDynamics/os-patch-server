#!/usr/bin/env bash
# 감사 로그를 CSV로 출력한다. 예: bin/server-audit.sh --since 2027-01-01 > audit.csv
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
require_install
umask 077
run_as_owner "$PYTHON" -m ospatch_server audit "$@"
