#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
require_install
exec "$PYTHON" -m ospatch_tui
