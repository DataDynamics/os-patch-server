#!/usr/bin/env bash
set -euo pipefail
BIN="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
"$BIN/stop.sh"
exec "$BIN/start.sh"
