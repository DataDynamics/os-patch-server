#!/usr/bin/env bash
set -euo pipefail
BIN="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
"$BIN/server-stop.sh"
exec "$BIN/server-start.sh"
