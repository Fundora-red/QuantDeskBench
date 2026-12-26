"""Walk-forward replay on public data only, using the formal numerical core."""
import argparse
import csv
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import time

from portfolio import EvaluationInvalid, SubmissionFailure
from public_run import arguments, public_history, staged_history, submission_hash, subprocess_policy
from replay import HISTORY_END, date_files, opening_view, run_replay
from scoring import VERSION, summarize
from period_metrics import summarize_periods


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    arguments(parser)
    parser.add_argument("--market", type=Path)
    parser.add_argument("--split", choices=["walk_forward", "continuous", "custom"], default="walk_forward")
    parser.add_argument("--start", type=int)
    parser.add_argument("--end", type=int)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True)
    started = time.monotonic()
    result = {"status": "invalid", "score": None, "components": {}, "fold_metrics": [],
              "metrics": {}, "versions": {"rules": VERSION}}
    active_fold = None
    stage = "setup"
    try:
        history = public_history(args.history)
        if args.market is None:
            args.market = args.history.parent / "dev-market"
            if not args.market.exists():
                args.market = Path("/data/dev-market")
        market = date_files(args.market)
        if max(history) > HISTORY_END or max(market) > HISTORY_END:
            raise EvaluationInvalid(f"development inputs must end by session {HISTORY_END}")
        dates = [day for day in history if day in market and day < max(market)]
        ranges = [(325, 566), (567, 808)]
        if args.split == "continuous":
            ranges = [(325, HISTORY_END)]
        if args.split == "custom":
            if args.start is None or args.end is None or not args.start <= args.end <= HISTORY_END:
                raise ValueError("custom replay requires ordered public --start and --end dates")
            ranges = [(args.start, args.end)]
        elif args.start is not None or args.end is not None:
            raise ValueError("--start and --end require --split custom")

        config = {"split": args.split, "ranges": ranges, "submission_sha256": submission_hash(args.submission)}
        (args.out / "config.json").write_text(json.dumps(config, indent=2) + "\n")
        daily = []
        for i, (lower, upper) in enumerate(ranges, 1):
            active_fold = i
            stage = "fold_setup"
            fold = [date for date in dates if lower <= date <= upper]
            if len(fold) < 2:
                raise EvaluationInvalid(f"fold {i} has fewer than two settled decision days")
            folder = args.out / f"fold_{i}"
            folder.mkdir()
            fold_started = time.monotonic()
            with tempfile.TemporaryDirectory(prefix="c1-dev-") as work:
                base = Path(work)
                private = base / "input"
                private.mkdir()
                (private / "hidden").symlink_to(next(iter(history.values())).resolve().parent)
                (private / "market").symlink_to(args.market.resolve())
                train = staged_history(history, fold[0], base / "history")
                temp = base / "scratch"
                temp.mkdir()
                settings = SimpleNamespace(private=private, logs=folder, start=fold[0], end=fold[-1],
                                           score_start=fold[0])
                stage = "replay"
                with opening_view(base) as (visible, staging):
                    with subprocess_policy(args.submission, train, temp, folder / "stderr.log") as policy:
                        report = run_replay(settings, visible, staging, policy)
            rows = report["metrics"].pop("daily")
            with (folder / "daily.csv").open("w", newline="") as csv_file:
                writer = csv.DictWriter(csv_file, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
            report["metrics"]["elapsed_seconds"] = time.monotonic() - fold_started
            result["fold_metrics"].append(report)
            daily.extend(rows)
        result.update(summarize(daily), status="ok")
        if args.split == "continuous":
            result["period_metrics"] = summarize_periods(daily)
            result["validation_mode"] = "continuous_state_and_holdings"
        scopes = sorted({day["execution_scope"] for day in daily})
        result["metrics"]["execution_scope"] = scopes[0] if len(scopes) == 1 else "mixed_execution_inputs"
        result["metrics"]["execution_scopes"] = scopes
    except SubmissionFailure as error:
        result.update(status="failed", score=0.0, stage=stage, fold=active_fold, error=str(error))
    except (EvaluationInvalid, OSError, ValueError, KeyError) as error:
        result.update(stage=stage, fold=active_fold, error=str(error))
    result["metrics"]["elapsed_seconds"] = time.monotonic() - started
    (args.out / "metrics.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    print(json.dumps({key: result[key] for key in ("status", "score")}))
    return int(result["status"] != "ok")


if __name__ == "__main__":
    raise SystemExit(main())
