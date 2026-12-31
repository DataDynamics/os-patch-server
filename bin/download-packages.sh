#!/usr/bin/env bash
# 인터넷이 되는 PC에서 실행한다. Server용 wheel(x86_64, Python 3.12)을 package/wheels에 받는다.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST="$ROOT/package/wheels"

# 이전 버전이 섞이지 않도록 새로 받은 뒤 교체한다.
temp="$(mktemp -d "$ROOT/package/.wheels.XXXXXX")"
trap 'rm -rf "$temp"' EXIT
"${OSPATCH_PYTHON:-python3}" -m pip download --disable-pip-version-check --dest "$temp" \
    --only-binary=:all: --implementation cp --python-version 3.12 \
    --platform manylinux2014_x86_64 --platform manylinux_2_17_x86_64 --platform manylinux_2_28_x86_64 \
    -r "$ROOT/package/requirements.txt"
rm -f "$DEST"/*.whl
mv "$temp"/*.whl "$DEST/"
(cd "$DEST" && sha256sum -- *.whl >SHA256SUMS)
echo "완료: $DEST ($(find "$DEST" -name '*.whl' | wc -l)개)"
