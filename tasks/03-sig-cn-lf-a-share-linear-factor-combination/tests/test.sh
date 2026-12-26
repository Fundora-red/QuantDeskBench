#!/usr/bin/env bash
set -euo pipefail

export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
exec python /tests/grade.py \
    --end 1510 \
    --score-start 1294 \
    --calendar-sha256 5441a762b23211d923314646bcafabb8e70ecc702ea0cd0302a8f6702d589704
