#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
"${PYTHON:-python3}" -B authoring/audit_split.py >&2
"${PYTHON:-python3}" -B authoring/research.py --split evaluation |
    "${PYTHON:-python3}" -B authoring/reward_audit.py
