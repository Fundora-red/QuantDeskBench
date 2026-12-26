#!/bin/sh
set -eu
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
mkdir -p /app/submission
cp "${SCRIPT_DIR}/cov_estimator.py" /app/submission/cov_estimator.py
cp "${SCRIPT_DIR}/portfolio_builder.py" /app/submission/portfolio_builder.py
