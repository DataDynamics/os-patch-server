#!/usr/bin/env bash
# DB와 config.yaml을 백업한다. 실행 중에도 사용할 수 있다. 사용법은 --help 참고
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
require_install
umask 077
run_as_owner "$PYTHON" -m ospatch_server backup "$@"
