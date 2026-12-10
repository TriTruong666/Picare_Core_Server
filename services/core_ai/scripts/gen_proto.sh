#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVICE_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
CORE_PROTO="${SERVICE_DIR}/../../proto/auth.proto"
OUT_DIR="${SERVICE_DIR}/app/contracts"

if [ -f "${CORE_PROTO}" ]; then
  cp "${CORE_PROTO}" "${OUT_DIR}/auth.proto"
fi

cd "${SERVICE_DIR}"
uv run python -m grpc_tools.protoc \
  -I "${OUT_DIR}" \
  --python_out="${OUT_DIR}" \
  --pyi_out="${OUT_DIR}" \
  --grpc_python_out="${OUT_DIR}" \
  "${OUT_DIR}/auth.proto"

# Rewrite generated top-level import to package-relative import so `app.contracts` imports cleanly
uv run python -c "
from pathlib import Path
p = Path('${OUT_DIR}/auth_pb2_grpc.py')
text = p.read_text(encoding='utf-8')
updated = text.replace('import auth_pb2 as auth__pb2', 'from . import auth_pb2 as auth__pb2')
p.write_text(updated, encoding='utf-8')
"

echo "Generated gRPC contracts in ${OUT_DIR}"
