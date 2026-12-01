#!/usr/bin/env bash
# FuseLabel 一键部署（Linux / macOS）—— 逻辑在 quickstart.py，跨平台共用
set -euo pipefail
cd "$(dirname "$0")"
PY=python3
command -v "$PY" >/dev/null 2>&1 || PY=python
exec "$PY" quickstart.py "$@"
