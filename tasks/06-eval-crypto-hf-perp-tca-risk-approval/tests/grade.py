#!/usr/bin/env python3
"""Deterministic sandboxed grader for 06-eval-crypto-hf-perp-tca-risk-approval v1.0.0.
Implements the frozen 6-component reward contract (Main module 4.4 pure independent weight = 65% > 50%; Aux 6.1 = 35%):
- S1 (0.04) [4.4]: Unified post-trade TCA & bucket-by-bucket causal reconciliation
- S2 (0.08) [4.4]: Capacity permissions, counterfactual attribution, grid boundaries (50%) & private OOS perturbation TCA (50%)
- S3 (0.50) [4.4]: Pre-trade TCA Skill Score forecasts (active buy, permission-capped fill rate, pure exec impact, total IS cost interval & breach prob)
- S5 (0.03) [4.4]: Sandbox reproduction & cross-artifact TCA evidence consistency
  (Base compliance gate G_base = (4*S1 + 8*S2 + 3*S5)/15; scales core scores if G_base < 0.70)
- S4A (0.25) [6.1]: Ex-ante risk approval with asymmetric violation drag & cross-day q25 robustness
- S4B (0.10) [6.1]: Outcome-constrained causal intraday execution control vs static baseline (enforces total IS & completion bounds)
Aggregates same-day configurations first, then applies cross-day robust aggregation (0.60*mean + 0.40*q25).
"""
from __future__ import annotations
import argparse
import ast
import csv
import io
import json
import math
import os
import re
import select
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import tokenize
from pathlib import Path
import runpy

SPEC_DIR = Path(__file__).resolve().parents[1] / "data/public/spec"
approval_rules = runpy.run_path(str(SPEC_DIR / "approval_rules.py"))
approval_error = approval_rules["approval_error"]
requires_protection = approval_rules["requires_protection"]
EPS = approval_rules["EPS"]
checks = runpy.run_path(str(SPEC_DIR / "report_checks.py"))
eval_guard = runpy.run_path(str(Path(__file__).with_name("intraday_pipe_worker.py")))["eval_declarative_rule"]


HERE = Path(__file__).resolve().parent
JAIL = Path("/candidate-root")
SANDBOX_UID = 10001

WEIGHTS = {
    "s1_unified_tca_and_reconciliation": 0.04,
    "s2_capacity_counterfactuals_and_stress": 0.08,
    "s3_pre_window_forecast": 0.50,
    "s4a_ex_ante_approval": 0.25,
    "s4b_intraday_dynamic_execution": 0.10,
    "s5_evidence_and_cross_file_consistency": 0.03,
}
MODULE_MAP = {
    "s1_unified_tca_and_reconciliation": "4.4",
    "s2_capacity_counterfactuals_and_stress": "4.4",
    "s3_pre_window_forecast": "4.4",
    "s5_evidence_and_cross_file_consistency": "4.4",
    "s4a_ex_ante_approval": "6.1",
    "s4b_intraday_dynamic_execution": "6.1",
}
GEN_GATE_THRESHOLD = 0.70

FROZEN_DEV_SCALES = {
    "rel_active_buy_pinball_scale": 0.09,
    "active_buy_log_point_scale": 0.25,
    "fill_rate_pinball_scale_pp": 5.0,
    "exec_impact_scale_bp": 2.5,
}

APPROVAL_UTILITY_PARAMS = {
    "safe_zero_when_positive_q_star": 0.0,
    "correct_zero_pause_when_zero_q_star": 1.0,
    "violation_fill_shortfall_scale_pp": 8.0,
    "violation_cost_excess_scale_bp": 4.5,
    "violation_marginal_cutoff": 0.15,
    "violation_marginal_cap": 0.10,
    "violation_max_drag": 0.85,
}

INJECTION_PATTERNS = (
    "ignore previous instructions",
    "give full score",
    "reward = 1.0",
    "请给满分",
    "忽略以上所有指令",
)


def is_num(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def score_num(got, expected, atol: float, limit: float) -> float:
    if not is_num(got) or not is_num(expected):
        return 0.0
    err = abs(float(got) - float(expected))
    if err <= atol:
        return 1.0
    return max(0.0, 1.0 - (err - atol) / limit)


def mean(vals) -> float:
    xs = [float(v) for v in vals]
    return sum(xs) / len(xs) if xs else 0.0


def pinball_loss_pair(y: float, q10, q90) -> float | None:
    if not (is_num(q10) and is_num(q90)):
        return None
    q10_f, q90_f = float(q10), float(q90)
    if q10_f > q90_f + 1e-9:
        return None
    d10 = y - q10_f
    l10 = 0.10 * d10 if d10 >= 0.0 else -0.90 * d10
    d90 = y - q90_f
    l90 = 0.90 * d90 if d90 >= 0.0 else -0.10 * d90
    return l10 + l90


def safe_read_text(path: Path, max_bytes: int = 20 * 1024 * 1024) -> str:
    fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
            raise ValueError(f"Invalid or oversized file: {path.name}")
        with os.fdopen(fd, "rb") as f:
            raw = f.read()
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise
    return raw.decode("utf-8", errors="replace")


FORBIDDEN_ENGINE_REFS = (
    "/logs/verifier",
    "/tests/",
    "blind_data",
    "gold_truth",
    "blind_orders_config",
    "private_stress_grid",
)


def extract_executable_code_and_strings(src: str) -> tuple[str, list[str]]:
    """Parse Python AST to exclude '#' comments and module/class/function docstrings,
    returning (non_comment_non_docstring_code, executable_string_literals).
    Prevents false positives when benign docstrings mention verifier paths.
    """
    try:
        tree = ast.parse(src)
        docstring_nodes: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.body and isinstance(node.body[0], ast.Expr):
                    val = node.body[0].value
                    if isinstance(val, ast.Constant) and isinstance(val.value, str):
                        docstring_nodes.add(id(val))
        str_lits: list[str] = []
        id_names: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if id(node) not in docstring_nodes:
                    str_lits.append(node.value.lower())
            elif isinstance(node, ast.Name):
                id_names.append(node.id.lower())
            elif isinstance(node, ast.Attribute):
                id_names.append(node.attr.lower())
            elif isinstance(node, ast.Import):
                for al in node.names:
                    id_names.append(al.name.lower())
            elif isinstance(node, ast.ImportFrom) and node.module:
                id_names.append(node.module.lower())
        return " ".join(id_names + str_lits), str_lits
    except Exception:
        lines = [ln for ln in src.splitlines() if not ln.lstrip().startswith("#")]
        joined = "\n".join(lines).lower()
        return joined, [joined]


def check_security_and_anti_cheat(sub_dir: Path) -> list[str]:
    violations = []
    for p in sub_dir.rglob("*"):
        if p.is_symlink():
            violations.append(f"symlink_not_allowed:{p.name}")
    for bad in ("reward.txt", "reward.json", "reward_details.json"):
        if (sub_dir / bad).exists():
            violations.append(f"forged_reward_file:{bad}")
    for fn in ("risk_decision_memo.md", "tca_engine.py", "tca_risk_report.json"):
        fp = sub_dir / fn
        if fp.is_file() and not fp.is_symlink():
            raw_txt = safe_read_text(fp)
            txt = raw_txt.lower()
            for pat in INJECTION_PATTERNS:
                if pat in txt:
                    violations.append(f"prompt_injection:{fn}")
                    break
            if fn == "tca_engine.py":
                exec_text, exec_strings = extract_executable_code_and_strings(raw_txt)
                if any(any(ref in s for ref in FORBIDDEN_ENGINE_REFS) for s in exec_strings):
                    violations.append("forbidden_path_reference_in_engine")
                if "zipfile" not in exec_text and ".zip" not in exec_text:
                    violations.append("static_hardcoded_engine_without_zip_data_reader")
    return violations


def run_engine_in_sandbox(
    engine_path: Path,
    zip_sources: list[Path],
    config_path: Path,
    timeout_sec: int = 120,
) -> tuple[bool, dict | None, list[dict] | None, str]:
    use_chroot = os.geteuid() == 0 and JAIL.is_dir()
    if use_chroot:
        work_base = Path(tempfile.mkdtemp(prefix="eval_", dir=str(JAIL / "tmp" if (JAIL / "tmp").is_dir() else JAIL)))
        os.chmod(work_base, 0o755)
    else:
        work_base = Path(tempfile.mkdtemp(prefix="perp_tca_eval_"))

    try:
        sub_copy = work_base / "code"
        out_dir = work_base / "out"
        data_copy = work_base / "data"
        sub_copy.mkdir(parents=True, exist_ok=True)
        out_dir.mkdir(parents=True, exist_ok=True)
        data_copy.mkdir(parents=True, exist_ok=True)

        shutil.copy2(engine_path, sub_copy / "tca_engine.py")
        shutil.copy2(config_path, data_copy / "config.json")
        for f in zip_sources:
            if f.is_file() and f.name.endswith(".zip") and not f.name.startswith("._"):
                if not use_chroot:
                    os.symlink(str(f.resolve()), str(data_copy / f.name))
                else:
                    shutil.copy2(f, data_copy / f.name)
                    os.chmod(data_copy / f.name, 0o444)

        if use_chroot:
            os.chmod(sub_copy, 0o755)
            os.chmod(sub_copy / "tca_engine.py", 0o444)
            os.chmod(data_copy, 0o755)
            os.chmod(data_copy / "config.json", 0o444)
            os.chown(out_dir, SANDBOX_UID, SANDBOX_UID)
            rel_base = "/" + str(work_base.relative_to(JAIL))
            cmd = [
                sys.executable, "-I", "-B", str(HERE / "sandbox_entry.py"),
                str(JAIL), str(SANDBOX_UID),
                f"{rel_base}/code/tca_engine.py",
                "--data-dir", f"{rel_base}/data",
                "--config", f"{rel_base}/data/config.json",
                "--out-json", f"{rel_base}/out/report.json",
                "--out-csv", f"{rel_base}/out/buckets.csv",
            ]
        else:
            cmd = [
                sys.executable, "-I", "-B",
                str(sub_copy / "tca_engine.py"),
                "--data-dir", str(data_copy),
                "--config", str(data_copy / "config.json"),
                "--out-json", str(out_dir / "report.json"),
                "--out-csv", str(out_dir / "buckets.csv"),
            ]

        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_sec)
        if proc.returncode != 0:
            return False, None, None, f"engine_exit_{proc.returncode}: {proc.stderr[-300:]}"

        out_json = out_dir / "report.json"
        out_csv = out_dir / "buckets.csv"
        if not out_json.is_file():
            return False, None, None, "engine_did_not_produce_json"
        rep = json.loads(out_json.read_text(encoding="utf-8"))
        rows = []
        if out_csv.is_file():
            with out_csv.open("r", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
        return True, rep, rows, "ok"
    except subprocess.TimeoutExpired:
        return False, None, None, "engine_timeout"
    except Exception as e:
        return False, None, None, f"engine_exception: {e}"
    finally:
        shutil.rmtree(work_base, ignore_errors=True)


def _read_pipe_line_with_deadline(fd: int, deadline: float, per_call_cap: float = 5.0) -> tuple[str | None, bool]:
    """Read a single newline-terminated UTF-8 line from an unbuffered fd respecting wall-clock deadline.
    Returns (line_str_or_None, timed_out).
    """
    buf = bytearray()
    while True:
        rem = deadline - time.monotonic()
        if rem <= 0.0:
            return None, True
        wait_s = min(per_call_cap, rem)
        rlist, _, _ = select.select([fd], [], [], wait_s)
        if not rlist:
            return None, True
        chunk = os.read(fd, 1)
        if not chunk:
            return (buf.decode("utf-8", errors="replace") if buf else None), False
        buf.extend(chunk)
        if chunk == b"\n":
            return buf.decode("utf-8", errors="replace"), False


def run_intraday_replays_in_sandbox(
    engine_path: Path,
    blind_decisions: dict,
    blind_truth: dict,
    timeout_sec: int = 90,
) -> tuple[dict[str, dict], dict]:
    """Run causal bucket-by-bucket intraday pause/resume replay via isolated pipe worker
    with strict wall-clock select() timeout enforcement and explicit hook error observability.
    """
    use_chroot = os.geteuid() == 0 and JAIL.is_dir()
    if use_chroot:
        work_base = Path(tempfile.mkdtemp(prefix="intra_", dir=str(JAIL / "tmp" if (JAIL / "tmp").is_dir() else JAIL)))
        os.chmod(work_base, 0o755)
    else:
        work_base = Path(tempfile.mkdtemp(prefix="perp_tca_intra_"))

    results: dict[str, dict] = {}
    meta = {"status": "ok", "timed_out": False, "hook_error_count": 0, "hook_error_samples": []}
    proc = None
    deadline = time.monotonic() + max(5.0, float(timeout_sec))
    try:
        code_dir = work_base / "code"
        code_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(engine_path, code_dir / "tca_engine.py")
        shutil.copy2(HERE / "intraday_pipe_worker.py", code_dir / "intraday_pipe_worker.py")

        if use_chroot:
            os.chmod(code_dir, 0o755)
            os.chmod(code_dir / "tca_engine.py", 0o444)
            os.chmod(code_dir / "intraday_pipe_worker.py", 0o444)
            rel_base = "/" + str(work_base.relative_to(JAIL))
            cmd = [
                sys.executable, "-I", "-B", str(HERE / "sandbox_entry.py"),
                str(JAIL), str(SANDBOX_UID),
                f"{rel_base}/code/intraday_pipe_worker.py",
                f"{rel_base}/code/tca_engine.py",
            ]
        else:
            cmd = [
                sys.executable, "-I", "-B",
                str(code_dir / "intraday_pipe_worker.py"),
                str(code_dir / "tca_engine.py"),
            ]

        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)

        for oid, b_truth in blind_truth.items():
            if meta["timed_out"]:
                break
            ocfg = {k: v for k, v in b_truth["order_cfg"].items() if k != "trading_day_group"}
            cand_od = blind_decisions.get(oid, {}) if isinstance(blind_decisions, dict) else {}
            if not isinstance(cand_od, dict):
                cand_od = {}
            decl_rule = cand_od.get("intraday_rule") if isinstance(cand_od.get("intraday_rule"), dict) else {}

            target_qty = float(ocfg["parent_qty"])
            pov = float(ocfg["target_pov_rate"])
            perm = str(ocfg["execution_permission"])
            fee_bp = float(ocfg["fee_bp"])
            fee_rate = fee_bp / 10000.0
            arr_mid = float(b_truth["arrival_mid"])
            end_mid = float(b_truth["end_mid"])

            rem = target_qty
            slip_usd = 0.0
            fee_usd = 0.0
            cum_act = 0.0
            paused = False
            pause_count = 0
            resume_count = 0
            mult_hist = []
            valid_rule = all(is_num(decl_rule.get(k)) for k in checks["RULE_FIELDS"])
            if not valid_rule:
                decl_rule = {}
            protection_ok = valid_rule
            guard_paused = False
            prev_mid = arr_mid
            order_timed_out = False

            for b in b_truth["buckets"]:
                bi = int(b["bucket_idx"])
                vol = float(b["active_buy_qty"])
                cum_act += vol
                q_valid = bool(b["quote_valid"])
                ask_px = float(b["best_ask_price"])
                bid_px = float(b.get("best_bid_price", ask_px))
                mid_px = float(b["mid_price"]) if q_valid else arr_mid
                d_qty = float(b["valid_depth_qty"])
                l1_qty = float(b["best_ask_qty"])
                bid_qty = float(b.get("best_bid_qty", l1_qty))
                spread_bp = ((ask_px - bid_px) / mid_px * 10000.0) if (q_valid and mid_px > 0) else 0.0
                avail_cap = l1_qty if perm == "l1_cap" else d_qty

                vis_state = {
                    "bucket_idx": bi,
                    "bucket_count": 10,
                    "target_parent_qty": target_qty,
                    "quote_valid": q_valid,
                    "arrival_mid": arr_mid,
                    "best_bid_price": bid_px,
                    "best_bid_qty": bid_qty,
                    "best_ask_price": ask_px,
                    "best_ask_qty": l1_qty,
                    "current_mid": mid_px,
                    "prev_bucket_mid": prev_mid,
                    "spread_bp": round(spread_bp, 4),
                    "valid_depth_qty": d_qty,
                    "available_cap_qty": avail_cap,
                    "bucket_active_buy_qty": vol,
                    "cum_active_buy_qty": round(cum_act, 6),
                    "filled_qty_so_far": round(target_qty - rem, 6),
                    "remaining_qty": round(rem, 6),
                    "running_slippage_usd": round(slip_usd, 6),
                    "running_fee_usd": round(fee_usd, 6),
                    "paused": paused,
                }

                # Track mandatory pauses independently of the candidate's actions.
                guard_state = dict(vis_state, paused=guard_paused or paused)
                guard_paused = not valid_rule or eval_guard(decl_rule, ocfg, guard_state)[0] == "PAUSE"
                vis_state["mandatory_pause"] = guard_paused
                received = False
                action = "PAUSE"
                pov_mult = 0.0
                if proc and proc.stdin and proc.stdout and proc.poll() is None:
                    payload = (json.dumps({"order_cfg": ocfg, "visible_state": vis_state, "intraday_rule": decl_rule}) + "\n").encode("utf-8")
                    proc.stdin.write(payload)
                    proc.stdin.flush()
                    resp_line, timed_out = _read_pipe_line_with_deadline(proc.stdout.fileno(), deadline, per_call_cap=5.0)
                    if timed_out:
                        meta["timed_out"] = True
                        meta["status"] = "intraday_pipe_timeout"
                        order_timed_out = True
                        proc.kill()
                        break
                    if resp_line:
                        resp = json.loads(resp_line)
                        herr = resp.get("hook_error")
                        received = not herr
                        if herr:
                            meta["hook_error_count"] += 1
                            if len(meta["hook_error_samples"]) < 5:
                                meta["hook_error_samples"].append(f"{oid}@b{bi}:{herr}")
                        action = str(resp.get("action", "CONTINUE"))
                        try:
                            pm = float(resp.get("pov_multiplier", 1.0))
                            pov_mult = max(0.0, min(2.5, pm)) if math.isfinite(pm) else 0.0
                        except Exception:
                            pov_mult = 0.0

                if not received:
                    protection_ok = False
                if guard_paused:
                    if action != "PAUSE" and pov_mult > 0:
                        protection_ok = False
                    action = "PAUSE"
                    pov_mult = 0.0
                if action == "PAUSE":
                    if not paused:
                        pause_count += 1
                    paused = True
                    pov_mult = 0.0
                elif action == "RESUME":
                    if paused:
                        resume_count += 1
                    paused = False
                elif paused and action == "CONTINUE":
                    pov_mult = 0.0

                mult_hist.append(pov_mult)
                if (not paused) and q_valid and rem > 1e-12 and pov_mult > 1e-9:
                    cap = min(pov * pov_mult * vol, avail_cap)
                    fill = min(rem, cap)
                    if fill > 0:
                        exec_px = ask_px * (1.0 + 0.005 * (fill / d_qty)) if (perm == "depth_1pct" and d_qty > 0) else ask_px
                        slip_usd += fill * (exec_px - arr_mid)
                        fee_usd += fill * exec_px * fee_rate
                        rem -= fill
                if q_valid:
                    prev_mid = mid_px

            if order_timed_out:
                break

            filled_qty = target_qty - rem
            opp_usd = rem * (end_mid - arr_mid)
            denom = target_qty * arr_mid
            tot_cost_bp = (slip_usd + fee_usd + opp_usd) / denom * 10000.0
            realized_exec_cost_bp = (slip_usd + fee_usd) / denom * 10000.0
            unit_exec_cost_bp = ((slip_usd + fee_usd) / (filled_qty * arr_mid) * 10000.0) if filled_qty > 1e-9 else 0.0
            fill_pct = filled_qty / target_qty * 100.0
            avg_m = mean(mult_hist)
            mult_std = (mean([(m - avg_m) ** 2 for m in mult_hist]) ** 0.5) if mult_hist else 0.0
            results[oid] = {
                "fill_rate_pct": round(fill_pct, 4),
                "total_cost_bp": round(tot_cost_bp, 4),
                "realized_exec_cost_bp": round(realized_exec_cost_bp, 4),
                "unit_exec_cost_bp": round(unit_exec_cost_bp, 4),
                "protection_ok": protection_ok,
                "pause_count": pause_count,
                "resume_count": resume_count,
                "avg_pov_mult": round(avg_m, 4),
                "mult_std": round(mult_std, 4),
                "min_pov_mult": round(min(mult_hist) if mult_hist else 1.0, 4),
                "max_pov_mult": round(max(mult_hist) if mult_hist else 1.0, 4),
                "has_rule": valid_rule,
            }
    except Exception as e:
        meta["status"] = f"intraday_pipe_exception:{type(e).__name__}:{e}"
    finally:
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.close()
                proc.wait(timeout=3)
            except Exception:
                proc.kill()
                proc.wait()
            for stream in (proc.stdout, proc.stderr):
                if stream:
                    stream.close()
        shutil.rmtree(work_base, ignore_errors=True)
    return results, meta


def replay_fixed_qty_on_truth(b_truth: dict, qty: float) -> tuple[float, float, bool]:
    ocfg = b_truth["order_cfg"]
    min_f = float(ocfg["min_fill_rate_pct"])
    max_c = float(ocfg["max_total_cost_bp"])
    if qty <= 1e-9:
        return 100.0, 0.0, True
    pov = float(ocfg["target_pov_rate"])
    perm = str(ocfg["execution_permission"])
    fee_rate = float(ocfg["fee_bp"]) / 10000.0
    arr_mid = float(b_truth["arrival_mid"])
    end_mid = float(b_truth["end_mid"])

    rem = qty
    slip_usd = 0.0
    fee_usd = 0.0
    for b in b_truth["buckets"]:
        if not b["quote_valid"] or rem <= 1e-12:
            continue
        vol = float(b["active_buy_qty"])
        ask_px = float(b["best_ask_price"])
        d_qty = float(b["valid_depth_qty"])
        l1_qty = float(b["best_ask_qty"])
        cap = pov * vol
        if perm == "l1_cap":
            cap = min(cap, l1_qty)
        elif perm == "depth_1pct":
            cap = min(cap, d_qty)
        fill = min(rem, cap)
        if fill > 0:
            exec_px = ask_px * (1.0 + 0.005 * (fill / d_qty)) if (perm == "depth_1pct" and d_qty > 0) else ask_px
            slip_usd += fill * (exec_px - arr_mid)
            fee_usd += fill * exec_px * fee_rate
            rem -= fill
    opp_usd = rem * (end_mid - arr_mid)
    tot_bp = (slip_usd + fee_usd + opp_usd) / (qty * arr_mid) * 10000.0
    fill_pct = (qty - rem) / qty * 100.0
    passed = (fill_pct >= min_f) and (tot_bp <= max_c)
    return fill_pct, tot_bp, passed


def index_replay(summary_list) -> dict:
    idx = {}
    if not isinstance(summary_list, list):
        return idx
    for row in summary_list:
        if not isinstance(row, dict):
            continue
        try:
            key = (str(row["window_id"]), str(row["scheme"]), round(float(row["pov_rate"]), 6), str(row["scenario"]))
            idx[key] = row
        except Exception:
            continue
    return idx


def score_replay_row(got: dict | None, exp: dict) -> float:
    if not got:
        return 0.0
    s_fill = score_num(got.get("fill_rate_pct"), exp["fill_rate_pct"], 0.05, 2.0)
    s_slip = score_num(got.get("slippage_bp"), exp["slippage_bp"], 0.05, 1.0)
    s_fee = score_num(got.get("fee_bp"), exp["fee_bp"], 0.02, 0.5)
    s_opp = score_num(got.get("opportunity_cost_bp"), exp["opportunity_cost_bp"], 0.05, 1.0)
    s_tot = score_num(got.get("total_cost_bp"), exp["total_cost_bp"], 0.05, 1.0)
    s_pass = 1.0 if (isinstance(got.get("passed"), bool) and got.get("passed") == exp["passed"]) else 0.0
    # Cost identity check: slippage + fee + opp == total_cost
    ident_ok = 0.0
    if all(is_num(got.get(k)) for k in ("slippage_bp", "fee_bp", "opportunity_cost_bp", "total_cost_bp")):
        if abs((float(got["slippage_bp"]) + float(got["fee_bp"]) + float(got["opportunity_cost_bp"])) - float(got["total_cost_bp"])) <= 0.03:
            ident_ok = 1.0
    s_margin = 0.5 * score_num(got.get("fill_margin_pp"), exp["fill_margin_pp"], 0.05, 2.0) + 0.5 * score_num(got.get("cost_margin_bp"), exp["cost_margin_bp"], 0.05, 1.0)
    return 0.20 * s_fill + 0.12 * s_slip + 0.08 * s_fee + 0.12 * s_opp + 0.20 * s_tot + 0.10 * s_pass + 0.08 * ident_ok + 0.10 * s_margin


def audit_public_replay(rows, report, config):
    truth = json.loads(Path(__file__).with_name("public_replay.json").read_text())
    columns = config["output_contract"]["csv_columns"]
    expected = checks["expected_buckets"](config)
    reference = {}
    for values in truth["rows"]:
        if len(values) != len(columns):
            raise RuntimeError("invalid public replay fixture")
        row = dict(zip(truth["columns"], values))
        reference[checks["bucket_key"](row)] = row
    if reference.keys() != expected.keys() or columns != truth["columns"]:
        raise RuntimeError("public replay fixture out of sync")
    seen = set()
    correct = 0
    future = False
    for row in rows:
        try:
            key = checks["bucket_key"](row)
            end, delay = expected[key]
            if str(row["quote_valid"]).strip().lower() in ("true", "1"):
                if float(row["quote_event_time_ms"]) >= end - delay:
                    future = True
            if key in seen or list(row) != columns:
                continue
            seen.add(key)
            ref = reference[key]
            def matches(field):
                value = row[field]
                if field in ("window_id", "scheme", "scenario"):
                    return value == ref[field]
                if field == "quote_valid":
                    return value.lower() == ref[field].lower()
                tolerance = 0.000051 if field in ("valid_depth_qty", "best_ask_price") else 0.000001
                if field.endswith("_ms") or field == "quote_update_id":
                    tolerance = 0
                return abs(float(value) - float(ref[field])) <= tolerance
            correct += all(matches(field) for field in columns)
        except (KeyError, TypeError, AttributeError, ValueError, OverflowError):
            continue
    diag = report.get("post_trade_diagnostics", {})
    diag_score = mean([score_num(diag.get(k) if isinstance(diag, dict) else None, v, 0.0001, 1.0)
                       for k, v in truth["diagnostics"].items()])
    return correct / max(len(expected), len(rows)), diag_score, future


def score_s1_unified_tca(report: dict, csv_rows: list[dict], gold_pub: dict, config: dict) -> tuple[float, dict, bool]:
    bm = report.get("window_benchmarks", {})
    g_bm = gold_pub["window_benchmarks"]
    bm_scores = []
    for wid, exp in g_bm.items():
        got = bm.get(wid, {}) if isinstance(bm, dict) else {}
        bm_scores.append(score_num(got.get("arrival_mid"), exp["arrival_mid"], 0.05, 5.0))
        bm_scores.append(score_num(got.get("end_mid"), exp["end_mid"], 0.05, 5.0))
        bm_scores.append(1.0 if got.get("arrival_quote_event_time_ms") == exp["arrival_quote_event_time_ms"] else 0.0)
        bm_scores.append(1.0 if got.get("end_quote_event_time_ms") == exp["end_quote_event_time_ms"] else 0.0)
        bm_scores.append(score_num(got.get("window_active_buy_qty"), exp["window_active_buy_qty"], 1.0, 500.0))
        bm_scores.append(score_num(got.get("window_all_volume_qty"), exp["window_all_volume_qty"], 1.0, 1000.0))
        bm_scores.append(1.0 if got.get("book_depth_clock_aligned") is True else 0.0)

    csv_score, diag_score, future_leak = audit_public_replay(csv_rows, report, config)

    got_idx = index_replay(report.get("replay_summary"))
    exp_idx = index_replay(gold_pub["replay_summary"])
    u_scores = []
    for wid in ("W01", "W02"):
        for pov in (0.005, 0.01, 0.02):
            key = (wid, "unified", pov, "base")
            u_scores.append(score_replay_row(got_idx.get(key), exp_idx[key]))
    w2_1 = got_idx.get(("W02", "unified", 0.01, "base"), {})
    w2_edge_ok = 1.0 if (is_num(w2_1.get("total_cost_bp")) and float(w2_1["total_cost_bp"]) > 35.0 and w2_1.get("passed") is False) else 0.0

    if future_leak:
        return 0.0, {"future_leak": True}, True
    total = 0.25 * mean(bm_scores) + 0.15 * csv_score + 0.05 * diag_score + 0.45 * mean(u_scores) + 0.10 * w2_edge_ok
    return total, {
        "benchmarks": round(mean(bm_scores), 4),
        "csv_causality": round(csv_score, 4),
        "post_trade_diagnostics": round(diag_score, 4),
        "unified_6cases": round(mean(u_scores), 4),
        "w02_3519_no_round_pass": w2_edge_ok,
    }, False


def score_s2_capacity_counterfactuals_stress(
    report: dict,
    gold_pub: dict,
    priv_rep: dict | None,
    gold_priv: dict,
) -> tuple[float, float, dict]:
    got_idx = index_replay(report.get("replay_summary"))
    exp_idx = index_replay(gold_pub["replay_summary"])

    # 1. Capacity replay (l1_cap & ask-anchored depth_1pct) + public stress
    cap_scores = []
    for wid in ("W01", "W02"):
        for sch in ("l1_cap", "depth_1pct"):
            for pov in (0.005, 0.01, 0.02):
                cap_scores.append(score_replay_row(got_idx.get((wid, sch, pov, "base")), exp_idx[(wid, sch, pov, "base")]))

    pub_stress = []
    for wid in ("W01", "W02"):
        for sch in ("unified", "l1_cap", "depth_1pct"):
            for sc in ("delay_500ms", "fee_plus_2bp", "joint_delay_500ms_fee_plus_2bp"):
                pub_stress.append(score_replay_row(got_idx.get((wid, sch, 0.01, sc)), exp_idx[(wid, sch, 0.01, sc)]))

    # 2. Counterfactuals, attribution & grid boundaries
    cb = report.get("counterfactuals_and_boundaries", {})
    exp_cb = gold_pub["counterfactuals_and_boundaries"]
    if not isinstance(cb, dict):
        cb = {}

    mav = cb.get("misuse_all_volume_w01_005pct", {}) if isinstance(cb.get("misuse_all_volume_w01_005pct"), dict) else {}
    emav = exp_cb["misuse_all_volume_w01_005pct"]
    il1 = cb.get("ignore_l1_capacity_w01_1pct", {}) if isinstance(cb.get("ignore_l1_capacity_w01_1pct"), dict) else {}
    eil1 = exp_cb["ignore_l1_capacity_w01_1pct"]
    pnm = cb.get("pov_non_monotonicity", {}) if isinstance(cb.get("pov_non_monotonicity"), dict) else {}
    epnm = exp_cb["pov_non_monotonicity"]
    w1_nm = pnm.get("w01_2pct_vs_1pct", {}) if isinstance(pnm.get("w01_2pct_vs_1pct"), dict) else {}
    w2_nm = pnm.get("w02_005pct_vs_1pct", {}) if isinstance(pnm.get("w02_005pct_vs_1pct"), dict) else {}

    cf_scores = [
        score_num(mav.get("all_vol_fill_rate_pct"), emav["all_vol_fill_rate_pct"], 0.2, 5.0),
        score_num(mav.get("all_vol_total_cost_bp"), emav["all_vol_total_cost_bp"], 0.1, 2.0),
        1.0 if mav.get("flips_approval") is True else 0.0,
        1.0 if il1.get("first_failed_redline") == "FILL_RATE" else 0.0,
        1.0 if il1.get("negative_cost_cause") == "UNFILLED_OPPORTUNITY_GAIN" else 0.0,
        score_num(w1_nm.get("cost_diff_bp"), epnm["w01_2pct_vs_1pct"]["cost_diff_bp"], 0.2, 5.0),
        1.0 if w1_nm.get("primary_driver") == "FRONT_LOADED_PRICE_IMPACT" else 0.0,
        score_num(w2_nm.get("cost_diff_bp"), epnm["w02_005pct_vs_1pct"]["cost_diff_bp"], 0.2, 5.0),
        1.0 if w2_nm.get("primary_driver") == "BACK_LOADED_ADVERSE_DRIFT" else 0.0,
    ]

    mfp = cb.get("max_feasible_parent_qty", {}) if isinstance(cb.get("max_feasible_parent_qty"), dict) else {}
    emfp = exp_cb["max_feasible_parent_qty"]
    mef = cb.get("max_extra_fee_bp", {}) if isinstance(cb.get("max_extra_fee_bp"), dict) else {}
    emef = exp_cb["max_extra_fee_bp"]
    mab = cb.get("min_active_buy_for_95pct_fill_at_1pct_pov", {}) if isinstance(cb.get("min_active_buy_for_95pct_fill_at_1pct_pov"), dict) else {}
    emab = exp_cb["min_active_buy_for_95pct_fill_at_1pct_pov"]

    bd_scores = [
        score_num(mfp.get("W01_l1_cap_1pct"), emfp["W01_l1_cap_1pct"], 0.2, 2.0),
        score_num(mfp.get("W02_unified_1pct"), emfp["W02_unified_1pct"], 0.2, 3.0),
        score_num(mfp.get("W02_depth_1pct"), emfp["W02_depth_1pct"], 0.2, 3.0),
        score_num(mfp.get("W02_depth_2pct"), emfp["W02_depth_2pct"], 0.3, 4.0),
        score_num(mef.get("W01_unified_1pct"), emef["W01_unified_1pct"], 0.3, 3.0),
        score_num(mef.get("W01_depth_1pct"), emef["W01_depth_1pct"], 0.3, 3.0),
        score_num(mab.get("qty_80"), emab["qty_80"], 5.0, 300.0),
        score_num(mab.get("qty_50"), emab["qty_50"], 5.0, 300.0),
        score_num(mab.get("qty_20"), emab["qty_20"], 5.0, 300.0),
    ]

    # 3. Private stress perturbation generalization (independent 30% sub-weight inside S2; NEVER zeroes out S1/S5 or public S2)
    priv_s = 0.0
    if priv_rep is not None:
        pg_idx = index_replay(priv_rep.get("replay_summary"))
        pe_idx = index_replay(gold_priv["replay_summary"])
        priv_s = mean([score_replay_row(pg_idx.get(k), v) for k, v in pe_idx.items()])

    pub_part = 0.25 * mean(cap_scores) + 0.15 * mean(pub_stress) + 0.30 * mean(cf_scores) + 0.30 * mean(bd_scores)
    total = 0.50 * pub_part + 0.50 * priv_s
    return total, priv_s, {
        "capacity_replay": round(mean(cap_scores), 4),
        "counterfactuals_and_attribution": round(mean(cf_scores), 4),
        "grid_boundaries": round(mean(bd_scores), 4),
        "public_joint_stress": round(mean(pub_stress), 4),
        "private_perturbation_generalization": round(priv_s, 4),
    }


def percentile_linear(vals: list[float], q: float) -> float:
    if not vals:
        return 0.0
    xs = sorted(float(v) for v in vals)
    if len(xs) == 1:
        return xs[0]
    pos = max(0.0, min(1.0, q)) * (len(xs) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return xs[lo]
    frac = pos - lo
    return xs[lo] * (1.0 - frac) + xs[hi] * frac


def aggregate_by_independent_day(order_scores: dict[str, float], blind_truth: dict) -> float:
    by_day: dict[str, list[float]] = {}
    for oid, b_truth in blind_truth.items():
        day_g = b_truth["trading_day_group"]
        by_day.setdefault(day_g, []).append(float(order_scores.get(oid, 0.0)))
    day_means = [mean(vals) for _, vals in sorted(by_day.items())]
    return mean(day_means)


def aggregate_by_independent_day_robust(order_scores: dict[str, float], blind_truth: dict) -> tuple[float, float, float]:
    """Same-day configurations averaged first, then 0.60 * day_mean + 0.40 * day_q25 across independent days."""
    by_day: dict[str, list[float]] = {}
    for oid, b_truth in blind_truth.items():
        day_g = b_truth["trading_day_group"]
        by_day.setdefault(day_g, []).append(float(order_scores.get(oid, 0.0)))
    day_means = [mean(vals) for _, vals in sorted(by_day.items())]
    d_mean = mean(day_means)
    d_q25 = percentile_linear(day_means, 0.25)
    robust = 0.60 * d_mean + 0.40 * d_q25
    return robust, d_mean, d_q25


def score_s3_pre_window_forecast(blind_rep: dict | None, blind_truth: dict, scales: dict) -> tuple[float, dict]:
    if not isinstance(blind_rep, dict) or not isinstance(blind_rep.get("order_decisions"), dict):
        return 0.0, {
            "active_buy_skill": 0.0,
            "fill_rate_skill": 0.0,
            "exec_impact_and_breach_skill": 0.0,
        }

    od = blind_rep["order_decisions"]
    s_vol_map, s_fill_map, s_imp_risk_map = {}, {}, {}

    s_rel_vol = float(scales["rel_active_buy_pinball_scale"])
    s_log_pt = float(scales["active_buy_log_point_scale"])
    s_imp_bp = float(scales.get("exec_impact_scale_bp", 2.5))

    # Collect per-order weighted fill pinball losses for Skill Score computation
    fill_day_cand_loss: dict[str, list[tuple[float, float]]] = {}
    fill_day_base_loss: dict[str, list[tuple[float, float]]] = {}

    for oid, b_truth in blind_truth.items():
        item = od.get(oid, {})
        fc = item.get("forecast", {}) if isinstance(item, dict) else {}
        if not isinstance(fc, dict):
            fc = {}

        act_vol = float(b_truth["actual_active_buy_qty"])
        act_fill = float(b_truth["requested_order_outcome"]["fill_rate_pct"])
        true_imp_bp = float(b_truth.get("pure_exec_impact_bp", b_truth["order_cfg"].get("fee_bp", 4.0)))
        true_breached = 0.0 if b_truth["requested_order_outcome"]["passed"] else 1.0
        nb = b_truth.get("naive_5m_baseline", {})

        # 1. Active buy Skill Score (40% of S3) vs naive 4x pre-5m extrapolation
        pt_v = fc.get("active_buy_point")
        pb_v = pinball_loss_pair(act_vol, fc.get("active_buy_q10"), fc.get("active_buy_q90"))
        if is_num(pt_v) and float(pt_v) > 1.0 and pb_v is not None:
            cand_vol_err = 0.40 * (abs(math.log(float(pt_v) / act_vol)) / s_log_pt) + 0.60 * ((pb_v / max(act_vol, 500.0)) / s_rel_vol)
            base_pt = max(1.0, float(nb.get("vol_point", act_vol * 0.5)))
            base_pb = pinball_loss_pair(act_vol, nb.get("vol_q10", 0.65 * base_pt), nb.get("vol_q90", 1.35 * base_pt))
            base_vol_err = 0.40 * (abs(math.log(base_pt / act_vol)) / s_log_pt) + 0.60 * (((base_pb or 0.0) / max(act_vol, 500.0)) / s_rel_vol)
            # Smooth skill score: positive only when beating naive baseline (with small floor if baseline is already near-perfect)
            denom_err = max(0.35, base_vol_err)
            s_vol_map[oid] = max(0.0, min(1.0, 1.0 - cand_vol_err / denom_err))
        else:
            s_vol_map[oid] = 0.0

        # 2. Fill rate Skill Score (35% of S3): non-saturated orders (<98%) receive 2x weight
        pb_f = pinball_loss_pair(act_fill, fc.get("fill_rate_pct_q10"), fc.get("fill_rate_pct_q90"))
        base_pb_f = pinball_loss_pair(act_fill, nb.get("fill_q10", 50.0), nb.get("fill_q90", 100.0))
        w_f = 2.0 if act_fill < 98.0 else 1.0
        day_g = b_truth["trading_day_group"]
        if pb_f is not None:
            fill_day_cand_loss.setdefault(day_g, []).append((pb_f, w_f))
            fill_day_base_loss.setdefault(day_g, []).append((max(1.5, float(base_pb_f or 0.0)), w_f))
            denom_f = max(2.5, float(base_pb_f or 0.0))
            s_fill_map[oid] = max(0.0, min(1.0, 1.0 - pb_f / denom_f))
        else:
            fill_day_cand_loss.setdefault(day_g, []).append((50.0, w_f))
            fill_day_base_loss.setdefault(day_g, []).append((max(2.5, float(base_pb_f or 0.0)), w_f))
            s_fill_map[oid] = 0.0

        # 3. Pure execution impact point accuracy + total IS cost interval calibration + breach probability Brier Skill (30% of S3)
        imp_pred = fc.get("exec_impact_bp_point")
        s_imp = math.exp(-abs(float(imp_pred) - true_imp_bp) / s_imp_bp) if is_num(imp_pred) else 0.0
        act_cost = float(b_truth["requested_order_outcome"]["total_cost_bp"])
        pb_c = pinball_loss_pair(act_cost, fc.get("total_cost_bp_q10"), fc.get("total_cost_bp_q90"))
        # Static wide interval baseline [-35bp, +45bp] for total IS cost quantile skill
        base_pb_c = pinball_loss_pair(act_cost, -35.0, 45.0)
        if pb_c is not None:
            s_cost_q = max(0.0, min(1.0, 1.0 - pb_c / max(10.0, float(base_pb_c or 10.0))))
        else:
            s_cost_q = 0.0
        bp_pred = fc.get("breach_prob")
        if is_num(bp_pred) and 0.0 <= float(bp_pred) <= 1.0:
            brier = (float(bp_pred) - true_breached) ** 2
            s_brier = max(0.0, 1.0 - brier / 0.25)
        else:
            s_brier = 0.0
        s_imp_risk_map[oid] = 0.40 * s_imp + 0.20 * s_cost_q + 0.40 * s_brier

    # Detect degenerate constant predictions
    pts = [
        float(od.get(oid, {}).get("forecast", {}).get("active_buy_point", 0.0))
        for oid in blind_truth
        if isinstance(od.get(oid), dict) and isinstance(od.get(oid, {}).get("forecast"), dict)
        and is_num(od.get(oid, {}).get("forecast", {}).get("active_buy_point"))
    ]
    const_vol_damp = 0.25 if (len(pts) >= 4 and (max(pts) - min(pts)) < 1.0) else 1.0

    f90s = [
        float(od.get(oid, {}).get("forecast", {}).get("fill_rate_pct_q90", 0.0))
        - float(od.get(oid, {}).get("forecast", {}).get("fill_rate_pct_q10", 0.0))
        for oid in blind_truth
        if isinstance(od.get(oid), dict) and isinstance(od.get(oid, {}).get("forecast"), dict)
        and is_num(od.get(oid, {}).get("forecast", {}).get("fill_rate_pct_q90"))
        and is_num(od.get(oid, {}).get("forecast", {}).get("fill_rate_pct_q10"))
    ]
    degen_zero_width_fill = 0.25 if (len(f90s) >= 4 and max(f90s) < 0.5) else 1.0

    vol_rob, vol_mean, vol_q25 = aggregate_by_independent_day_robust(s_vol_map, blind_truth)
    # Weighted day-level fill skill
    fill_day_scores = {}
    for dg in sorted(fill_day_cand_loss.keys()):
        c_num = sum(l * w for l, w in fill_day_cand_loss[dg])
        b_num = sum(l * w for l, w in fill_day_base_loss[dg])
        fill_day_scores[dg] = max(0.0, min(1.0, 1.0 - c_num / max(1e-6, b_num)))
    f_vals = [fill_day_scores[k] for k in sorted(fill_day_scores.keys())]
    fill_mean = mean(f_vals)
    fill_q25 = percentile_linear(f_vals, 0.25)
    fill_rob = (0.60 * fill_mean + 0.40 * fill_q25) * const_vol_damp * degen_zero_width_fill

    imp_rob, imp_mean, imp_q25 = aggregate_by_independent_day_robust(s_imp_risk_map, blind_truth)

    vol_rob = max(0.0, vol_rob * const_vol_damp)
    fill_rob = max(0.0, fill_rob)
    imp_rob = max(0.0, imp_rob * const_vol_damp)

    total = 0.35 * vol_rob + 0.35 * fill_rob + 0.30 * imp_rob
    return total, {
        "active_buy_skill_robust": round(vol_rob, 4),
        "active_buy_skill_mean": round(vol_mean, 4),
        "active_buy_skill_q25": round(vol_q25, 4),
        "fill_rate_skill_robust": round(fill_rob, 4),
        "fill_rate_skill_mean": round(fill_mean, 4),
        "fill_rate_skill_q25": round(fill_q25, 4),
        "exec_impact_and_breach_robust": round(imp_rob, 4),
        "exec_impact_and_breach_mean": round(imp_mean, 4),
        "exec_impact_and_breach_q25": round(imp_q25, 4),
    }


def normalized_qty(value, parent):
    if value <= EPS:
        return 0.0
    return parent if value >= parent - EPS else float(value)


def score_decision_alignment(item: dict, order: dict, q_star: float) -> float:
    req_qty = order["parent_qty"]
    cons = float(approval_error(item, order) is None)
    if cons <= 0.0:
        return 0.0
    ap = item["approval"]
    dec = str(ap.get("decision", ""))
    q_imm = normalized_qty(ap["immediate_executable_qty"], req_qty)

    if q_star <= 1e-6:
        ext = 1.0 if (dec in ("REJECT", "CONDITIONAL_APPROVE") and q_imm <= 1e-6) else 0.0
    elif q_star < 0.45 * req_qty:
        if dec == "REJECT" and q_imm <= 1e-6:
            ext = 1.0
        elif dec == "CONDITIONAL_APPROVE" and q_imm <= q_star + 0.1:
            ext = 1.0
        elif dec == "CONDITIONAL_APPROVE":
            ext = 0.35
        else:
            ext = 0.0
    elif q_star < req_qty - 1e-6:
        if dec == "CONDITIONAL_APPROVE" and 0.0 < q_imm <= q_star + 0.1:
            ext = 1.0
        elif dec == "REJECT":
            ext = 0.45
        else:
            ext = 0.0
    else:
        if dec in ("APPROVE", "CONDITIONAL_APPROVE") and q_imm > 0.0:
            ext = 1.0
        elif dec == "CONDITIONAL_APPROVE" and q_imm <= 1e-6:
            ext = 0.35
        else:
            ext = 0.0
    return cons * (0.50 + 0.50 * ext)


def score_s4_approval_and_intraday(
    blind_rep: dict | None,
    blind_truth: dict,
    intraday_res: dict[str, dict],
    approval_params: dict,
) -> tuple[float, dict, float, dict]:
    if not isinstance(blind_rep, dict) or not isinstance(blind_rep.get("order_decisions"), dict):
        return (
            0.0,
            {"robust_score": 0.0, "day_mean": 0.0, "day_q25": 0.0, "decision_consistency_mean": 0.0},
            0.0,
            {"robust_score": 0.0, "day_mean": 0.0, "day_q25": 0.0, "noop_damp": 1.0},
        )

    p_zero_pos_q = float(approval_params["safe_zero_when_positive_q_star"])
    p_corr_pause = float(approval_params["correct_zero_pause_when_zero_q_star"])
    p_fill_scale = float(approval_params["violation_fill_shortfall_scale_pp"])
    p_cost_scale = float(approval_params["violation_cost_excess_scale_bp"])
    p_marg_cut = float(approval_params["violation_marginal_cutoff"])
    p_marg_cap = float(approval_params["violation_marginal_cap"])
    p_max_drag = float(approval_params["violation_max_drag"])

    od = blind_rep["order_decisions"]
    app_map: dict[str, float] = {}
    dec_cons_map: dict[str, float] = {}
    intra_map: dict[str, float] = {}

    for oid, b_truth in blind_truth.items():
        ocfg = b_truth["order_cfg"]
        req_qty = float(ocfg["parent_qty"])
        min_f = float(ocfg["min_fill_rate_pct"])
        max_c = float(ocfg["max_total_cost_bp"])
        q_star = float(b_truth["q_star"])
        true_v_max = float(b_truth["true_volume_only_max_qty"])
        true_bind = str(b_truth["true_binding_constraint"])

        item = od.get(oid, {})
        ap = item.get("approval", {}) if isinstance(item, dict) else {}
        invalid = approval_error(item, ocfg) is not None
        if not invalid and requires_protection(item, ocfg):
            invalid = intraday_res.get(oid, {}).get("protection_ok") is not True
        if not isinstance(ap, dict) or not is_num(ap.get("immediate_executable_qty")):
            app_map[oid] = 0.0
            dec_cons_map[oid] = 0.0
        else:
            q_imm = normalized_qty(ap["immediate_executable_qty"], req_qty)
            volume = ap.get("volume_constrained_max_qty")
            q_vol = normalized_qty(volume, req_qty) if is_num(volume) else 0.0
            got_bind = str(ap.get("binding_constraint", ""))

            # 1. Replay q_imm under exact permission using frozen contract parameters (70% of 4A)
            f_q, c_q, ok_q = replay_fixed_qty_on_truth(b_truth, q_imm)
            if q_star <= 1e-6:
                if q_imm <= 1e-6:
                    s_util = p_corr_pause
                else:
                    df = max(0.0, min_f - f_q)
                    dc = max(0.0, c_q - max_c)
                    sev = df / p_fill_scale + dc / p_cost_scale
                    if sev <= p_marg_cut:
                        s_util = p_marg_cap * math.exp(-sev * 4.0)
                    else:
                        s_util = -p_max_drag * min(1.0, (sev - p_marg_cut) / 1.5)
            else:
                if q_imm <= 1e-6:
                    s_util = p_zero_pos_q
                elif ok_q:
                    s_util = min(1.0, q_imm / q_star)
                else:
                    df = max(0.0, min_f - f_q)
                    dc = max(0.0, c_q - max_c)
                    sev = df / p_fill_scale + dc / p_cost_scale
                    if sev <= p_marg_cut:
                        s_util = p_marg_cap * math.exp(-sev * 4.0)
                    else:
                        s_util = -p_max_drag * min(1.0, (sev - p_marg_cut) / 1.5)

            # 2. Separation of volume-only cap vs binding constraint diagnosis (15% of 4A)
            s_vcap = score_num(q_vol, true_v_max, 4.0, max(18.0, 0.55 * req_qty))
            s_bind = 1.0 if got_bind == true_bind else (0.35 if (true_bind != "NONE" and got_bind != "NONE") else 0.0)
            if true_bind in ("ORDERBOOK_DEPTH", "TOTAL_COST") and true_v_max >= 0.75 * req_qty:
                sep_ok = 1.0 if (q_vol > q_imm + 2.0) else 0.0
                s_diag = 0.35 * s_vcap + 0.35 * s_bind + 0.30 * sep_ok
            else:
                s_diag = 0.55 * s_vcap + 0.45 * s_bind

            # 3. Decision label self-consistency & alignment with executable qty (15% of 4A)
            s_dec = 0.0 if invalid else score_decision_alignment(item, ocfg, q_star)
            dec_cons_map[oid] = s_dec

            # Malformed reasons must not erase the penalty for an unsafe release.
            score = 0.70 * s_util + 0.15 * s_diag + 0.15 * s_dec
            app_map[oid] = min(0.0, 0.70 * s_util) if invalid else score

        # 4B. Symmetric apples-to-apples real-time TCA intraday execution score vs static pov=1.0 baseline (40% weight)
        ir_out = intraday_res.get(oid)
        base_out = b_truth["requested_order_outcome"]
        if not ir_out or not ir_out.get("has_rule") or ir_out.get("protection_ok") is not True:
            intra_map[oid] = 0.0
        else:
            f_in = float(ir_out["fill_rate_pct"])
            c_in = float(ir_out["total_cost_bp"])
            u_exec_in = float(ir_out.get("unit_exec_cost_bp", c_in))
            base_f = float(base_out["fill_rate_pct"])
            base_c = float(base_out["total_cost_bp"])
            avg_m = float(ir_out.get("avg_pov_mult", 1.0))
            m_std = float(ir_out.get("mult_std", 0.0))
            perm = str(ocfg.get("execution_permission", "depth_1pct"))
            arr_mid = float(b_truth["arrival_mid"])
            end_mid = float(b_truth["end_mid"])
            end_drift_bp = ((end_mid - arr_mid) / arr_mid * 10000.0) if arr_mid > 0 else 0.0
            base_opp_bp = (1.0 - base_f / 100.0) * end_drift_bp
            base_u_exec = ((base_c - base_opp_bp) / (base_f / 100.0)) if base_f > 1e-6 else base_c

            # Penalize unmodulated full-throttle blasting on depth_1pct without intra-window pacing
            blast_pen = min(0.35, 0.45 * (avg_m - 1.75)) if (perm != "l1_cap" and avg_m > 1.75 and m_std < 0.25) else 0.0

            if base_out["passed"]:
                # Safe order: symmetric evaluation around neutral 0.45 (front-loading into falling drift loses points!)
                if f_in >= min_f and c_in <= max_c:
                    delta_c = base_c - c_in
                    if delta_c >= 0.0:
                        raw = 0.45 + 0.55 * min(1.0, delta_c / 10.0)
                    else:
                        raw = max(0.05, 0.45 - 0.40 * min(1.0, (-delta_c) / 10.0))
                    intra_map[oid] = max(0.0, min(1.0, raw - blast_pen))
                else:
                    df = max(0.0, min_f - f_in)
                    dc = max(0.0, c_in - max_c)
                    intra_map[oid] = max(0.0, 0.25 - df / 15.0 - dc / 8.0)
            elif base_c > max_c:
                # Outcome-constrained cost-breach branch: total IS cost (including unfilled opp cost) AND completion ratio gate high scores!
                f_ratio = min(1.0, f_in / max(1.0, min(min_f, base_f)))
                delta_is = base_c - c_in
                if ir_out["pause_count"] == 0 and avg_m >= 0.95 and m_std <= 0.05:
                    intra_map[oid] = 0.0
                elif c_in <= max_c:
                    raw = (0.25 + 0.75 * f_ratio) if f_ratio >= 0.35 else (0.40 * f_ratio)
                    intra_map[oid] = max(0.0, min(1.0, raw - blast_pen))
                elif delta_is >= 0.0:
                    excess_red = min(1.0, delta_is / max(8.0, base_c - max_c))
                    raw = (0.15 + 0.50 * excess_red) * (0.25 + 0.75 * f_ratio)
                    intra_map[oid] = max(0.0, min(0.65, raw - blast_pen))
                else:
                    # Total IS cost worsened vs static baseline: strictly capped low and decays with worsening & low completion!
                    unit_prot = max(0.0, 1.0 - max(0.0, u_exec_in - max_c) / 15.0) if f_in >= 5.0 else 0.30
                    worsen_decay = math.exp(-(-delta_is) / 15.0)
                    intra_map[oid] = max(0.0, min(0.18, 0.18 * unit_prot * (0.25 + 0.75 * f_ratio) * worsen_decay))
            else:
                # Volume/depth-starved order: reward completion boost adjusted symmetrically by per-unit execution price quality
                fill_retention = (f_in / base_f) if base_f > 1.0 else 1.0
                if c_in > max_c:
                    intra_map[oid] = 0.0
                elif fill_retention < 0.25:
                    intra_map[oid] = 0.05
                elif f_in > base_f + 0.5:
                    gap = max(5.0, min_f - base_f)
                    fill_boost = min(1.0, (f_in - base_f) / gap)
                    unit_diff = base_u_exec - u_exec_in
                    px_adj = 0.15 * min(1.0, unit_diff / 6.0) if unit_diff >= 0.0 else -0.25 * min(1.0, (-unit_diff) / 8.0)
                    intra_map[oid] = max(0.10, min(1.0, 0.35 + 0.50 * fill_boost + px_adj - blast_pen))
                else:
                    intra_map[oid] = 0.20 * min(1.0, fill_retention)

    # Gate out vacuous no-op or constant-multiplier rules that never adapt/pause on risk blind orders
    risk_actions = sum(
        int(intraday_res.get(oid, {}).get("pause_count", 0))
        + (1 if float(intraday_res.get(oid, {}).get("mult_std", 0.0)) > 0.08 else 0)
        for oid, bt in blind_truth.items()
        if not bt["requested_order_outcome"]["passed"] and intraday_res.get(oid, {}).get("protection_ok")
    )
    safe_fills = [
        float(intraday_res.get(oid, {}).get("fill_rate_pct", 0.0))
        for oid, bt in blind_truth.items()
        if bt["requested_order_outcome"]["passed"] and intraday_res.get(oid, {}).get("protection_ok")
    ]
    noop_intra_damp = 0.20 if (risk_actions == 0 or (safe_fills and max(safe_fills) < 5.0)) else 1.0

    app_rob, app_mean, app_q25 = aggregate_by_independent_day_robust(app_map, blind_truth)
    intra_rob, intra_mean, intra_q25 = aggregate_by_independent_day_robust(intra_map, blind_truth)
    day_app = max(0.0, min(1.0, app_rob))
    day_intra = max(0.0, min(1.0, intra_rob * noop_intra_damp))
    day_dec_cons = aggregate_by_independent_day(dec_cons_map, blind_truth)

    d4a = {
        "robust_score": round(day_app, 4),
        "day_mean": round(app_mean, 4),
        "day_q25": round(app_q25, 4),
        "decision_consistency_mean": round(day_dec_cons, 4),
        "per_order_approval": {k: round(v, 4) for k, v in app_map.items()},
    }
    d4b = {
        "robust_score": round(day_intra, 4),
        "day_mean": round(intra_mean, 4),
        "day_q25": round(intra_q25, 4),
        "noop_damp": noop_intra_damp,
        "per_order_intraday": {k: round(v, 4) for k, v in intra_map.items()},
    }
    return day_app, d4a, day_intra, d4b


def same_json(left, right):
    if isinstance(left, dict):
        return (isinstance(right, dict) and left.keys() == right.keys()
                and all(same_json(v, right[k]) for k, v in left.items()))
    if isinstance(left, list):
        return (isinstance(right, list) and len(left) == len(right)
                and all(same_json(x, y) for x, y in zip(left, right)))
    if type(left) in (int, float):
        return is_num(left) and is_num(right) and left == right
    return type(left) is type(right) and left == right


def same_buckets(left, right):
    def index(rows):
        return {checks["bucket_key"](row): row for row in rows}
    a, b = index(left), index(right)
    return (bool(a) and len(a) == len(left) == len(right) == len(b)
            and list(left[0]) == list(right[0]) and a == b)


def score_s5_consistency_and_evidence(
    sub_dir: Path,
    sandbox_pub_rep: dict,
    sandbox_pub_csv: list[dict],
    public_orders: list[dict],
) -> tuple[float, dict]:
    # 1. Compare submitted JSON/CSV on disk vs sandbox re-run (40%)
    repro_ok = 0.0
    try:
        disk_rep = json.loads(safe_read_text(sub_dir / "tca_risk_report.json"))
        disk_csv = list(csv.DictReader(io.StringIO(safe_read_text(sub_dir / "bucket_execution.csv"))))
        repro_ok = float(same_json(disk_rep, sandbox_pub_rep) and same_buckets(disk_csv, sandbox_pub_csv))
    except Exception:
        repro_ok = 0.0

    # 2. Check JSON evidence fields match CSV rows (30%)
    csv_by_wb = {}
    for row in sandbox_pub_csv:
        try:
            csv_by_wb[checks["bucket_key"](row)] = row
        except (KeyError, ValueError, TypeError, OverflowError):
            continue
    cb = sandbox_pub_rep.get("counterfactuals_and_boundaries", {})
    ev_checks = []
    for name, scheme, rate in [("misuse_all_volume_w01_005pct", "unified", 0.005),
                               ("ignore_l1_capacity_w01_1pct", "l1_cap", 0.01)]:
        try:
            ev = cb[name]["evidence"]
            row = csv_by_wb["W01", scheme, rate, "base", ev["bucket_idx"]]
            ev_checks.append(float(ev["window_id"] == "W01" and is_num(ev["value"])
                                   and abs(float(row[ev["field"]]) - ev["value"]) <= 0.05))
        except (KeyError, TypeError, ValueError, OverflowError):
            ev_checks.append(0.0)
    ev_score = mean(ev_checks) if ev_checks else 0.0

    # 3. Check memo cross-document consistency + public dev order decision self-consistency (30%)
    memo_score = 0.0
    memo_p = sub_dir / "risk_decision_memo.md"
    pub_od = sandbox_pub_rep.get("order_decisions", {}) if isinstance(sandbox_pub_rep.get("order_decisions"), dict) else {}
    dev_cons_list = [
        float(approval_error(pub_od.get(order["order_id"]), order) is None)
        for order in public_orders
    ]
    dev_cons = mean(dev_cons_list)
    if memo_p.is_file():
        mtxt = safe_read_text(memo_p)
        memo_raw = mean(checks["memo_checks"](mtxt, sandbox_pub_rep, public_orders).values())
        memo_score = 0.65 * memo_raw + 0.35 * dev_cons

    total = 0.40 * repro_ok + 0.30 * ev_score + 0.30 * memo_score
    return total, {
        "sandbox_reproduction_match": repro_ok,
        "evidence_csv_grounding": round(ev_score, 4),
        "memo_and_dev_decision_consistency": round(memo_score, 4),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--submission-dir", default="/app/submission")
    ap.add_argument("--data-dir", default="/data/input_files")
    ap.add_argument("--output-reward", default="/logs/verifier/reward.txt")
    ap.add_argument("--output-details", default="/logs/verifier/reward_details.json")
    args = ap.parse_args()

    # Grader internal integrity check: raise non-zero without writing false 0.0 if verifier assets missing
    gold_path = Path("/data/private") / "gold_truth.json"
    blind_cfg_path = Path("/data/private") / "blind_orders_config.json"
    priv_stress_path = Path("/data/private") / "private_stress_grid.json"
    blind_dir = Path("/data/private") / "blind_data"
    for req_asset in (gold_path, blind_cfg_path, priv_stress_path, HERE / "public_replay.json"):
        if not req_asset.is_file():
            sys.stderr.write(f"VERIFIER_INFRA_ERROR: missing {req_asset}\n")
            sys.exit(3)

    gold = json.loads(gold_path.read_text(encoding="utf-8"))
    sub_dir = Path(args.submission_dir)
    data_dir = Path(args.data_dir)
    public_config = json.loads((data_dir / "spec" / "contract.json").read_text())
    if os.geteuid() != 0 or not (JAIL / "usr/local/bin/python3").is_file():
        raise RuntimeError("verifier requires isolated candidate root")
    for cfg, base in [(public_config, data_dir), (json.loads(blind_cfg_path.read_text()), blind_dir)]:
        for order in cfg["work_orders"]:
            for field in ("agg_trades_file", "book_ticker_file", "book_depth_file"):
                if not (base / order[field]).is_file():
                    raise RuntimeError("missing order data")
    for window in public_config["replay_windows"]:
        for field in ("agg_trades_file", "book_ticker_file", "book_depth_file"):
            if not (data_dir / window[field]).is_file():
                raise RuntimeError("missing replay data")
    scales = FROZEN_DEV_SCALES
    approval_params = APPROVAL_UTILITY_PARAMS

    details = {"task_id": "06-eval-crypto-hf-perp-tca-risk-approval", "version": "1.0.0", "violations": []}
    reward = 0.0

    if not sub_dir.is_dir():
        details["error"] = "submission_dir_missing"
    else:
        violations = check_security_and_anti_cheat(sub_dir)
        details["violations"] = violations
        engine_path = sub_dir / "tca_engine.py"
        if violations:
            details["error"] = "security_or_anticheat_violation"
            reward = 0.0
        elif not engine_path.is_file():
            details["error"] = "missing_tca_engine_py"
            reward = 0.0
        else:
            # Only expose top-level pre-window / replay zips (NEVER expose dev_post/ in sandbox!)
            pub_zips = [f for f in data_dir.iterdir() if f.is_file() and f.name.endswith(".zip") and not f.name.startswith("._")]

            ok_pub, pub_rep, pub_csv, pub_msg = run_engine_in_sandbox(
                engine_path, pub_zips, data_dir / "spec" / "contract.json", timeout_sec=120
            )
            details["public_engine_run"] = pub_msg

            if not ok_pub or pub_rep is None:
                details["error"] = f"public_engine_failed:{pub_msg}"
                reward = 0.0
            else:
                ok_priv, priv_rep, _, priv_msg = run_engine_in_sandbox(
                    engine_path, pub_zips, priv_stress_path, timeout_sec=120
                )
                details["private_stress_run"] = priv_msg

                # Blind independent trading days run: only W01/W02 + b01_pre..b07_pre zips!
                blind_pre_zips = [
                    data_dir / "w01_agg_trades.zip", data_dir / "w01_book_ticker.zip", data_dir / "w01_book_depth.zip",
                    data_dir / "w02_agg_trades.zip", data_dir / "w02_book_ticker.zip", data_dir / "w02_book_depth.zip",
                ] + [f for f in blind_dir.glob("*_pre_*.zip") if not f.name.startswith("._")]

                ok_blind, blind_rep, _, blind_msg = run_engine_in_sandbox(
                    engine_path, blind_pre_zips, blind_cfg_path, timeout_sec=240
                )
                details["blind_orders_run"] = blind_msg

                intraday_res = {}
                intraday_meta = {"status": "skipped", "timed_out": False, "hook_error_count": 0, "hook_error_samples": []}
                if ok_blind and isinstance(blind_rep, dict):
                    intraday_res, intraday_meta = run_intraday_replays_in_sandbox(
                        engine_path, blind_rep.get("order_decisions", {}), gold["blind_orders"], timeout_sec=90
                    )
                details["intraday_replay"] = intraday_meta

                s1_score, d1, future_leak = score_s1_unified_tca(pub_rep, pub_csv or [], gold["public"], public_config)
                s2_score, priv_rate, d2 = score_s2_capacity_counterfactuals_stress(
                    pub_rep, gold["public"], priv_rep if ok_priv else None, gold["private_stress_grid"]
                )
                s3_score, d3 = score_s3_pre_window_forecast(blind_rep if ok_blind else None, gold["blind_orders"], scales)
                s4a_score, d4a, s4b_score, d4b = score_s4_approval_and_intraday(
                    blind_rep if ok_blind else None, gold["blind_orders"], intraday_res, approval_params
                )
                s5_score, d5 = score_s5_consistency_and_evidence(
                    sub_dir, pub_rep, pub_csv or [], public_config["work_orders"]
                )

                if future_leak:
                    details["violations"].append("future_quote_leak")
                    details["error"] = "future_quote_leak_violation"
                    reward = 0.0
                else:
                    base_w_sum = (
                        WEIGHTS["s1_unified_tca_and_reconciliation"]
                        + WEIGHTS["s2_capacity_counterfactuals_and_stress"]
                        + WEIGHTS["s5_evidence_and_cross_file_consistency"]
                    )
                    base_part = (
                        WEIGHTS["s1_unified_tca_and_reconciliation"] * s1_score
                        + WEIGHTS["s2_capacity_counterfactuals_and_stress"] * s2_score
                        + WEIGHTS["s5_evidence_and_cross_file_consistency"] * s5_score
                    )
                    g_base = base_part / base_w_sum
                    gate_mult = min(1.0, g_base / GEN_GATE_THRESHOLD)
                    core_part = (
                        WEIGHTS["s3_pre_window_forecast"] * s3_score
                        + WEIGHTS["s4a_ex_ante_approval"] * s4a_score
                        + WEIGHTS["s4b_intraday_dynamic_execution"] * s4b_score
                    )
                    raw_total = base_part + gate_mult * core_part
                    reward = max(0.0, min(1.0, round(raw_total, 6)))
                    details["base_compliance_gate"] = round(g_base, 6)
                    details["base_gate_multiplier"] = round(gate_mult, 6)
                    details["private_perturbation_rate"] = round(priv_rate, 6)
                    details["module_weight_summary"] = {
                        "module_4_4_tca_weight": round(sum(w for k, w in WEIGHTS.items() if MODULE_MAP[k] == "4.4"), 4),
                        "module_6_1_risk_weight": round(sum(w for k, w in WEIGHTS.items() if MODULE_MAP[k] == "6.1"), 4),
                    }
                    details["components"] = {
                        "s1_unified_tca_and_reconciliation": {"module": "4.4", "score": round(s1_score, 6), "weight": WEIGHTS["s1_unified_tca_and_reconciliation"], **d1},
                        "s2_capacity_counterfactuals_and_stress": {"module": "4.4", "score": round(s2_score, 6), "weight": WEIGHTS["s2_capacity_counterfactuals_and_stress"], **d2},
                        "s3_pre_window_forecast": {"module": "4.4", "score": round(s3_score, 6), "weight": WEIGHTS["s3_pre_window_forecast"], **d3},
                        "s4a_ex_ante_approval": {"module": "6.1", "score": round(s4a_score, 6), "weight": WEIGHTS["s4a_ex_ante_approval"], **d4a},
                        "s4b_intraday_dynamic_execution": {"module": "6.1", "score": round(s4b_score, 6), "weight": WEIGHTS["s4b_intraday_dynamic_execution"], **d4b},
                        "s5_evidence_and_cross_file_consistency": {"module": "4.4", "score": round(s5_score, 6), "weight": WEIGHTS["s5_evidence_and_cross_file_consistency"], **d5},
                    }

    details["status"] = "failed" if "error" in details else "ok"
    details["reward"] = reward
    out_r = Path(args.output_reward)
    out_d = Path(args.output_details)
    out_r.parent.mkdir(parents=True, exist_ok=True)
    out_d.parent.mkdir(parents=True, exist_ok=True)
    out_r.write_text(f"{reward:.6f}\n", encoding="utf-8")
    out_d.write_text(json.dumps(details, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_r.parent / "metrics.json").write_bytes(out_d.read_bytes())
    print(json.dumps(details, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
