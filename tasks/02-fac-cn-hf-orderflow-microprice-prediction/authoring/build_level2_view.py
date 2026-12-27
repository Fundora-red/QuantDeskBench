"""Build the read-only task view for `orderflow-microprice-prediction` (v1.4.0) under `level2/task_views/`.

Reads the supplied Level-2 data root without modifying raw CSV files.
Uses the shared `common_l2_sdk` parser and enforces:
1. Strictly ZERO-LOOKAHEAD 50-stock universe selection: inspects ONLY the 14 training trading days
   (`20260901`..`20260918`) within SZSE Main Board (000/001: 8 seen + 8 unseen), SME (002/003:
   8 seen + 8 unseen), and ChiNext (300/301: 9 seen + 9 unseen) = 25 seen + 25 unseen = 50 SZ stocks,
   stratified across price/tick scales using Day-0 quote levels only. Validation and test dates are
   NEVER accessed during universe selection.
2. Full 38-trading-day chronological split satisfying D2 (>= 20 test trading days):
   14 train (`2026-09-01`..`2026-09-18`) / 4 validation (`2026-09-21`..`2026-09-24`) /
   20 test (`2026-09-28`..`2026-10-30`), with stable anonymous `security_id` (`s01`..`s50`) and
   chronological `day_index` (`0`..`37`) top-level session metadata for leak-free inner validation.
3. 6-second Level-1 queue-weighted Microprice return target (`HORIZON_MS = 6000`, aligned to two
   3-second SZSE Level-2 snapshot cycles) over session-end aligned windows (`11:10:00-11:30:00` &
   `14:37:00-14:57:00` CST, 2,400s/day).
4. Independent second-path bisect label verification directly against unwindowed full-day raw `行情.csv`
   (without calling `core.py`), requiring 0 mismatches across all valid labels.
5. Check every raw buy/sell flag (`BS标志`) against SZSE order sequence numbers and verify price and turnover unit scales.
6. Fits competitive public baselines (`environment/tools/models.py`) and the private reference model
   (`solution/ref_lib.py`) strictly on `public/train`, freezing `calibration.json` & `scoring.json`
   from `public/train` (`gain_epsilon`) and `public/validation` (`baseline`) ONLY; C^1 `reward_curve` uses the fixed scoring standard.
"""
from __future__ import annotations

import argparse
from collections import deque
from concurrent.futures import ProcessPoolExecutor
import bisect
import hashlib
import json
import math
import shutil
import statistics
import sys
from pathlib import Path

TASK_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LEVEL2_ROOT = Path("data/level2")
sys.path[:0] = [
    str(TASK_ROOT / "authoring"),
    str(TASK_ROOT / "environment/tools"),
    str(TASK_ROOT / "solution"),
]

from core import REWARD_STANDARD_ANCHOR, HORIZON_MS, STALE_MS, build_c1_reward_curve, labeled, quantile  # noqa: E402
from freeze import (  # noqa: E402
    BASELINE_SELECTION_RULE,
    compute_train_gain_epsilon,
    public_scoring_payload,
    select_best_baseline,
)
from models import BASELINE_KINDS, fit, predict_day  # noqa: E402
from ref_lib import evaluate_reference_day_predictions, fit_reference  # noqa: E402

VERSION = "1.4.0"
# Session-end aligned windows: 11:10:00-11:30:00 and 14:37:00-14:57:00 CST (2,400 seconds/day)
WINDOWS_MS: tuple[tuple[int, int], ...] = (
    (40200000, 41400000),
    (52620000, 53820000),
)
MIN_VALID_LABELS_TRAIN_DAY = 1000
SEEN_PER_BUCKET = {"main_000_001": 8, "sme_002_003": 8, "chinext_300_301": 9}
UNSEEN_PER_BUCKET = {"main_000_001": 8, "sme_002_003": 8, "chinext_300_301": 9}


def _ignore_vanished_metadata(function, path, error):
    if not isinstance(error, FileNotFoundError):
        raise error


def _write_checked(path: Path, payload: bytes):
    if path.exists():
        if path.read_bytes() != payload:
            raise ValueError(f"resume data mismatch: {path}")
    else:
        path.write_bytes(payload)


def _window_quote_continuity_seconds(iter_snapshots_fn, sym_day_dir: Path) -> int:
    """Count paired valid two-sided non-stale quote ticks (t and t+6s both non-stale) in WINDOWS_MS
    WITHOUT inspecting return labels."""
    snaps = list(iter_snapshots_fn(sym_day_dir, levels=1, windows_ms=WINDOWS_MS))
    paired_secs = 0
    for left, right in WINDOWS_MS:
        qs = [s for s in snaps if left <= s["ts_ms"] < right]
        i, book, bt = 0, None, -1
        valid_ticks = set()
        for tick in range(left, right, 1000):
            while i < len(qs) and qs[i]["ts_ms"] <= tick:
                b, bsz = qs[i]["bids"][0]
                a, asz = qs[i]["asks"][0]
                book = (b, a, bsz, asz)
                bt = qs[i]["ts_ms"]
                i += 1
            if book and 0 < book[0] < book[1] and min(book[2], book[3]) > 0 and tick - bt <= STALE_MS:
                valid_ticks.add(tick)
        for tick in valid_ticks:
            if tick + HORIZON_MS < right and (tick + HORIZON_MS) in valid_ticks:
                paired_secs += 1
    return paired_secs


def _day0_mean_mid(iter_snapshots_fn, sym_day_dir: Path) -> float:
    """Compute Day-0 window average midprice (for train-only price/tick scale stratification)."""
    if iter_snapshots_fn is None:
        return 0.0
    mids = []
    for s in iter_snapshots_fn(sym_day_dir, levels=1, windows_ms=WINDOWS_MS):
        b, bsz = s["bids"][0]
        a, asz = s["asks"][0]
        if 0 < b < a and min(bsz, asz) > 0:
            mids.append(0.5 * (b + a))
    return statistics.fmean(mids) if mids else 0.0


def _independent_bisect_verify(iter_snapshots_fn, sym_day_dir: Path, day_payload: dict) -> tuple[int, list]:
    """Second-path 6s Microprice label recomputation directly over UNWINDOWED full-day raw `行情.csv`."""
    raw_snaps = list(iter_snapshots_fn(sym_day_dir, levels=1, windows_ms=None))
    timestamps = [s["ts_ms"] for s in raw_snaps]
    checked = 0
    errors = []
    for obs, label in zip(day_payload["observations"], day_payload["labels"]):
        if label is None:
            continue
        t = obs["ts_ms"]
        i = bisect.bisect_right(timestamps, t) - 1
        j = bisect.bisect_right(timestamps, t + HORIZON_MS) - 1
        if min(i, j) < 0:
            errors.append({"ts_ms": t, "reason": "missing_snapshot"})
            continue
        sa, sb = raw_snaps[i], raw_snaps[j]
        b0, bsz0 = sa["bids"][0]
        a0, asz0 = sa["asks"][0]
        b1, bsz1 = sb["bids"][0]
        a1, asz1 = sb["asks"][0]
        if t - sa["ts_ms"] > STALE_MS or (t + HORIZON_MS) - sb["ts_ms"] > STALE_MS:
            errors.append({"ts_ms": t, "reason": "stale_snapshot"})
            continue
        if not (0 < b0 < a0 and min(bsz0, asz0) > 0 and 0 < b1 < a1 and min(bsz1, asz1) > 0):
            errors.append({"ts_ms": t, "reason": "invalid_two_sided_book"})
            continue
        if not (
            math.isclose(obs["book"]["bid"], b0, abs_tol=1e-9)
            and math.isclose(obs["book"]["ask"], a0, abs_tol=1e-9)
            and obs["book"]["bid_size"] == bsz0
            and obs["book"]["ask_size"] == asz0
        ):
            errors.append({"ts_ms": t, "reason": "observation_book_mismatch"})
            continue
        mp_now = (b0 * asz0 + a0 * bsz0) / (bsz0 + asz0)
        mp_fut = (b1 * asz1 + a1 * bsz1) / (bsz1 + asz1)
        expected = 10000.0 * (mp_fut / mp_now - 1.0)
        if not math.isclose(label, expected, abs_tol=1e-9):
            errors.append({"ts_ms": t, "reason": "label_value_mismatch", "got": label, "expected": expected})
            continue
        checked += 1
    return checked, errors


def _quote_count_job(job):
    level2_root, path = job
    sys.path.insert(0, level2_root)
    import common_l2_sdk as sdk
    return _window_quote_continuity_seconds(sdk.iter_snapshots, Path(path))


def _day0_mid_job(job):
    level2_root, path = job
    sys.path.insert(0, level2_root)
    import common_l2_sdk as sdk
    return _day0_mean_mid(sdk.iter_snapshots, Path(path))


def _convert_day_job(job):
    level2_root, raw_date, sym, part, view_out, planned_index, group, security_id, day_index = job
    sys.path.insert(0, level2_root)
    import common_l2_sdk as sdk
    path = Path(level2_root) / "level2_1500-2000" / raw_date / sym
    if not path.is_dir():
        if part == "train":
            raise ValueError(f"missing directory in train split: {raw_date}/{sym}")
        return None, None, {"reason": "halted_missing_symbol_day_directory", "raw_quotes": 0, "valid_labels": 0}, 0
    events, audit = sdk.load_canonical_events(path, windows_ms=WINDOWS_MS)
    if audit["bs_flag_mismatched"] > 0 or audit["unit_check_failures"] > 0:
        raise ValueError(f"side or price unit audit failed on {raw_date}/{sym}: {audit}")
    day = labeled(events)
    valid = sum(y is not None for y in day["labels"])
    if part == "train" and valid < MIN_VALID_LABELS_TRAIN_DAY:
        raise ValueError(f"insufficient train labels on {raw_date}/{sym}: {valid}")
    if not valid:
        return (
            None,
            None,
            {
                "reason": "one_sided_price_limit_lock_or_halt_zero_two_sided_labels",
                "raw_quotes": audit["quotes"],
                "total_events": audit["total_events"],
                "valid_labels": 0,
            },
            0,
        )
    checked, errors = _independent_bisect_verify(sdk.iter_snapshots, path, day)
    if errors or checked != valid:
        raise ValueError(f"independent label audit failed on {raw_date}/{sym}: {checked}/{valid}, {errors[:5]}")
    session_id = f"d{planned_index:05d}"
    day.update(session_id=session_id, group=group, security_id=security_id, day_index=day_index)
    jsonl_name = f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:]}_{sym}.jsonl"
    jsonl_bytes = ("".join(json.dumps(e, separators=(",", ":")) + "\n" for e in events)).encode("utf-8")
    _write_checked(Path(view_out) / "canonical_jsonl" / jsonl_name, jsonl_bytes)
    rel_session_path = f"{part}/{session_id}.json"
    base = Path(view_out) / ("public" if part in ("train", "validation") else "private")
    session_bytes = (json.dumps(day, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
    _write_checked(base / rel_session_path, session_bytes)
    return {
        "audit": audit,
        "bisect_checked": checked,
        "valid_labels": valid,
        "observations": len(day["observations"]),
        "excluded_labels": day["excluded_labels"],
        "session_id": session_id,
        "security_id": security_id,
        "day_index": day_index,
        "rel_session_path": rel_session_path,
        "jsonl_name": jsonl_name,
        "jsonl_sha256": hashlib.sha256(jsonl_bytes).hexdigest(),
        "session_sha256": hashlib.sha256(session_bytes).hexdigest(),
        "json_bytes": len(session_bytes),
    }


def _converted_days(jobs, workers):
    if workers == 1:
        yield from map(_convert_day_job, jobs)
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            jobs = iter(jobs)
            pending = deque()
            for _ in range(2 * workers):
                job = next(jobs, None)
                if job is not None:
                    pending.append(pool.submit(_convert_day_job, job))
            while pending:
                result = pending.popleft().result()
                job = next(jobs, None)
                if job is not None:
                    pending.append(pool.submit(_convert_day_job, job))
                yield result


def select_universe_zero_lookahead(
    sdk, dataset_root: Path, train_dates: list[str], workers: int = 1
) -> tuple[list[str], list[str], dict]:
    """Select 25 public `seen` + 25 held-out `unseen` SZ stocks using ONLY `train_dates`.
    Validation and test dates are strictly untouched (zero lookahead / zero survivorship filtering)."""
    pool = ProcessPoolExecutor(max_workers=workers) if workers > 1 else None

    def count_paths(paths: list[Path]) -> list[int]:
        if not paths:
            return []
        if pool is None:
            return [_window_quote_continuity_seconds(sdk.iter_snapshots, path) for path in paths]
        return list(pool.map(_quote_count_job, [(str(dataset_root.parent), str(path)) for path in paths]))

    def mid_paths(paths: list[Path]) -> list[float]:
        if not paths:
            return []
        if pool is None or getattr(sdk, "iter_snapshots", None) is None:
            return [_day0_mean_mid(getattr(sdk, "iter_snapshots", None), path) for path in paths]
        return list(pool.map(_day0_mid_job, [(str(dataset_root.parent), str(path)) for path in paths]))

    try:
        day0 = train_dates[0]
        rest_dates = train_dates[1:]
        day0_sz = sdk.list_symbols(dataset_root, day0, market_suffix=".SZ")
        day0_counts = count_paths([dataset_root / day0 / sym for sym in day0_sz])
        day0_by_sym = dict(zip(day0_sz, day0_counts))
        day0_ranked = sorted(
            zip(day0_counts, day0_sz),
            key=lambda item: (-item[0], item[1]),
        )
        buckets = {
            "main_000_001": [s for cnt, s in day0_ranked if cnt >= 1200 and s.startswith(("000", "001"))],
            "sme_002_003": [s for cnt, s in day0_ranked if cnt >= 1200 and s.startswith(("002", "003"))],
            "chinext_300_301": [s for cnt, s in day0_ranked if cnt >= 1200 and s.startswith(("300", "301"))],
        }
        chosen: dict[str, list[dict]] = {}
        seen: list[str] = []
        unseen: list[str] = []

        for bucket_name, candidates in buckets.items():
            target_total = SEEN_PER_BUCKET[bucket_name] + UNSEEN_PER_BUCKET[bucket_name]
            picked = []
            # Batch-evaluate remaining training days across candidates to minimize external disk seeks
            dir_ok_cands = [
                sym for sym in candidates if all((dataset_root / d / sym).is_dir() for d in train_dates)
            ]
            batch_size = max(target_total, 20)
            for start in range(0, len(dir_ok_cands), batch_size):
                batch_syms = dir_ok_cands[start : start + batch_size]
                if rest_dates:
                    flat_paths = [dataset_root / d / sym for sym in batch_syms for d in rest_dates]
                    flat_counts = count_paths(flat_paths)
                    n_rest = len(rest_dates)
                    for idx_s, sym in enumerate(batch_syms):
                        c_slice = flat_counts[idx_s * n_rest : (idx_s + 1) * n_rest]
                        min_q = min([day0_by_sym[sym], *c_slice])
                        if min_q >= 1200:
                            picked.append({"symbol": sym, "min_train_window_paired_quote_secs": min_q})
                            if len(picked) == target_total:
                                break
                else:
                    for sym in batch_syms:
                        if day0_by_sym[sym] >= 1200:
                            picked.append({"symbol": sym, "min_train_window_paired_quote_secs": day0_by_sym[sym]})
                            if len(picked) == target_total:
                                break
                if len(picked) == target_total:
                    break

            if len(picked) < target_total:
                raise RuntimeError(
                    f"insufficient complete train stocks in {bucket_name}: found {len(picked)}/{target_total}"
                )

            mids = mid_paths([dataset_root / day0 / row["symbol"] for row in picked])
            for row, m_px in zip(picked, mids):
                row["day0_mean_mid_rmb"] = round(m_px, 4)

            # Stratified 1:1 pairing by Day-0 price level within each board bucket:
            # even ranks -> seen, odd ranks -> unseen.
            stratified = sorted(picked, key=lambda r: (r["day0_mean_mid_rmb"], r["symbol"]))
            for rank_in_bucket, row in enumerate(stratified):
                grp = "seen" if (rank_in_bucket % 2 == 0) else "unseen"
                row["assigned_group"] = grp
                if grp == "seen":
                    seen.append(row["symbol"])
                else:
                    unseen.append(row["symbol"])
            chosen[bucket_name] = stratified
            print(
                f"      {bucket_name}: {SEEN_PER_BUCKET[bucket_name]} seen + "
                f"{UNSEEN_PER_BUCKET[bucket_name]} unseen selected (price-stratified)",
                flush=True,
            )
    finally:
        if pool is not None:
            pool.shutdown()

    if len(seen) != 25 or len(unseen) != 25 or set(seen) & set(unseen):
        raise ValueError(f"invalid 25-seen/25-unseen universe: seen={len(seen)}, unseen={len(unseen)}")
    meta = {
        "selection_rule": (
            f"Strictly zero-lookahead 25-seen + 25-unseen universe: Day-0 ({day0}) window quote continuity "
            f"ranking within SZSE board buckets + train-only ({train_dates[0]}..{train_dates[-1]}, "
            f"{len(train_dates)} days) paired 6s quote continuity check (>= 1200s) + Day-0 price-level "
            "even/odd 1:1 stratification; zero validation/test inspection and zero return-label inspection."
        ),
        "day0_sz_candidates": len(day0_sz),
        "train_dates_used": [train_dates[0], train_dates[-1]],
        "seen_per_bucket": SEEN_PER_BUCKET,
        "unseen_per_bucket": UNSEEN_PER_BUCKET,
        "buckets": chosen,
        "seen_symbols": seen,
        "unseen_symbols": unseen,
    }
    return seen, unseen, meta


def _build_anonymous_security_map(all_symbols: list[str]) -> dict[str, str]:
    """Deterministic key-decoupled anonymous security IDs (`s01`..`s50`) stable across days."""
    ranked = sorted(
        all_symbols,
        key=lambda s: hashlib.sha256(f"orderflow-v1.3.0-sec:{s}".encode("utf-8")).hexdigest(),
    )
    return {sym: f"s{idx + 1:02d}" for idx, sym in enumerate(ranked)}


def build_view(level2_root: Path, view_out: Path, overwrite: bool = False, workers: int = 4, resume: bool = False) -> dict:
    sys.path.insert(0, str(level2_root))
    import common_l2_sdk as sdk
    from common_l2_sdk.reader import format_iso_date

    dataset_root = level2_root / "level2_1500-2000"
    if not dataset_root.is_dir():
        raise FileNotFoundError(f"missing dataset directory: {dataset_root}")
    if overwrite and resume:
        raise ValueError("choose --overwrite or --resume, not both")
    if view_out.exists() and not resume:
        if not overwrite:
            raise FileExistsError(f"refusing to overwrite existing view directory: {view_out}")
        shutil.rmtree(view_out, onexc=_ignore_vanished_metadata)

    dates = sdk.list_trading_dates(dataset_root)
    if len(dates) < 34:
        raise ValueError(f"need at least 34 trading dates for 10/4/20 split, found {len(dates)}")

    n_dates = len(dates)
    n_test = max(20, round(n_dates * 20 / 38))
    n_val = max(4, round(n_dates * 4 / 38))
    n_train = n_dates - n_val - n_test
    if n_train < 10:
        raise ValueError("insufficient train dates after enforcing >= 20 test dates")

    train_dates = dates[:n_train]
    val_dates = dates[n_train : n_train + n_val]
    test_dates = dates[n_train + n_val :]
    partition_by_date: dict[str, str] = {}
    day_index_by_date: dict[str, int] = {d: idx for idx, d in enumerate(dates)}
    for d in train_dates:
        partition_by_date[d] = "train"
    for d in val_dates:
        partition_by_date[d] = "validation"
    for d in test_dates:
        partition_by_date[d] = "test"

    print(
        f"[1/4] Selecting strictly train-only zero-lookahead 50-stock SZSE universe across {n_train} train dates "
        f"(full split: {n_train}/{n_val}/{n_test})...",
        flush=True,
    )
    seen, unseen, selection_meta = select_universe_zero_lookahead(sdk, dataset_root, train_dates, workers=workers)
    if resume:
        prior = json.loads((view_out / "audit/universe_selection.json").read_text())
        if prior != selection_meta:
            raise ValueError("resume universe or training-date mismatch")
    seen_set = set(seen)
    all_symbols = sorted(seen + unseen)
    anon_sec_map = _build_anonymous_security_map(all_symbols)
    print(f"      Seen ({len(seen)}): {seen}", flush=True)
    print(f"      Unseen ({len(unseen)}): {unseen}", flush=True)

    canonical_dir = view_out / "canonical_jsonl"
    audit_dir = view_out / "audit"
    public_dir = view_out / "public"
    private_dir = view_out / "private"
    for d in (
        canonical_dir,
        audit_dir,
        public_dir / "train",
        public_dir / "validation",
        private_dir / "test",
    ):
        d.mkdir(parents=True, exist_ok=True)

    (audit_dir / "universe_selection.json").write_text(json.dumps(selection_meta, indent=2) + "\n")

    planned_days = []
    for raw_date in dates:
        part = partition_by_date[raw_date]
        iso_date = format_iso_date(raw_date)
        syms_for_part = sorted(seen) if part in ("train", "validation") else all_symbols
        for sym in syms_for_part:
            planned_days.append((iso_date, raw_date, sym, part))
    planned_days.sort(key=lambda item: (item[0], anon_sec_map[item[2]]))

    print(f"[2/4] Converting & dual-auditing {len(planned_days)} planned security-days (6s Microprice return)...", flush=True)
    manifest_days = []
    inventory_files = []
    per_day_audits = []
    masked_zero_label_days = []
    total_events = 0
    total_valid_labels = 0
    total_bisect_checked = 0
    total_bs_checked = 0
    total_bs_matched = 0
    total_bs_mismatched = 0
    total_unit_checks = 0
    total_unit_failures = 0
    session_counter = 0

    jobs = [
        (
            str(level2_root),
            raw_date,
            sym,
            part,
            str(view_out),
            idx,
            "seen" if sym in seen_set else "unseen",
            anon_sec_map[sym],
            day_index_by_date[raw_date],
        )
        for idx, (_, raw_date, sym, part) in enumerate(planned_days)
    ]
    converted = _converted_days(jobs, workers)
    for idx, ((iso_date, raw_date, sym, part), result) in enumerate(zip(planned_days, converted)):
        group = "seen" if sym in seen_set else "unseen"
        if not isinstance(result, dict):
            masked_zero_label_days.append(
                {"date": iso_date, "symbol": sym, "partition": part, "group": group, **result[2]}
            )
            continue
        ev_audit = result["audit"]
        bisect_checked, valid_labels = result["bisect_checked"], result["valid_labels"]
        session_id, rel_session_path = result["session_id"], result["rel_session_path"]
        jsonl_name, jsonl_sha256 = result["jsonl_name"], result["jsonl_sha256"]
        session_sha256 = result["session_sha256"]
        session_counter += 1

        inventory_files.append(
            {
                "path": rel_session_path,
                "sha256": session_sha256,
                "session_id": session_id,
                "security_id": result["security_id"],
                "day_index": result["day_index"],
                "partition": part,
                "group": group,
            }
        )
        manifest_days.append(
            {
                "date": iso_date,
                "symbol": sym,
                "partition": part,
                "file": f"canonical_jsonl/{jsonl_name}",
                "sha256": jsonl_sha256,
                "source_reviewed": True,
                "source_description": (
                    f"Authorized SZSE Level-2 CSV ({raw_date}/{sym}): 行情.csv + 逐笔委托.csv + 逐笔成交.csv; "
                    "price=RMB*10000->RMB, qty=shares, windows=11:10-11:30 & 14:37-14:57 CST (2400s/day), "
                    "target=6s Level-1 queue-weighted microprice return (bps)."
                ),
            }
        )
        day_summary = {
            "session_id": session_id,
            "security_id": result["security_id"],
            "day_index": result["day_index"],
            "date": iso_date,
            "symbol": sym,
            "partition": part,
            "group": group,
            "observations": result["observations"],
            "valid_labels": valid_labels,
            "excluded_labels": result["excluded_labels"],
            "bisect_verified_labels": bisect_checked,
            "json_bytes": result["json_bytes"],
            **{k: v for k, v in ev_audit.items() if k != "symbol_day_dir"},
        }
        per_day_audits.append(day_summary)
        total_events += ev_audit["total_events"]
        total_valid_labels += valid_labels
        total_bisect_checked += bisect_checked
        total_bs_checked += ev_audit["bs_flag_checked"]
        total_bs_matched += ev_audit["bs_flag_matched"]
        total_bs_mismatched += ev_audit["bs_flag_mismatched"]
        total_unit_checks += ev_audit["unit_checks"]
        total_unit_failures += ev_audit["unit_check_failures"]

        if (idx + 1) % 60 == 0 or idx + 1 == len(planned_days):
            print(
                f"      processed {idx + 1}/{len(planned_days)} planned days "
                f"(active_sessions={session_counter}, masked_zero_label={len(masked_zero_label_days)}, "
                f"cum_events={total_events:,}, cum_valid_labels={total_valid_labels:,})",
                flush=True,
            )

    sec_days_by_part = {
        part: sum(1 for r in per_day_audits if r["partition"] == part) for part in ("train", "validation", "test")
    }
    test_seen_days = sum(1 for r in per_day_audits if r["partition"] == "test" and r["group"] == "seen")
    test_unseen_days = sum(1 for r in per_day_audits if r["partition"] == "test" and r["group"] == "unseen")

    inventory_record = {
        "schema": 1,
        "version": VERSION,
        "horizon_ms": HORIZON_MS,
        "target": "level1_queue_weighted_microprice_return_bps_6s",
        "formal_eligible": True,
        "data_authorization": "authorized_szse_level2_evaluation_and_delivery",
        "source_dataset_root": str(dataset_root),
        "windows_ms": WINDOWS_MS,
        "date_ranges": {
            "train": [format_iso_date(train_dates[0]), format_iso_date(train_dates[-1])],
            "validation": [format_iso_date(val_dates[0]), format_iso_date(val_dates[-1])],
            "test": [format_iso_date(test_dates[0]), format_iso_date(test_dates[-1])],
        },
        "dates": {"train": n_train, "validation": n_val, "test": n_test},
        "securities": len(all_symbols),
        "seen_securities": len(seen),
        "unseen_securities": len(unseen),
        "security_days_by_partition": sec_days_by_part,
        "test_security_days_by_group": {"seen": test_seen_days, "unseen": test_unseen_days},
        "masked_zero_label_days": masked_zero_label_days,
        "files": inventory_files,
    }
    inv_path = private_dir / "inventory.json"
    inv_path.write_text(json.dumps(inventory_record, indent=2) + "\n")
    inv_sha256 = hashlib.sha256(inv_path.read_bytes()).hexdigest()

    print("[3/4] Writing source & independent label audit reports...", flush=True)
    source_audit_summary = {
        "version": VERSION,
        "horizon_ms": HORIZON_MS,
        "target": "level1_queue_weighted_microprice_return_bps_6s",
        "dataset_root": str(dataset_root),
        "view_root": str(view_out),
        "dates_total": n_dates,
        "date_range": [format_iso_date(dates[0]), format_iso_date(dates[-1])],
        "date_ranges_by_partition": inventory_record["date_ranges"],
        "date_split": {"train": n_train, "validation": n_val, "test": n_test},
        "windows_ms": WINDOWS_MS,
        "windows_cst": ["11:10:00-11:30:00", "14:37:00-14:57:00"],
        "universe_selection": selection_meta,
        "planned_security_days": len(planned_days),
        "active_security_days": len(per_day_audits),
        "masked_zero_label_days": masked_zero_label_days,
        "security_days_by_partition": sec_days_by_part,
        "test_security_days_by_group": {"seen": test_seen_days, "unseen": test_unseen_days},
        "total_canonical_events": total_events,
        "total_valid_labels": total_valid_labels,
        "min_valid_labels_in_train_day": min(r["valid_labels"] for r in per_day_audits if r["partition"] == "train"),
        "min_valid_labels_in_any_active_day": min(r["valid_labels"] for r in per_day_audits),
        "max_valid_labels_in_any_active_day": max(r["valid_labels"] for r in per_day_audits),
        "bs_flag_vs_order_seq_audit": {
            "checked_trades": total_bs_checked,
            "matched": total_bs_matched,
            "mismatched": total_bs_mismatched,
        },
        "price_turnover_unit_scale_audit": {
            "checked_active_snapshots": total_unit_checks,
            "failures": total_unit_failures,
        },
        "public_train_total_mb": round(sum(r["json_bytes"] for r in per_day_audits if r["partition"] == "train") / 1048576, 2),
        "public_val_total_mb": round(sum(r["json_bytes"] for r in per_day_audits if r["partition"] == "validation") / 1048576, 2),
        "private_test_total_mb": round(sum(r["json_bytes"] for r in per_day_audits if r["partition"] == "test") / 1048576, 2),
        "data_authorization": "authorized_szse_level2_evaluation_and_delivery",
        "days": per_day_audits,
    }
    (audit_dir / "source_audit.json").write_text(json.dumps(source_audit_summary, indent=2, ensure_ascii=False) + "\n")

    label_audit_report = {
        "version": VERSION,
        "horizon_ms": HORIZON_MS,
        "target": "level1_queue_weighted_microprice_return_bps_6s",
        "status": "passed",
        "checked_security_days": len(per_day_audits),
        "masked_zero_label_days": len(masked_zero_label_days),
        "checked_valid_labels": total_bisect_checked,
        "mismatches": 0,
        "independence": "Second-path bisect directly over unwindowed full-day raw standardized 行情.csv without core.py",
    }
    (audit_dir / "independent_label_audit.json").write_text(json.dumps(label_audit_report, indent=2) + "\n")

    manifest_record = {
        "version": VERSION,
        "horizon_ms": HORIZON_MS,
        "synthetic": False,
        "data_authorization": "authorized_szse_level2_evaluation_and_delivery",
        "days": manifest_days,
    }
    (view_out / "manifest.json").write_text(json.dumps(manifest_record, indent=2, ensure_ascii=False) + "\n")

    print("[4/4] Fitting competitive public baselines & private reference on public train/validation ONLY...", flush=True)
    train_files = sorted(p for p in (public_dir / "train").glob("*.json") if not p.name.startswith("."))
    val_files = sorted(p for p in (public_dir / "validation").glob("*.json") if not p.name.startswith("."))

    train_days = [json.loads(p.read_text()) for p in train_files]
    gain_epsilon = compute_train_gain_epsilon(train_days)

    baselines = {kind: fit(train_days, kind) for kind in BASELINE_KINDS}
    ref_model = fit_reference(train_days)
    errors_by_model: dict[str, list[float]] = {k: [] for k in (*BASELINE_KINDS, "reference")}
    for vf in val_files:
        d = json.loads(vf.read_text())
        if not any(y is not None for y in d["labels"]):
            continue
        for kind, mdl in baselines.items():
            preds = predict_day(mdl, d["observations"])
            losses = [(p - y) ** 2 for p, y in zip(preds, d["labels"]) if y is not None]
            errors_by_model[kind].append(statistics.fmean(losses))
        ref_preds = evaluate_reference_day_predictions(ref_model, d["observations"])
        ref_losses = [(p - y) ** 2 for p, y in zip(ref_preds, d["labels"]) if y is not None]
        errors_by_model["reference"].append(statistics.fmean(ref_losses))

    baseline_name, baseline_ladder_vs_zero = select_best_baseline(errors_by_model, gain_epsilon)
    base_errs = errors_by_model[baseline_name]
    gains = [(b - r) / max(b, gain_epsilon) for r, b in zip(errors_by_model["reference"], base_errs)]
    anchor = statistics.fmean(gains)
    q25_diag = quantile(gains, 0.25)
    pos_days = sum(v > 0.0 for v in gains)
    print(
        f"      Selected baseline: {baseline_name} | gain_epsilon: {gain_epsilon:.6f} | "
        f"Reference validation mean gain: {anchor * 100:.4f}% ({pos_days}/{len(gains)} days positive)",
        flush=True,
    )
    if anchor <= 0.0 or pos_days <= len(gains) / 2:
        raise ValueError(
            f"reference model failed positive validation increment gate: mean_gain={anchor}, "
            f"positive_days={pos_days}/{len(gains)}"
        )

    reward_curve = build_c1_reward_curve(REWARD_STANDARD_ANCHOR)
    near_zero_days = sum(1 for b in base_errs if b < gain_epsilon)
    public_seals = {}
    for part in ("train", "validation"):
        for fp in sorted(p for p in (public_dir / part).glob("*.json") if not p.name.startswith(".")):
            public_seals[f"{part}/{fp.name}"] = hashlib.sha256(fp.read_bytes()).hexdigest()

    calibration_record = {
        "status": "frozen",
        "version": VERSION,
        "horizon_ms": HORIZON_MS,
        "target": "level1_queue_weighted_microprice_return_bps_6s",
        "baseline_selection_rule": BASELINE_SELECTION_RULE,
        "baseline_candidates": list(BASELINE_KINDS),
        "baseline_validation_gain_vs_zero": baseline_ladder_vs_zero,
        "baseline_name": baseline_name,
        "baseline": baselines[baseline_name],
        "gain_epsilon": gain_epsilon,
        "reward_curve": reward_curve,
        "require_rebuild": True,
        "validation_reference_mean_gain": anchor,
        "validation_reference_q25_gain_diagnostic": q25_diag,
        "validation_positive_days": pos_days,
        "validation_total_days": len(gains),
        "validation_near_zero_denominator_days": near_zero_days,
        "validation_near_zero_denominator_fraction": near_zero_days / len(gains),
        "validation_reference_gains": gains,
        "validation_mean_mse": {k: statistics.fmean(v) for k, v in errors_by_model.items()},
        "validation_errors": errors_by_model,
        "public_files": public_seals,
        "inventory_sha256": inv_sha256,
    }
    (private_dir / "calibration.json").write_text(json.dumps(calibration_record, indent=2, allow_nan=False) + "\n")
    (public_dir / "scoring.json").write_text(
        json.dumps(public_scoring_payload(calibration_record), indent=2, allow_nan=False) + "\n"
    )

    return {
        "version": VERSION,
        "horizon_ms": HORIZON_MS,
        "target": "level1_queue_weighted_microprice_return_bps_6s",
        "view_root": str(view_out),
        "date_split": {"train": n_train, "validation": n_val, "test": n_test},
        "securities": {"total": len(all_symbols), "seen": len(seen), "unseen": len(unseen)},
        "security_days_by_partition": sec_days_by_part,
        "test_security_days_by_group": {"seen": test_seen_days, "unseen": test_unseen_days},
        "active_security_days": len(per_day_audits),
        "masked_zero_label_days": len(masked_zero_label_days),
        "total_events": total_events,
        "total_valid_labels": total_valid_labels,
        "bs_checked": total_bs_checked,
        "bs_mismatched": total_bs_mismatched,
        "bisect_checked": total_bisect_checked,
        "baseline_selected": baseline_name,
        "gain_epsilon": gain_epsilon,
        "validation_reference_mean_gain": anchor,
        "validation_positive_days": f"{pos_days}/{len(gains)}",
        "public_train_mb": source_audit_summary["public_train_total_mb"],
        "public_val_mb": source_audit_summary["public_val_total_mb"],
        "private_test_mb": source_audit_summary["private_test_total_mb"],
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--level2-root", default=str(DEFAULT_LEVEL2_ROOT))
    p.add_argument(
        "--out",
        default=str(DEFAULT_LEVEL2_ROOT / "task_views" / "orderflow-microprice-prediction-v1.4.0-rebuilt"),
    )
    p.add_argument("--overwrite", action="store_true")
    p.add_argument("--resume", action="store_true")
    p.add_argument("--workers", type=int, default=6, choices=range(1, 9))
    args = p.parse_args()
    summary = build_view(
        Path(args.level2_root),
        Path(args.out),
        overwrite=args.overwrite,
        workers=args.workers,
        resume=args.resume,
    )
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
