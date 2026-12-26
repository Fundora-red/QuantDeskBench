"""Check score contributions from an author report without another replay."""

import json
import math
from pathlib import Path
import sys


def check(report):
    cfg = json.loads(
        (Path(__file__).resolve().parents[1] / "tests/scoring_anchors.json").read_text()
    )
    anchors = cfg["baselines"]
    weights = sum(a["weight"] for a in anchors.values())

    def check_value(actual, expected):
        if not math.isfinite(actual) or not math.isclose(
            actual, expected, rel_tol=1e-10, abs_tol=1e-12
        ):
            raise ValueError(f"Mismatch: {actual} != {expected}")

    if not report["methods"]:
        raise ValueError("No methods")
    for name, row in report["methods"].items():
        if not row["valid"]:
            check_value(row["reward"], 0.0)
            continue
        total = 0.0
        for key, item in anchors.items():
            base = report["baseline_vols"][key]
            gain = (base - row["vol"]) / max(base, 1e-8)
            z = (gain - item["m"]) / item["s"]
            value = 0.5 * (1 + z / math.hypot(1, z))
            contribution = value * item["weight"] / weights
            check_value(row["g_" + key], gain)
            check_value(row["score_" + key], value)
            check_value(row["contribution_" + key], contribution)
            total += contribution
        check_value(row["reward"], total)
    return dict(
        split=report["split"]["split"], methods_checked=len(report["methods"]), consistent=True
    )


if __name__ == "__main__":
    print(json.dumps(check(json.load(sys.stdin))))
