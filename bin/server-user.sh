#!/usr/bin/env bash
# 계정 추가, 역할과 비밀번호 변경, 사용 중지. 사용법은 --help 참고
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
require_install
umask 077
run_as_owner "$PYTHON" -m ospatch_server user "$@"
