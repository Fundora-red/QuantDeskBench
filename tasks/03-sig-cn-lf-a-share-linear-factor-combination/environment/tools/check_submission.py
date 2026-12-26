"""Check a public submission's actual line protocol and selected panel schemas."""

import argparse
import json
from pathlib import Path
import shutil
import tempfile
import time

import numpy as np
import pyarrow.parquet as pq

from portfolio import PUBLIC_COLUMNS, SubmissionFailure
from public_run import arguments, check_directive, public_history, staged_history, subprocess_policy
from replay import HISTORY_END


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    arguments(parser)
    parser.add_argument("--days", type=int, default=3)
    args = parser.parse_args()
    start = time.monotonic()
    result = {"status": "ok", "stage": "schema", "date": None, "error": None, "panels": []}
    try:
        history = public_history(args.history)
        if max(history) > HISTORY_END:
            raise ValueError(f"protocol check only accepts public datasets through session {HISTORY_END}")
        if not 2 <= args.days < len(history):
            raise ValueError("select at least two decision days and leave a training prefix")
        dates = list(history)[-args.days:]
        with tempfile.TemporaryDirectory(prefix="c1-protocol-") as work:
            root = Path(work)
            train = staged_history(history, dates[0], root / "history")
            visible = root / "visible"
            visible.mkdir()
            temp = root / "tmp"
            temp.mkdir()
            diagnostic = root / "stderr.log"
            with subprocess_policy(args.submission, train, temp, diagnostic) as policy:
                for date in dates:
                    result.update(stage="schema", date=date)
                    path = visible / history[date].name
                    shutil.copyfile(history[date], path)
                    path.chmod(0o444)
                    table = pq.read_table(path)
                    if set(table.column_names) != PUBLIC_COLUMNS:
                        raise ValueError(f"unexpected columns in {path.name}")
                    missing, constant = {}, []
                    for name in sorted(PUBLIC_COLUMNS - {"date", "instrument"}):
                        col = table[name].to_numpy()
                        finite = np.isfinite(col)
                        if not finite.all():
                            missing[name] = int((~finite).sum())
                        if not finite.any() or np.ptp(col[finite]) == 0:
                            constant.append(name)
                    result["panels"].append({
                        "date": date, "rows": len(table), "missing": missing, "constant": constant,
                    })
                    result["stage"] = "response"
                    check_directive(path, policy)
                result["stage"] = "eof"
            result["stage"] = "protocol_checked"
            if diagnostic.is_file():
                result["stderr_tail"] = diagnostic.read_text(errors="replace")
        result["filesystem_check"] = "protocol fixture only; verifier enforces read-only submission/history"
    except (SubmissionFailure, OSError, ValueError, RuntimeError) as error:
        result.update(status="failed", error=str(error))
    result["elapsed_seconds"] = time.monotonic() - start
    print(json.dumps(result, ensure_ascii=False))
    return int(result["status"] != "ok")


if __name__ == "__main__":
    raise SystemExit(main())
