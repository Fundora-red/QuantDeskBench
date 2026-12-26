#!/bin/sh
set -eu
here="$(cd "$(dirname "$0")" && pwd)"
log=/logs/verifier
mkdir -p "$log"
rm -f "$log"/reward.txt "$log"/reward.json "$log"/metrics.json "$log"/report.json "$log"/failure.json "$log"/score_breakdown.json "$log"/verification_report.json
rc=0
python3 -I -B "$here/grade.py" "$@" || rc=$?
python3 -I -B - "$rc" <<'PY'
import json
import sys
from pathlib import Path

logs = Path("/logs/verifier")
metrics = logs / "metrics.json"
if not metrics.exists() and (logs / "report.json").exists():
    metrics.write_bytes((logs / "report.json").read_bytes())
report = json.loads(metrics.read_text()) if metrics.exists() else {}
failed = int(sys.argv[1]) or report.get("reward") is None or not (logs / "reward.txt").exists()
if failed:
    (logs / "reward.txt").unlink(missing_ok=True)
    report.update(status="infrastructure_error", reward=None)
    (logs / "failure.json").write_text(json.dumps(report, indent=2))
    metrics.write_text(json.dumps(report, indent=2))
else:
    parts = report.get("components", report.get("metrics", report))
    (logs / "score_breakdown.json").write_text(json.dumps(parts, indent=2))
summary = {"status": report["status"], "reward": report["reward"]}
(logs / "verification_report.json").write_text(json.dumps(summary, indent=2))
sys.exit(2 if failed else 0)
PY
