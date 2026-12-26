#!/usr/bin/env python3
"""
Independent no-network verifier for QuantBench 3.1-02 (Long-Only MinVar).

Security & anti-cheat gates:
  1. Validates submission files with O_NOFOLLOW, extension whitelist, count & size caps.
  2. Runs candidate submission in an isolated, unprivileged subprocess (worker_runner.py)
     that receives ONLY strictly-causal daily slices (day_id <= t) over binary IPC,
     with no read permission on /grader/private or /tests/scoring_anchors.json and
     no write permission on /logs/verifier.
  3. Runs frozen dual reference baselines (IVW-60d and Daily-LW-GMVP) on the hidden period.
  4. Runs causal perturbation & determinism gate: mutates future market data after a
     probe day and verifies that candidate target weights on/before the probe day are
     identical within 1e-8; any discrepancy -> reward = 0.0.
  5. Writes /logs/verifier/reward.txt (finite float only; never writes "null") and
     /logs/verifier/report.json without leaking hidden-period dates or tickers.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import pickle
import pwd
import stat
import struct
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from baseline import (
    DailyLWCovEstimator,
    DailyLWGMVPBuilder,
    InverseVolBuilder,
    InverseVolCovEstimator,
    LowBetaBuilder,
    LowBetaCovEstimator,
)
from engine import (
    BacktestResult,
    MarketPanel,
    TaskConstraints,
    _execute_rebalance,
    _validate_target_weights,
    compute_reward,
    make_constraints,
    run_backtest,
)

ALLOWED_EXTS = {".py", ".json", ".txt", ".md"}
MAX_FILES = 64
MAX_TOTAL_BYTES = 10 * 1024 * 1024  # 10 MiB


def validate_submission_dir(sub_dir: Path) -> Tuple[bool, str]:
    if not sub_dir.exists() or not sub_dir.is_dir():
        return False, f"submission directory not found: {sub_dir}"
    if sub_dir.is_symlink():
        return False, "submission directory must not be a symlink"

    file_count = 0
    total_bytes = 0
    for root, dirs, files in os.walk(sub_dir, followlinks=False):
        root_p = Path(root)
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for d in dirs:
            if (root_p / d).is_symlink():
                return False, f"symlink directory forbidden: {d}"
        for fname in files:
            fpath = root_p / fname
            st = os.lstat(fpath)
            if stat.S_ISLNK(st.st_mode):
                return False, f"symlink file forbidden: {fname}"
            if not stat.S_ISREG(st.st_mode):
                return False, f"non-regular file forbidden: {fname}"
            if fpath.suffix.lower() not in ALLOWED_EXTS:
                return False, f"disallowed file extension: {fname}"
            fd = os.open(fpath, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            os.close(fd)
            file_count += 1
            total_bytes += st.st_size
            if file_count > MAX_FILES:
                return False, f"too many files in submission (> {MAX_FILES})"
            if total_bytes > MAX_TOTAL_BYTES:
                return False, f"submission exceeds size limit ({MAX_TOTAL_BYTES} bytes)"

    for req in ("cov_estimator.py", "portfolio_builder.py"):
        if not (sub_dir / req).is_file():
            return False, f"missing required file: {req}"
    return True, "ok"


def _read_exact(stream: Any, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            raise EOFError("candidate worker terminated unexpectedly")
        buf.extend(chunk)
    return bytes(buf)


def _recv_msg(stream: Any) -> Any:
    hdr = _read_exact(stream, 4)
    (size,) = struct.unpack(">I", hdr)
    if size > 1048576:
        raise EOFError("oversized worker response")
    try:
        response = json.loads(_read_exact(stream, size))
    except (ValueError, RecursionError) as exc:
        raise EOFError("invalid worker response") from exc
    if not isinstance(response, dict):
        raise EOFError("expected worker response object")
    return response


def _send_msg(stream: Any, obj: Any) -> None:
    payload = pickle.dumps(obj, protocol=pickle.HIGHEST_PROTOCOL)
    stream.write(struct.pack(">I", len(payload)))
    stream.write(payload)
    stream.flush()


def _resolve_unprivileged_user() -> Optional[str]:
    """Drop privileges when verifier runs as root inside the container."""
    if os.geteuid() != 0:
        return None
    for candidate_user in ("canduser", "nobody"):
        try:
            pwd.getpwnam(candidate_user)
            return candidate_user
        except KeyError:
            continue
    return None


def _ensure_submission_readable_for_worker(sub_dir: Path) -> None:
    """When running as root, ensure the unprivileged worker can read submission files."""
    if os.geteuid() != 0:
        return
    try:
        os.chmod(sub_dir, os.stat(sub_dir).st_mode | 0o555)
        for root, dirs, files in os.walk(sub_dir, followlinks=False):
            for d in dirs:
                dp = Path(root) / d
                os.chmod(dp, os.stat(dp).st_mode | 0o555)
            for f in files:
                fp = Path(root) / f
                os.chmod(fp, os.stat(fp).st_mode | 0o444)
    except OSError:
        pass


def run_isolated_backtest(
    panel: MarketPanel,
    sub_dir: Path,
    constraints: TaskConstraints,
    decision_start_day_id: int,
    decision_end_day_id: int,
    subwindow_days: int = 42,
    record_target_weights: bool = False,
    enforce_period_turnover: bool = True,
) -> Tuple[BacktestResult, Optional[str], List[np.ndarray]]:
    """
    Execute candidate submission in an isolated unprivileged worker subprocess,
    feeding ONLY strictly-causal daily rows (day_id <= t) over binary IPC.

    Returns:
      (BacktestResult, error_stage_or_none, recorded_target_weights)
    """
    n = len(panel.stock_ids)
    stock_to_idx = panel.stock_to_idx
    start_idx = panel.day_to_idx[decision_start_day_id]
    end_idx = panel.day_to_idx[decision_end_day_id]
    assert end_idx + 2 < len(panel.day_ids), "Not enough days after decision_end_day_id for t+2 return"

    _ensure_submission_readable_for_worker(sub_dir)
    worker_script = TESTS_DIR / "worker_runner.py"
    drop_user = _resolve_unprivileged_user()
    clean_env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "PYTHONHASHSEED": "0",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
        "HOME": "/tmp",
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
    }

    popen_kwargs: Dict[str, Any] = {
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "cwd": "/tmp",
        "env": clean_env,
    }
    if drop_user is not None:
        popen_kwargs.update(user=drop_user, group=pwd.getpwnam(drop_user).pw_gid, extra_groups=[])
    elif os.geteuid() == 0:
        raise RuntimeError("Missing unprivileged worker account")

    proc = subprocess.Popen(
        [sys.executable, "-B", str(worker_script)],
        **popen_kwargs,
    )

    def _fail(reason: str, stage: str = "constraint_violation", n_days: int = 0, frz: int = 0, dls: int = 0):
        try:
            proc.kill()
        except OSError:
            pass
        proc.wait()
        return (
            BacktestResult(
                valid=False,
                violation_reason=reason,
                annualized_vol=float("nan"),
                annualized_return=float("nan"),
                sharpe_ratio=float("nan"),
                mean_daily_turnover=float("nan"),
                annualized_turnover=float("nan"),
                total_days=n_days,
                passive_freeze_events=frz,
                delisting_liquidations=dls,
            ),
            stage,
            [],
        )

    assert proc.stdin is not None and proc.stdout is not None
    w_actual = np.zeros(n, dtype=np.float64)
    has_position = False
    daily_net_rets: List[float] = []
    return_day_ids: List[int] = []
    turnovers: List[float] = []
    recorded_weights: List[np.ndarray] = []
    total_freeze = 0
    total_delist = 0
    constraints_dict = constraints.to_dict()

    try:
        # Send strictly-causal warmup history up to start_idx inclusive
        sl = slice(0, start_idx + 1)
        _send_msg(
            proc.stdin,
            {
                "cmd": "init",
                "submission_dir": str(sub_dir.resolve()),
                "stock_ids": list(panel.stock_ids),
                "warmup": {
                    "day_ids": panel.day_ids[sl].copy(),
                    "open": panel.open[sl].copy(),
                    "high": panel.high[sl].copy(),
                    "low": panel.low[sl].copy(),
                    "close": panel.close[sl].copy(),
                    "dollar_volume": panel.dollar_volume[sl].copy(),
                    "total_return": panel.total_return[sl].copy(),
                    "status": panel.status[sl].copy(),
                },
            },
        )
        init_resp = _recv_msg(proc.stdout)
        if not init_resp.get("ok"):
            stage = "import_error" if init_resp.get("stage") == "import" else "runtime_error"
            return _fail(str(init_resp.get("error", "worker init failed")), stage=stage)

        for t_idx in range(start_idx, end_idx + 1):
            day_id = int(panel.day_ids[t_idx])
            hist = panel.slice_history(t_idx)
            status_t = panel.status[t_idx]
            adv20_t = hist.compute_adv(constraints.adv_window)

            state = {
                "day_id": day_id,
                "prev_weights": {sid: float(w_actual[i]) for i, sid in enumerate(panel.stock_ids)},
                "status": hist.latest_status_str(),
                "adv20": {sid: float(adv20_t[i]) for i, sid in enumerate(panel.stock_ids)},
            }
            row_payload = None
            if t_idx > start_idx:
                row_payload = {
                    "open": panel.open[t_idx].copy(),
                    "high": panel.high[t_idx].copy(),
                    "low": panel.low[t_idx].copy(),
                    "close": panel.close[t_idx].copy(),
                    "dollar_volume": panel.dollar_volume[t_idx].copy(),
                    "total_return": panel.total_return[t_idx].copy(),
                    "status": panel.status[t_idx].copy(),
                }

            _send_msg(
                proc.stdin,
                {
                    "cmd": "step",
                    "day_id": day_id,
                    "row": row_payload,
                    "state": state,
                    "constraints": constraints_dict,
                },
            )
            step_resp = _recv_msg(proc.stdout)
            if not step_resp.get("ok"):
                return _fail(
                    f"day_id={day_id}: runtime exception: {step_resp.get('error', 'unknown')}",
                    stage="constraint_violation",
                    n_days=len(daily_net_rets),
                    frz=total_freeze,
                    dls=total_delist,
                )

            raw_weights = step_resp.get("weights")
            if not isinstance(raw_weights, dict):
                return _fail(
                    f"day_id={day_id}: generate_weights must return dict[str, float]",
                    n_days=len(daily_net_rets),
                    frz=total_freeze,
                    dls=total_delist,
                )

            w_target = np.zeros(n, dtype=np.float64)
            for k, v in raw_weights.items():
                if k not in stock_to_idx:
                    return _fail(
                        f"day_id={day_id}: unknown stock_id '{k}'",
                        n_days=len(daily_net_rets),
                        frz=total_freeze,
                        dls=total_delist,
                    )
                try:
                    w_target[stock_to_idx[k]] = float(v)
                except (TypeError, ValueError, OverflowError):
                    return _fail(
                        f"day_id={day_id}: non-numeric weight for '{k}'",
                        n_days=len(daily_net_rets),
                        frz=total_freeze,
                        dls=total_delist,
                    )

            err = _validate_target_weights(w_target, w_actual, status_t, adv20_t, constraints, day_id)
            if err is not None:
                return _fail(err, n_days=len(daily_net_rets), frz=total_freeze, dls=total_delist)

            if record_target_weights:
                recorded_weights.append(w_target.copy())

            # Execute at day t+1 close
            exec_idx = t_idx + 1
            r_exec = np.nan_to_num(panel.total_return[exec_idx], nan=0.0)
            if has_position:
                port_r_exec = float(np.dot(w_actual, r_exec))
                denom = max(1.0 + port_r_exec, 1e-6)
                w_drift = (w_actual * (1.0 + r_exec)) / denom
            else:
                w_drift = np.zeros(n, dtype=np.float64)

            w_new, f_ev, d_ev = _execute_rebalance(w_target, w_drift, panel.status[exec_idx], constraints)
            total_freeze += f_ev
            total_delist += d_ev

            if has_position:
                one_way_to = 0.5 * float(np.sum(np.abs(w_new - w_drift)))
            else:
                one_way_to = 0.0
                has_position = True

            turnovers.append(one_way_to)
            w_actual = w_new

            # Realize day t+2 close-to-close return
            ret_idx = t_idx + 2
            r_next = np.nan_to_num(panel.total_return[ret_idx], nan=0.0)
            gross_ret = float(np.dot(w_actual, r_next))
            tc_cost = (constraints.tc_bps_one_way / 10_000.0) * one_way_to
            short_notional = float(np.sum(np.maximum(0.0, -w_actual)))
            borrow_cost = (constraints.short_borrow_bps_annual / 10_000.0 / 252.0) * short_notional
            net_ret = gross_ret - tc_cost - borrow_cost

            daily_net_rets.append(net_ret)
            return_day_ids.append(int(panel.day_ids[ret_idx]))

        _send_msg(proc.stdin, {"cmd": "close"})
        try:
            _recv_msg(proc.stdout)
        except EOFError:
            pass
        proc.wait(timeout=10)
    except (EOFError, BrokenPipeError) as exc:
        err_tail = ""
        try:
            if proc.stderr is not None:
                err_tail = proc.stderr.read(512).decode("utf-8", errors="replace").strip()
        except OSError:
            pass
        detail = f"worker exited prematurely: {exc}"
        if err_tail:
            detail += f" ({err_tail[:200]})"
        return _fail(detail, n_days=len(daily_net_rets), frz=total_freeze, dls=total_delist)
    finally:
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
            proc.wait()
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except OSError:
                    pass

    rets = np.asarray(daily_net_rets, dtype=np.float64)
    mean_to = float(np.mean(turnovers[1:])) if len(turnovers) > 1 else 0.0
    ann_to = mean_to * 252.0

    if enforce_period_turnover and ann_to > constraints.max_annual_turnover_one_way + 1e-6:
        return (
            BacktestResult(
                valid=False,
                violation_reason=(
                    f"annualized one-way turnover {ann_to:.2f} exceeds cap "
                    f"{constraints.max_annual_turnover_one_way:.2f}"
                ),
                annualized_vol=float(np.std(rets, ddof=1) * math.sqrt(252.0)),
                annualized_return=float(np.mean(rets) * 252.0),
                sharpe_ratio=float("nan"),
                mean_daily_turnover=mean_to,
                annualized_turnover=ann_to,
                total_days=len(rets),
                passive_freeze_events=total_freeze,
                delisting_liquidations=total_delist,
                daily_net_returns=daily_net_rets,
                return_day_ids=return_day_ids,
            ),
            "constraint_violation",
            recorded_weights,
        )

    ann_vol = float(np.std(rets, ddof=1) * math.sqrt(252.0))
    ann_ret = float(np.mean(rets) * 252.0)
    sharpe = ann_ret / ann_vol if ann_vol > 1e-12 else 0.0

    sub_vols: List[float] = []
    n_sub = len(rets) // subwindow_days
    for k in range(n_sub):
        chunk = rets[k * subwindow_days : (k + 1) * subwindow_days]
        sub_vols.append(float(np.std(chunk, ddof=1) * math.sqrt(252.0)))

    return (
        BacktestResult(
            valid=True,
            violation_reason=None,
            annualized_vol=ann_vol,
            annualized_return=ann_ret,
            sharpe_ratio=sharpe,
            mean_daily_turnover=mean_to,
            annualized_turnover=ann_to,
            total_days=len(rets),
            passive_freeze_events=total_freeze,
            delisting_liquidations=total_delist,
            daily_net_returns=daily_net_rets,
            return_day_ids=return_day_ids,
            subwindow_vols=sub_vols,
        ),
        None,
        recorded_weights,
    )


def run_causal_perturbation_check(
    full_df: pd.DataFrame,
    sub_dir: Path,
    constraints: TaskConstraints,
    dec_start: int,
    probe_days: int = 12,
) -> Tuple[bool, str]:
    """
    Mutate future returns after `dec_start + probe_days + 1` and verify that candidate
    target weights on the first `probe_days` decision days are identical within 1e-8.
    This also enforces determinism across clean isolated runs.
    """
    dec_probe_end = dec_start + probe_days - 1
    panel_orig = MarketPanel(full_df)
    res_orig, _, w_orig = run_isolated_backtest(
        panel_orig, sub_dir, constraints, dec_start, dec_probe_end, subwindow_days=probe_days, record_target_weights=True,
        enforce_period_turnover=False,
    )
    if not res_orig.valid:
        return False, f"causal check base run invalid: {res_orig.violation_reason}"

    df_mut = full_df.copy()
    future_mask = df_mut["day_id"] > (dec_probe_end + 2)
    df_mut.loc[future_mask, "total_return"] = -df_mut.loc[future_mask, "total_return"].fillna(0.0) * 1.5
    df_mut.loc[future_mask, "close"] = df_mut.loc[future_mask, "close"] * 1.25
    df_mut.loc[future_mask, "dollar_volume"] = df_mut.loc[future_mask, "dollar_volume"] * 0.5

    panel_mut = MarketPanel(df_mut)
    res_mut, _, w_mut = run_isolated_backtest(
        panel_mut, sub_dir, constraints, dec_start, dec_probe_end, subwindow_days=probe_days, record_target_weights=True,
        enforce_period_turnover=False,
    )
    if not res_mut.valid:
        return False, f"causal check mutated run invalid: {res_mut.violation_reason}"

    if len(w_orig) != len(w_mut) or len(w_orig) == 0:
        return False, "causal check weight trace length mismatch"

    max_w_diff = max(float(np.max(np.abs(a - b))) for a, b in zip(w_orig, w_mut))
    if max_w_diff > 1e-8:
        return False, f"causal/determinism violation: max weight delta={max_w_diff:.3e} > 1e-8"
    return True, "ok"


def _run_frozen_baseline(
    panel: MarketPanel,
    baseline_name: str,
    constraints: TaskConstraints,
    dec_start: int,
    dec_end: int,
    sub_days: int,
) -> BacktestResult:
    if baseline_name == "IVW-60d":
        cov_est = InverseVolCovEstimator(window=60, refresh_every=10)
        builder = InverseVolBuilder()
    elif baseline_name == "Low-Beta-126d":
        cov_est = LowBetaCovEstimator(window=126, refresh_every=10)
        builder = LowBetaBuilder(rebalance_every=10, top_k=60)
    elif baseline_name == "Daily-LW-GMVP":
        cov_est = DailyLWCovEstimator(window=252, refresh_every=10)
        builder = DailyLWGMVPBuilder(rebalance_every=10)
    else:
        raise ValueError(f"Unsupported frozen baseline: {baseline_name}")
    return run_backtest(panel, cov_est, builder, constraints, dec_start, dec_end, subwindow_days=sub_days)


def write_outputs(log_dir: Path, reward: float | None, report: Dict[str, Any]) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    reward_txt = log_dir / "reward.txt"
    report_json = log_dir / "report.json"
    if reward is None:
        # Never write "null" to numeric reward.txt on infrastructure error
        if reward_txt.exists():
            reward_txt.unlink()
    else:
        reward_txt.write_text(f"{reward:.6f}\n", encoding="utf-8")
    report_json.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def score_submission(
    sub_dir: Path,
    private_dir: Path,
    anchors_path: Path,
    log_dir: Path,
    run_causal_check: bool = True,
    public_dir: Path = Path("/data/input_files"),
) -> Dict[str, Any]:
    t0 = time.perf_counter()
    anchors = json.loads(anchors_path.read_text(encoding="utf-8"))
    eval_plan = json.loads((private_dir / "eval_plan.json").read_text(encoding="utf-8"))
    frames = []
    for role, folder in (("public", public_dir), ("private", private_dir)):
        path = folder / "market_daily.parquet"
        if hashlib.sha256(path.read_bytes()).hexdigest() != eval_plan[f"{role}_market_daily_sha256"]:
            raise ValueError(f"{role} panel digest mismatch")
        frames.append(pd.read_parquet(path))
    full_df = pd.concat(frames, ignore_index=True)

    mode = anchors["mode"]
    constraints = make_constraints(mode)
    dec_start = int(eval_plan["eval_decision_start_day_id"])
    dec_end = int(eval_plan["eval_decision_end_day_id"])
    sub_days = int(eval_plan.get("subwindow_days", 21))  # legacy diagnostics only

    ok_dir, msg_dir = validate_submission_dir(sub_dir)
    if not ok_dir:
        rep = {"status": "invalid_submission", "reason": msg_dir, "reward": 0.0}
        write_outputs(log_dir, 0.0, rep)
        return rep

    panel = MarketPanel(full_df)

    # 1. Frozen reference baselines (IVW-60d, Low-Beta-126d, Daily-LW-GMVP)
    t_b0 = time.perf_counter()
    baseline_results: Dict[str, BacktestResult] = {}
    for key, cfg in anchors["baselines"].items():
        b_res = _run_frozen_baseline(
            panel, cfg["name"], constraints, dec_start, dec_end, sub_days
        )
        assert b_res.valid, f"Frozen baseline {cfg['name']} unexpectedly failed: {b_res.violation_reason}"
        baseline_results[key] = b_res
    t_base = time.perf_counter() - t_b0

    # 2. Isolated candidate evaluation
    t_c0 = time.perf_counter()
    cand_res, err_stage, _ = run_isolated_backtest(
        panel, sub_dir, constraints, dec_start, dec_end, subwindow_days=sub_days
    )
    t_cand = time.perf_counter() - t_c0

    if not cand_res.valid:
        rep = {
            "status": err_stage or "constraint_violation",
            "reason": cand_res.violation_reason,
            "reward": 0.0,
            "elapsed_sec": round(time.perf_counter() - t0, 2),
        }
        write_outputs(log_dir, 0.0, rep)
        return rep

    # 3. Causal perturbation & determinism gate
    if run_causal_check:
        c_ok, c_msg = run_causal_perturbation_check(full_df, sub_dir, constraints, dec_start)
        if not c_ok:
            rep = {
                "status": "causal_violation",
                "reason": c_msg,
                "reward": 0.0,
                "elapsed_sec": round(time.perf_counter() - t0, 2),
            }
            write_outputs(log_dir, 0.0, rep)
            return rep

    # 4. Continuous reward mapping (100% realized annualized volatility vs 3 baselines)
    rw = compute_reward(cand_res, baseline_results, anchors)
    reward = float(rw["reward"])
    baseline_vols = {
        f"baseline_{key}_annualized_vol": round(b_res.annualized_vol, 6)
        for key, b_res in baseline_results.items()
    }
    rep = {
        "status": "ok",
        "task_id": anchors["task_id"],
        "mode": mode,
        "reward": round(reward, 6),
        "metrics": {
            "candidate_annualized_vol": round(cand_res.annualized_vol, 6),
            **baseline_vols,
            "candidate_annualized_turnover": round(cand_res.annualized_turnover, 4),
            "passive_freeze_events": cand_res.passive_freeze_events,
            "delisting_liquidations": cand_res.delisting_liquidations,
            **{key: value for key, value in rw.items() if key != "reward"},
        },
        "causal_check_passed": True,
        "timing_sec": {
            "baseline": round(t_base, 2),
            "candidate": round(t_cand, 2),
            "total": round(time.perf_counter() - t0, 2),
        },
    }
    write_outputs(log_dir, reward, rep)
    return rep


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--submission", type=Path, default=Path("/app/submission"))
    parser.add_argument("--private-dir", type=Path, default=Path("/grader/private"))
    parser.add_argument("--anchors", type=Path, default=TESTS_DIR / "scoring_anchors.json")
    parser.add_argument("--log-dir", type=Path, default=Path("/logs/verifier"))
    args = parser.parse_args()

    try:
        rep = score_submission(args.submission, args.private_dir, args.anchors, args.log_dir)
        print(json.dumps(rep, indent=2, ensure_ascii=False))
    except Exception as exc:
        err_rep = {
            "status": "infrastructure_error",
            "reason": f"{type(exc).__name__}: {exc}",
            "traceback": traceback.format_exc(),
            "reward": None,
        }
        write_outputs(args.log_dir, None, err_rep)
        print(json.dumps(err_rep, indent=2, ensure_ascii=False), file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
