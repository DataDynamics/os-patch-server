#!/usr/bin/env bash
set -euo pipefail
BIN="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
"$BIN/agent-stop.sh"
exec "$BIN/agent-start.sh"
