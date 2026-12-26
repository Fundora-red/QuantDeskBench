#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
exec "${PYTHON:-python3}" -B authoring/research.py --split evaluation --methods LW EWMA Oracle
