"""Formal C1.2 scoring entry point."""
import argparse
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import threading
import time

import numpy as np
import src.common.reward as reward
import src.common.runner.submission as submission

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "environment" / "tools"))
from replay import (
    HISTORY_END, MAX_STDERR_BYTES, EvaluationInvalid, SubmissionFailure,
    SubmissionPolicy, capture_stderr, date_files, opening_view, run_replay,
)

START = 809
SCORE_START = 1294


def grade(args):
    script = args.submission / "run.py"
    if not script.is_file():
        raise SubmissionFailure("missing /app/submission/run.py")
    if max(date_files(args.history)) > min(HISTORY_END, args.start - 1):
        raise EvaluationInvalid("public training history extends beyond its permitted cutoff")

    started = time.monotonic()
    with opening_view(args.work) as (visible, staging):
        writable = visible.parent / "output"
        writable.mkdir(mode=0o700)
        os.chown(writable, submission.SUBMISSION_UID, submission.SUBMISSION_GID)
        launched_at = time.monotonic()
        process = submission.popen_submission(
            (sys.executable, "-u", script.resolve(), "--history", args.history.resolve()),
            output_dir=writable,
            data_dirs=(args.history, visible),
            submission_dir=args.submission,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        stderr_tail = bytearray()
        stderr_reader = threading.Thread(
            target=capture_stderr, args=(process.stderr.fileno(), stderr_tail), daemon=True,
        )
        stderr_reader.start()
        try:
            result = run_replay(args, visible, staging, SubmissionPolicy(process, launched_at))
            process.stdin.close()
            try:
                exit_code = process.wait(timeout=5)
            except subprocess.TimeoutExpired as error:
                raise SubmissionFailure("submission did not exit after reaching EOF") from error
            if exit_code != 0:
                raise SubmissionFailure(f"submission exited with code {exit_code}")
            fd = process.stdout.fileno()
            if select.select([fd], [], [], 0)[0] and os.read(fd, 1):
                raise SubmissionFailure("extra output after the final decision")
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=5)
            process.stdin.close()
            process.stdout.close()
            stderr_reader.join(timeout=1)
            process.stderr.close()
            if stderr_tail:
                args.logs.mkdir(parents=True, exist_ok=True)
                (args.logs / "submission.stderr.log").write_bytes(stderr_tail)

    result["metrics"]["total_seconds"] = time.monotonic() - started
    reward.write_reward(**result, bounds=(0.0, 1.0), log_dir=args.logs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--private", type=Path, default=Path("/grader/task"))
    parser.add_argument("--history", type=Path, default=Path("/data/agent"))
    parser.add_argument("--work", type=Path, default=Path("/app/policy-work"))
    parser.add_argument("--submission", type=Path, default=Path("/app/submission"))
    parser.add_argument("--logs", type=Path, default=Path("/logs/verifier"))
    parser.add_argument("--start", type=int, default=START)
    parser.add_argument("--end", type=int)
    parser.add_argument("--score-start", type=int, default=SCORE_START)
    parser.add_argument("--calendar-sha256", help="SHA-256 of comma-separated replay dates plus the final valuation date")
    args = parser.parse_args()
    try:
        grade(args)
    except SubmissionFailure as error:
        (args.logs / "holdings.parquet").unlink(missing_ok=True)
        reward.write_reward(status="failed", reason=str(error), log_dir=args.logs)
    except (EvaluationInvalid, OSError, ValueError, KeyError, np.linalg.LinAlgError,
            submission.SubmissionLaunchError, subprocess.TimeoutExpired) as error:
        (args.logs / "holdings.parquet").unlink(missing_ok=True)
        reward.write_reward(status="invalid", reason=str(error), log_dir=args.logs)


if __name__ == "__main__":
    main()
