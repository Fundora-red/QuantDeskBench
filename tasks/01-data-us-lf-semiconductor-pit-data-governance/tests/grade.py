"""Trusted scoring and causal input preparation. No answers are available to candidate jobs."""

import hashlib
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from cases import Cases, target_view
from runner import Invalid, files, invoke, setup
from scoring import (
    ENG,
    PRED,
    aggregate,
    aligned,
    avg,
    engineering,
    identifier,
    losses,
    valid_predictions,
)

PRIVATE = Path("/data/private")
PUBLIC = Path("/data/input_files")


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def summary(snapshots, routes, scale, precisions=None):
    parts = {}
    for name, weight in ENG.items():
        vals = [s[name] for s in snapshots if s[name] is not None]
        if not vals:
            raise RuntimeError("No eligible engineering cases for " + name)
        parts[name] = weight * avg(vals)
    details = {}
    precisions = precisions or {}
    for path, w in (("end_to_end", 0.6), ("standard", 0.4)):
        model, details[path] = aggregate(routes[path], scale, precisions.get(path, 1.0))
        parts.update({path + "_" + k: w * s for k, s in model.items()})
    total = min(1.0, sum(parts.values()) / 100)
    return dict(
        status="evaluated", passed=total >= 1 - 1e-10, reward=total, points=parts, diagnostics=details
    )


def evaluate(path):
    code = files(path)
    c = Cases(PUBLIC, PRIVATE)
    config = json.loads((PRIVATE / "raw_calibration.json").read_text())
    setup()
    results = []
    routes = defaultdict(list)
    statuses = Counter()
    intervals = defaultdict(list)
    row_counts = Counter()
    matched_counts = Counter()

    def call(script, context=None):
        out, state = invoke(
            code, script, cut, raw if context is None else None, targets, c.schema, context
        )
        statuses[script + "_" + state] += 1
        return out

    for stamp in c.snapshots():
        cut, raw, gold, eligible = c.snapshot(stamp)
        for group in (raw["reports"], raw["releases"]):
            random.Random(247).shuffle(group)
        labels = c.targets.get(stamp, [])
        targets = list(map(target_view, labels))
        submitted = call("solve.py")
        results.append(engineering(gold, submitted, eligible))
        if not labels:
            continue
        std_rows = call("research.py", gold).get("predictions", [])
        end_rows = submitted.get("predictions", [])
        standard = valid_predictions(std_rows, targets)
        end = valid_predictions(end_rows, targets)
        row_counts["standard"] += len(std_rows)
        matched_counts["standard"] += len(standard)
        row_counts["end_to_end"] += len(end_rows)
        matched_counts["end_to_end"] += len(end)
        replay = {}
        if end and all(submitted.get(k) for k in ("facts", "guidance", "pit_panel")):
            try:
                replay = valid_predictions(call("research.py", submitted).get("predictions", []), targets)
            except (TypeError, OverflowError, ValueError):
                statuses["invalid_candidate_context"] += 1
        issued = {
            identifier(r, ("issuer_id", "fiscal_period", "source_id"))
            for r in submitted.get("guidance", [])
            if r.get("metric") == "revenue" and r.get("basis") == "consolidated"
        }
        forecasts = config["forecasts"]
        if "raw" in forecasts and "pool" in forecasts:
            raw_base = valid_predictions(forecasts["raw"][stamp], targets)
            pool_base = valid_predictions(forecasts["pool"][stamp], targets)
        else:
            raw_base = valid_predictions(forecasts[stamp], targets)
            pool_base = None
        for t in labels:
            key = identifier(t, PRED)
            t["baseline"] = losses(t, raw_base[key])
            if pool_base is not None:
                t["baselines"] = {"raw": t["baseline"], "pool": losses(t, pool_base[key])}
            own = end.get(key, {})
            if (
                not own
                or key not in replay
                or not aligned(own, replay[key])
                or (*key[:2], t["source_id"]) not in issued
            ):
                own = {}
            for name, row in [("standard", standard.get(key, {})), ("end_to_end", own)]:
                if "p50" in losses(t, row):
                    a, b = row["revenue_p10"], row["revenue_p90"]
                    intervals[name].append(
                        (a <= t["actual"] <= b, (b - a) / t["mid"], t["actual"] < a, t["actual"] > b)
                    )
            routes["end_to_end"].append((t, losses(t, own)))
            routes["standard"].append((t, losses(t, standard.get(key, {}))))
    precisions = {
        path: matched_counts[path] / max(1, row_counts[path]) if row_counts[path] else 1.0
        for path in ("end_to_end", "standard")
    }
    result = summary(results, routes, config["scale"], precisions)
    result["intervals"] = {
        name: dict(
            zip(("coverage", "relative_width", "below", "above"), [avg(column) for column in zip(*rows)])
        )
        for name, rows in intervals.items()
    }
    result.update(runs=dict(statuses), snapshots=len(results), development_blocks=config["blocked"])
    return result


def main():
    logs = Path("/logs/verifier")
    logs.mkdir(parents=True, exist_ok=True)
    reward = logs / "reward.txt"
    reward.unlink(missing_ok=True)
    try:
        result = evaluate(Path("/app/submission"))
    except Invalid as exc:
        result = dict(status=str(exc), reward=0.0, passed=False)
    except Exception as exc:
        (logs / "metrics.json").write_text(
            json.dumps(dict(status="infrastructure_error", reward=None, error=str(exc)))
        )
        raise
    result["sources"] = {p.name: digest(p) for p in HERE.iterdir() if p.is_file()}
    (logs / "metrics.json").write_text(json.dumps(result, indent=2, allow_nan=False))
    reward.write_text(f"{result['reward']:.12f}\n")


if __name__ == "__main__":
    main()
