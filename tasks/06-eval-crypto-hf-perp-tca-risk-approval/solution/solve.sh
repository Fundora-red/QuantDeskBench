#!/usr/bin/env bash
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SUB_DIR="${SUBMISSION_DIR:-/app/submission}"
DATA_DIR="${DATA_DIR:-/data/input_files}"

mkdir -p "$SUB_DIR"
cp "$HERE/reference_engine.py" "$SUB_DIR/tca_engine.py"
chmod +x "$SUB_DIR/tca_engine.py"

python3 -I -B "$SUB_DIR/tca_engine.py" \
  --data-dir "$DATA_DIR" \
  --config "$DATA_DIR/spec/contract.json" \
  --out-json "$SUB_DIR/tca_risk_report.json" \
  --out-csv "$SUB_DIR/bucket_execution.csv" \
  --out-memo "$SUB_DIR/risk_decision_memo.md"
