"""Shared historical replay and line protocol."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import select
import shutil
import tempfile
import time

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

import portfolio
import scoring
from portfolio import EvaluationInvalid, SubmissionFailure

HISTORY_END = 808
REPLY_SECONDS = 1200.0
MAX_REPLY_BYTES = 64 * 1024
MAX_STDERR_BYTES = 16 * 1024
HOLDINGS_SCHEMA = pa.schema([
    ("date", pa.int32()), ("instrument", pa.string()), ("weight", pa.float64()),
    ("amount_pre", pa.float64()), ("amount_post", pa.float64()),
    ("buy_amount", pa.float64()), ("sell_amount", pa.float64()),
    ("adjusted_open_mark", pa.float64()), ("adjusted_next_mark", pa.float64()),
    ("buyable", pa.bool_()), ("sellable", pa.bool_()),
])


def date_files(directory):
    files = {}
    calendar = directory / "calendar.json"
    if calendar.is_file():
        dates = json.loads(calendar.read_text())
        if (not isinstance(dates, list) or not dates
                or any(type(date) is not int or not 0 <= date <= 9999 for date in dates)
                or dates != sorted(set(dates))):
            raise EvaluationInvalid(f"invalid calendar index under {directory}")
        return {date: directory / f"{date:04d}.parquet" for date in dates}
    for path in sorted(directory.glob("*.parquet")):
        if path.name.startswith("._"):
            continue
        if len(path.stem) != 4 or not path.stem.isascii() or not path.stem.isdigit():
            raise EvaluationInvalid(f"invalid daily filename: {path.name}")
        files[int(path.stem)] = path
    if not files:
        raise EvaluationInvalid(f"no daily Parquet files under {directory}")
    return files


def replay_calendar(args):
    hidden = date_files(args.private / "hidden")
    market = date_files(args.private / "market")
    last = max(market)
    end = min(max(hidden), last - 1) if args.end is None else args.end
    dates = [date for date in hidden if args.start <= date <= end]
    if not dates or dates[0] != args.start or (args.end is not None and dates[-1] != args.end):
        raise EvaluationInvalid("replay begin or end is not in the decision calendar")
    market_dates = list(market)
    if dates != [date for date in market_dates if args.start <= date <= end] or dates[-1] >= last:
        raise EvaluationInvalid("decision calendar is not consecutive or has no next market day")
    next_dates = dict(zip(market_dates, market_dates[1:]))
    expected_hash = getattr(args, "calendar_sha256", None)
    if expected_hash is not None:
        calendar = ",".join(map(str, (*dates, next_dates[dates[-1]]))).encode("ascii")
        if hashlib.sha256(calendar).hexdigest() != expected_hash:
            raise EvaluationInvalid("market and decision dates do not match the frozen replay calendar")
    if sum(date >= args.score_start for date in dates) < 2:
        raise EvaluationInvalid("Sharpe needs two or more scored sessions")
    return dates, hidden, market, next_dates


def instruments(table):
    codes = table["instrument"].to_numpy()
    if len(codes) == 0 or any(not isinstance(code, str) or not code for code in codes):
        raise EvaluationInvalid("empty table or invalid instrument column")
    if np.any(codes[1:] <= codes[:-1]):
        raise EvaluationInvalid("duplicate instruments in daily table")
    return codes


@contextmanager
def opening_view(work):
    work.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="c1-replay-", dir=work) as directory:
        root = Path(directory).resolve()
        root.chmod(0o711)
        visible = root / "dates"
        visible.mkdir(mode=0o755)
        staging = root / "staging"
        staging.mkdir(mode=0o700)
        yield visible, staging


def unique_json_object(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate JSON key")
    return result


class SubmissionPolicy:
    def __init__(self, process, launched_at):
        self.process = process
        self.first_deadline = launched_at + REPLY_SECONDS
        os.set_blocking(process.stdin.fileno(), False)

    def __call__(self, path):
        deadline = self.first_deadline or time.monotonic() + REPLY_SECONDS
        self.first_deadline = None
        request = memoryview(os.fsencode(path) + b"\n")
        request_fd = self.process.stdin.fileno()
        while request:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([], [request_fd], [], remaining)[1]:
                raise SubmissionFailure(f"request timed out after {REPLY_SECONDS:g} seconds")
            try:
                request = request[os.write(request_fd, request):]
            except BlockingIOError:
                continue
            except BrokenPipeError as error:
                raise SubmissionFailure("submission closed its request stream") from error

        reply = bytearray()
        reply_fd = self.process.stdout.fileno()
        while b"\n" not in reply:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([reply_fd], [], [], remaining)[0]:
                raise SubmissionFailure(f"reply timed out after {REPLY_SECONDS:g} seconds")
            chunk = os.read(reply_fd, MAX_REPLY_BYTES + 1 - len(reply))
            if not chunk:
                raise SubmissionFailure("submission exited without a complete JSON line")
            reply.extend(chunk)
            if len(reply) > MAX_REPLY_BYTES:
                raise SubmissionFailure("JSON response exceeds 64 KiB")
        if reply.count(b"\n") != 1 or not reply.endswith(b"\n"):
            raise SubmissionFailure("expected one JSON line per decision")
        try:
            return json.loads(reply.decode("utf-8"), object_pairs_hook=unique_json_object)
        except (ValueError, RecursionError) as error:
            raise SubmissionFailure("submission returned a malformed JSON line") from error


def capture_stderr(fd, tail):
    while chunk := os.read(fd, 4096):
        tail.extend(chunk)
        del tail[:-MAX_STDERR_BYTES]




class MarketDay:
    def __init__(self, path):
        source = pq.ParquetFile(path)
        optional = {"limitup", "limitdown", "can_trade"}
        present = optional.intersection(source.schema_arrow.names)
        if present and present != optional:
            raise EvaluationInvalid(f"{path.stem}: incomplete execution fields")
        self.limit_fields = bool(present)
        self.execution_scope = (
            (source.schema_arrow.metadata or {}).get(b"execution_scope", b"opening_limits").decode()
            if present else "opening_prices_only"
        )
        self.table = source.read(columns=["instrument", "open", "adj", *sorted(present)]).sort_by("instrument")
        self.codes = instruments(self.table)

    def align(self, codes, prior_marks):
        idx = np.searchsorted(self.codes, codes).clip(max=len(self.codes) - 1)
        raw_open, adjustment = portfolio.matrix(self.table, ("open", "adj"))[idx].T
        adjusted = raw_open * adjustment
        valid = (self.codes[idx] == codes) & (raw_open > 0) & (adjustment > 0) & np.isfinite(adjusted)
        marks = np.where(valid, adjusted, prior_marks)
        buys, sells = valid.copy(), valid.copy()
        if self.limit_fields:
            ceiling, floor, trade = portfolio.matrix(self.table, ("limitup", "limitdown", "can_trade"))[idx].T
            # An explicit zero limit is the sidecar's marker for an uncapped session.
            if not np.isin(trade, [0, 1]).all():
                raise EvaluationInvalid("invalid daily execution trade flag")
            bounded = np.isfinite(ceiling) & np.isfinite(floor) & (floor > 0) & (ceiling >= floor)
            unlimited = (ceiling == 0) & (floor == 0)
            if np.any((trade == 1) & ~(bounded | unlimited)):
                raise EvaluationInvalid("tradable stock has unresolved price limits")
            known = (bounded | unlimited) & (trade == 1)
            buys &= known & ((ceiling == 0) | (raw_open < ceiling - 1e-7))
            sells &= known & ((floor == 0) | (raw_open > floor + 1e-7))
        return marks, buys, sells, valid


def run_replay(args, visible, staging, policy):
    dates, panels, market, next_dates = replay_calendar(args)
    old_codes = np.empty(0, dtype=object)
    old_marks = old_units = np.empty(0)
    old_exposures = np.empty((0, len(portfolio.RISK_EXPOSURES)))
    daily = []
    args.logs.mkdir(parents=True, exist_ok=True)
    holdings = args.logs / "holdings.parquet"
    holdings.unlink(missing_ok=True)
    market_today = MarketDay(market[dates[0]])
    cash_amount = 1.0

    with tempfile.TemporaryDirectory(prefix="c1-holdings-", dir=args.logs) as folder:
        output = Path(folder) / "holdings.parquet"
        with pq.ParquetWriter(output, HOLDINGS_SCHEMA, compression="zstd") as writer:
            for date in dates:
                source = panels[date]
                table = portfolio.normalize_table(pq.read_table(source).sort_by("instrument"))
                if (set(table.column_names) != portfolio.PUBLIC_COLUMNS
                        or not np.all(table["date"].to_numpy() == date)):
                    raise EvaluationInvalid(f"{date}: unexpected decision schema or date")
                codes = instruments(table)
                n = len(codes)
                exposures = portfolio.matrix(table, portfolio.RISK_EXPOSURES)
                size_inputs = portfolio.matrix(table, ("prev_close", "prev_float_a"))
                market_cap = size_inputs.prod(axis=1)
                if (n < 2 or not np.isfinite(exposures).all()
                        or not np.isfinite(market_cap).all() or not np.all(size_inputs > 0)):
                    raise EvaluationInvalid(f"{date}: invalid pool size, exposures or capitalization")

                pending = staging / source.name
                published = visible / source.name
                shutil.copyfile(source, pending)
                pending.chmod(0o444)
                pending.replace(published)
                started = time.monotonic()
                try:
                    directive = policy(published)
                    scores = portfolio.predict(table, directive)
                except SubmissionFailure as error:
                    raise SubmissionFailure(f"{date}: {error}") from error
                decide_seconds = time.monotonic() - started

                out = ~np.isin(old_codes, codes)
                traded_codes = np.r_[codes, old_codes[out]]
                _, old_idx, new_idx = np.intersect1d(old_codes, traded_codes, return_indices=True)
                prior_marks = np.full(len(traded_codes), np.nan)
                prior_marks[new_idx] = old_marks[old_idx]
                marks, buyable, sellable, fresh = market_today.align(traded_codes, prior_marks)
                if not fresh[:n].all():
                    raise EvaluationInvalid(f"{date}: eligible stock missing its current open")
                if not np.isfinite(marks).all():
                    raise EvaluationInvalid(f"{date}: no opening mark for an incumbent")
                pre = np.zeros(len(traded_codes))
                pre[new_idx] = old_units[old_idx] * marks[new_idx]
                v_pre = float(pre.sum() + cash_amount)
                buy_fee, sell_fee = scoring.fee_rates(date)
                solver_diagnostics = []
                try:
                    alloc, cash, buys, sells, cost_rate, limit, slacks = portfolio.optimize(
                        scores, codes, market_cap, exposures, pre / v_pre,
                        buyable[:n], sellable, buy_fee, sell_fee, old_exposures[out],
                        diagnostics=solver_diagnostics,
                    )
                except EvaluationInvalid as error:
                    raise EvaluationInvalid(f"{date}: {error}") from error

                next_date = next_dates[date]
                market_next = MarketDay(market[next_date])
                next_marks, _, _, next_fresh = market_next.align(traded_codes, marks)
                ratios = next_marks / marks
                combo = float(alloc @ ratios + cash)
                portfolio_return = combo - 1
                benchmark_return = float(ratios[:n].mean() - 1)
                risk = alloc @ np.vstack((exposures, old_exposures[out])) / (1 - cost_rate)
                deviations = np.abs(risk - exposures.mean(axis=0))
                holdings_mask = alloc > 0
                old_codes = traded_codes[holdings_mask]
                old_marks = marks[holdings_mask]
                old_units = alloc[holdings_mask] * v_pre / old_marks
                old_exposures = np.vstack((exposures, old_exposures[out]))[holdings_mask]
                cash_amount = cash * v_pre
                buy_amount, sell_amount = float(buys.sum() * v_pre), float(sells.sum() * v_pre)
                ledger = (pre > 0) | holdings_mask
                writer.write_table(pa.Table.from_arrays([
                    np.full(ledger.sum(), date, dtype=np.int32), traded_codes[ledger].tolist(),
                    (alloc[ledger] / (1 - cost_rate)).tolist(), pre[ledger].tolist(),
                    (alloc[ledger] * v_pre).tolist(), (np.r_[buys, np.zeros(out.sum())][ledger] * v_pre).tolist(),
                    (sells[ledger] * v_pre).tolist(), marks[ledger].tolist(), next_marks[ledger].tolist(),
                    np.r_[buyable[:n], np.zeros(out.sum(), dtype=bool)][ledger].tolist(), sellable[ledger].tolist(),
                ], schema=HOLDINGS_SCHEMA))
                daily.append({
                    "date": date, "settlement_date": next_date,
                    "directive_sha256": hashlib.sha256(json.dumps(
                        directive, sort_keys=True, separators=(",", ":"), allow_nan=False,
                    ).encode()).hexdigest(),
                    "portfolio_return": portfolio_return,
                    "benchmark_return": benchmark_return,
                    "excess_return": portfolio_return - benchmark_return,
                    "gross_excess_return": portfolio_return + cost_rate - benchmark_return,
                    "v_pre": v_pre, "v_post": v_pre * (1 - cost_rate), "v_next": v_pre * combo,
                    "cash_post": cash_amount,
                    "buy_amount": buy_amount, "sell_amount": sell_amount,
                    "buy_rate": buy_amount / v_pre, "sell_rate": sell_amount / v_pre,
                    "cost": v_pre * cost_rate, "cost_rate": cost_rate,
                    "forced_sell_rate": float(sells[n:].sum()),
                    "turnover": (buy_amount + sell_amount) / (2 * v_pre),
                    "limit": limit, "initial_build": not pre.any(),
                    "holding_count": int(holdings_mask.sum()), "eligible_count": n,
                    "off_pool_weight": float(alloc[n:].sum() / (1 - cost_rate)),
                    "frozen_holding_weight": float(alloc[~sellable].sum() / (1 - cost_rate)),
                    "stale_next_benchmark_names": int((~next_fresh[:n]).sum()),
                    "stale_next_holding_weight": float(alloc[~next_fresh].sum() / (1 - cost_rate)),
                    "execution_limit_fields": market_today.limit_fields,
                    "execution_scope": market_today.execution_scope,
                    "max_abs_style_deviation": float(deviations[:len(portfolio.STYLES)].max()),
                    "max_abs_industry_deviation": float(deviations[len(portfolio.STYLES):].max()),
                    "allocation_slacks": slacks.tolist(),
                    "solver_retries": solver_diagnostics,
                    "decide_seconds": decide_seconds, "scored": date >= args.score_start,
                })
                market_today = market_next
                if len(daily) % 50 == 0:
                    print(f"replayed {len(daily)}/{len(dates)} sessions through {date}", flush=True)

        scored = [day for day in daily if day["scored"]]
        scopes = sorted({day["execution_scope"] for day in daily})
        result = scoring.summarize(scored)
        result["metrics"].update(
            days_replayed=len(daily), days_scored=len(scored),
            first_scored_date=scored[0]["date"], last_scored_date=scored[-1]["date"],
            max_decide_seconds=max(day["decide_seconds"] for day in daily),
            rule_version=scoring.VERSION, daily=daily,
            execution_scope=scopes[0] if len(scopes) == 1 else "mixed_execution_inputs",
            execution_scopes=scopes,
            solver_retry_count=sum(len(day["solver_retries"]) for day in daily),
        )
        output.replace(holdings)
    return result


def replay(args, policy):
    """Trusted author-side replay through the same numerical pipeline."""
    with opening_view(args.work) as (visible, staging):
        return run_replay(args, visible, staging, policy)
