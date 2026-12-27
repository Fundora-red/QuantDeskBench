#!/usr/bin/env python3
"""Canonical Level-2 A-share parser, field dictionary, and causal stream helpers.

Standard library only. Enforces strict unit conversion, exchange-specific order/cancel
semantics (SZ full order stream with cancels in trades CSV; SH residual order stream
with cancels/status in orders CSV and NUL bytes in trades CSV), and conservative
same-millisecond cross-stream boundaries. The English keys in FIELD_DICTIONARY
map to the original CSV filenames and column headers via raw_filename and raw.
"""
import csv
import os
import gzip
import json
import math
from pathlib import Path

CONTINUOUS_SESSIONS_MS = (
    (9 * 3600 * 1000 + 30 * 60 * 1000, 11 * 3600 * 1000 + 30 * 60 * 1000),  # 09:30:00.000 - 11:30:00.000 (34200000 - 41400000)
    (13 * 3600 * 1000, 14 * 3600 * 1000 + 57 * 60 * 1000),                  # 13:00:00.000 - 14:57:00.000 (46800000 - 53820000)
)
PREOPEN_KEEP_FROM_MS = 9 * 3600 * 1000 + 25 * 60 * 1000  # 09:25:00.000 (opening auction snapshot baseline)
SESSION_END_MAX_MS = 14 * 3600 * 1000 + 57 * 60 * 1000   # 14:57:00.000
QUOTE_MAX_AGE_MS = 3000

FIELD_DICTIONARY = {
    "schema_version": 1,
    "timezone": "Asia/Shanghai",
    "continuous_sessions": [
        {"name": "morning", "start": "09:30:00.000", "end": "11:30:00.000", "start_ms": 34200000, "end_ms": 41400000},
        {"name": "afternoon", "start": "13:00:00.000", "end": "14:57:00.000", "start_ms": 46800000, "end_ms": 53820000},
    ],
    "exchange_semantics": {
        "SZ": {
            "order_stream_type": "SZ_full",
            "description": "Shenzhen publishes full new-order submissions in orders stream (types '0'=limit, '1'=counterparty-best, 'U'=own-best). Order cancellations are published in trades stream with trade_code=='C' (price==0) and non-zero ask_order_id (sell cancel) or bid_order_id (buy cancel).",
            "cancel_location": "trades_csv_code_C",
        },
        "SH": {
            "order_stream_type": "SH_residual",
            "description": "Shanghai publishes residual resting orders ('A'=add) and cancellations ('D'=delete) in orders stream, plus non-order instrument status messages ('S'=status, excluded from order flow). Trades stream contains only executed trades (trade_code is NUL '\\x00' or space).",
            "cancel_location": "orders_csv_type_D",
        },
    },
    "same_millisecond_rule": "Quotes, orders, and trades originate from separate files without a cross-stream global sequence number. Causal cutoff at decision timestamp T includes only records with ts_ms <= T and never infers artificial cross-file ordering within the same millisecond.",
    "streams": {
        "quotes": {
            "raw_filename": "行情.csv",
            "fields": {
                "symbol": {"raw": "证券代码", "type": "string", "example": "000014.SZ"},
                "date": {"raw": "自然日", "type": "string", "format": "YYYYMMDD"},
                "ts_ms": {"raw": "时间", "raw_format": "HHMMSSmmm_int", "canonical_unit": "ms_since_midnight"},
                "prev_close": {"raw": "前收盘", "raw_scale": 10000, "canonical_unit": "CNY"},
                "last_price": {"raw": "成交价", "raw_scale": 10000, "canonical_unit": "CNY"},
                "cum_volume": {"raw": "当日累计成交量", "raw_scale": 1, "canonical_unit": "shares"},
                "cum_turnover": {"raw": "当日成交额", "raw_scale": 1, "canonical_unit": "CNY"},
                "bid_prices": {"raw": "申买价1..申买价10", "raw_scale": 10000, "canonical_unit": "CNY[10]"},
                "ask_prices": {"raw": "申卖价1..申卖价10", "raw_scale": 10000, "canonical_unit": "CNY[10]"},
                "bid_sizes": {"raw": "申买量1..申买量10", "raw_scale": 1, "canonical_unit": "shares[10]"},
                "ask_sizes": {"raw": "申卖量1..申卖量10", "raw_scale": 1, "canonical_unit": "shares[10]"},
            },
        },
        "orders": {
            "raw_filename": "逐笔委托.csv",
            "fields": {
                "ts_ms": {"raw": "时间", "raw_format": "HHMMSSmmm_int", "canonical_unit": "ms_since_midnight"},
                "order_id": {"raw": "交易所委托号", "type": "int"},
                "order_type": {"raw": "委托类型", "SZ_values": {"0": "limit", "1": "opp_best", "U": "own_best"}, "SH_values": {"A": "add_residual", "D": "cancel", "S": "status_excluded"}},
                "side": {"raw": "委托代码", "values": {"B": "buy", "S": "sell"}},
                "price": {"raw": "委托价格", "raw_scale": 10000, "canonical_unit": "CNY"},
                "qty": {"raw": "委托数量", "raw_scale": 1, "canonical_unit": "shares"},
            },
        },
        "trades": {
            "raw_filename": "逐笔成交.csv",
            "fields": {
                "ts_ms": {"raw": "时间", "raw_format": "HHMMSSmmm_int", "canonical_unit": "ms_since_midnight"},
                "trade_id": {"raw": "成交编号", "type": "int"},
                "trade_code": {"raw": "成交代码", "SZ_values": {"0": "trade", "C": "cancel_excluded_from_volume"}, "SH_values": {"\\x00_or_space": "trade"}},
                "aggressor_side": {"raw": "BS标志", "values": {"B": "buy_initiated", "S": "sell_initiated", "N": "auction_or_neutral"}},
                "price": {"raw": "成交价格", "raw_scale": 10000, "canonical_unit": "CNY"},
                "qty": {"raw": "成交数量", "raw_scale": 1, "canonical_unit": "shares"},
                "ask_order_id": {"raw": "叫卖序号", "type": "int"},
                "bid_order_id": {"raw": "叫买序号", "type": "int"},
            },
        },
    },
    "canonical_gz_formats": {
        "encoding": "gzip-compressed UTF-8 JSON (.gz)",
        "prediction_tasks_bundle": {
            "applicable_tasks": [
                "level2-midprice-return-60s",
                "level2-volume-multihorizon",
                "level2-orderflow-toxicity-60s",
            ],
            "top_level_keys": ["task_bundle", "symbol", "date", "exchange", "observations", "labels (or sfi_labels/tox_labels)"],
            "note": "Each observation dict matches the exact schema passed to Model.predict(observation) during online replay.",
        },
        "execution_task_bundle": {
            "applicable_tasks": ["05-exec-cn-hf-adaptive-order-execution"],
            "top_level_keys": [
                "task_bundle",
                "schema_version",
                "symbol",
                "date",
                "exchange",
                "is_st",
                "order_semantics",
                "prev_close",
                "rules",
                "train_full_day_volume",
                "quotes",
                "orders",
                "cancels",
                "trades",
            ],
            "window_slice_scope": "Trimmed to [start_ms - 15000, end_ms] for the deterministic daily parent execution window; train_full_day_volume provides full-day share volume on train split (null on validation split) for historical prior liquidity estimation.",
            "tuple_layouts": {
                "quotes[i]": "[ts_ms, bid_prices_10, ask_prices_10, bid_sizes_10, ask_sizes_10, cum_volume_shares, cum_turnover_cny]",
                "orders[i]": "[ts_ms, order_id, side ('B'|'S'), price_cny, qty_shares, order_type]",
                "cancels[i]": "[ts_ms, ref_id, side ('B'|'S'), price_cny (0.0 on SZ trade_code=='C'), qty_shares]",
                "trades[i]": "[ts_ms, trade_id, aggressor_side ('B'|'S'|'N'), price_cny, qty_shares, ask_order_id, bid_order_id]",
            },
        },
    },
}


def symbol_to_stem(date, symbol):
    """Convert ('20260901', '000014.SZ') -> '20260901_000014_SZ' (pure ASCII letters, digits, underscores)."""
    return "%s_%s" % (date, symbol.replace(".", "_"))


def hhmmssmmm_to_ms(raw_value):
    t = int(raw_value)
    if t < 0:
        raise ValueError("Negative raw timestamp: %r" % (raw_value,))
    hh = t // 10000000
    mm = (t // 100000) % 100
    ss = (t // 1000) % 100
    ms = t % 1000
    if hh > 23 or mm > 59 or ss > 59:
        raise ValueError("Malformed HHMMSSmmm timestamp: %r" % (raw_value,))
    return ((hh * 60 + mm) * 60 + ss) * 1000 + ms


def board_of_symbol(symbol):
    code, exch = symbol.split(".")
    if exch == "SH":
        return "68.SH" if code.startswith("68") else "60.SH"
    if exch == "SZ":
        return "30.SZ" if code.startswith("30") else "00.SZ"
    raise ValueError("Unsupported exchange: " + symbol)


def lot_and_limit_rules(symbol, is_st=False, prev_close=0.0):
    board = board_of_symbol(symbol)
    if is_st:
        pct = 0.05
    elif board in ("30.SZ", "68.SH"):
        pct = 0.20
    else:
        pct = 0.10
    if board == "68.SH":
        min_qty, step_qty = 200, 1
    else:
        min_qty, step_qty = 100, 100
    lower = round(prev_close * (1.0 - pct) + 1e-12, 2) if prev_close > 0 else 0.01
    upper = round(prev_close * (1.0 + pct) + 1e-12, 2) if prev_close > 0 else 1e9
    return {
        "board": board,
        "price_limit_pct": pct,
        "min_order_qty": min_qty,
        "quantity_step": step_qty,
        "allow_odd_lot_sell_clear": True,
        "lower_price_limit": max(0.01, lower),
        "upper_price_limit": upper,
    }


def is_valid_two_sided_quote(bid_prices, ask_prices, bid_sizes, ask_sizes):
    if not bid_prices or not ask_prices or not bid_sizes or not ask_sizes:
        return False
    b1, a1 = bid_prices[0], ask_prices[0]
    bs1, as1 = bid_sizes[0], ask_sizes[0]
    if not (math.isfinite(b1) and math.isfinite(a1) and b1 > 0.0 and a1 > 0.0):
        return False
    if b1 >= a1 or bs1 <= 0 or as1 <= 0:
        return False
    return True


def _clean_csv_reader(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        cleaned = (line.replace("\x00", "") for line in f)
        reader = csv.DictReader(cleaned)
        if not reader.fieldnames:
            raise ValueError("Missing CSV header in %s" % path)
        field = os.environ.get("LEVEL2_SYMBOL_COLUMN", "证券代码")
        if reader.fieldnames.count(field) != 1 or (field != "证券代码" and "证券代码" in reader.fieldnames):
            raise ValueError(f"Missing or ambiguous symbol column in {path}")
        for row in reader:
            if field != "证券代码":
                row["证券代码"] = row.pop(field)
            yield row


def parse_raw_symbol_day(quotes_path, orders_path, trades_path, symbol, date, is_st=False, keep_all_hours=False):
    """Parse raw standardized Level-2 CSVs into a compact, verified canonical symbol-day dict."""
    exchange = symbol.split(".")[1]
    if exchange not in ("SZ", "SH"):
        raise ValueError("Unsupported symbol exchange: " + symbol)
    is_sz = exchange == "SZ"

    quotes = []
    prev_close = 0.0
    last_cum_vol = 0
    last_cum_amt = 0
    prev_q_ts = -1
    quote_inversions = 0
    for q_idx, row in enumerate(_clean_csv_reader(quotes_path)):
        if row["证券代码"] != symbol or row["自然日"] != date:
            raise ValueError("Quote identifier mismatch in %s" % quotes_path)
        ts = hhmmssmmm_to_ms(row["时间"])
        if ts < prev_q_ts:
            quote_inversions += 1
        prev_q_ts = max(prev_q_ts, ts)
        pc = int(row["前收盘"]) / 10000.0
        if pc > 0:
            prev_close = pc
        cv = int(row["当日累计成交量"])
        ca = int(row["当日成交额"])
        if cv > 0:
            last_cum_vol = cv
            last_cum_amt = ca
        if not keep_all_hours and (ts < PREOPEN_KEEP_FROM_MS or ts > SESSION_END_MAX_MS):
            continue
        bp = [int(row["申买价%d" % i]) / 10000.0 for i in range(1, 11)]
        ap = [int(row["申卖价%d" % i]) / 10000.0 for i in range(1, 11)]
        bs = [int(row["申买量%d" % i]) for i in range(1, 11)]
        as_ = [int(row["申卖量%d" % i]) for i in range(1, 11)]
        quotes.append((ts, q_idx, [ts, bp, ap, bs, as_, cv, ca]))
    quotes.sort(key=lambda x: (x[0], x[1]))
    quotes = [x[2] for x in quotes]

    orders = []
    cancels = []
    status_messages = 0
    order_inversions = 0
    dup_orders = 0
    seen_order_keys = set()
    prev_o_ts = -1
    for o_idx, row in enumerate(_clean_csv_reader(orders_path)):
        if row["证券代码"] != symbol or row["自然日"] != date:
            raise ValueError("Order identifier mismatch in %s" % orders_path)
        ts = hhmmssmmm_to_ms(row["时间"])
        ot = row["委托类型"].strip()
        side = row["委托代码"].strip()
        oid = int(row["交易所委托号"])
        px = int(row["委托价格"]) / 10000.0
        qty = int(row["委托数量"])
        if not is_sz and ot == "S":
            status_messages += 1
            continue
        if ts < prev_o_ts:
            order_inversions += 1
        prev_o_ts = max(prev_o_ts, ts)
        dedup_key = (ot, oid, ts, side, qty)
        if oid > 0 and dedup_key in seen_order_keys:
            dup_orders += 1
            continue
        if oid > 0:
            seen_order_keys.add(dedup_key)
        if not keep_all_hours and (ts < PREOPEN_KEEP_FROM_MS or ts > SESSION_END_MAX_MS):
            continue
        if side not in ("B", "S") or qty <= 0:
            continue
        if not is_sz and ot == "D":
            cancels.append((ts, oid, o_idx, [ts, oid, side, px, qty]))
        else:
            orders.append((ts, oid, o_idx, [ts, oid, side, px, qty, ot]))
    orders.sort(key=lambda x: (x[0], x[1], x[2]))
    orders = [x[3] for x in orders]

    trades = []
    full_day_trade_vol = 0
    full_day_trade_amt = 0.0
    sz_cancel_count = 0
    trade_inversions = 0
    dup_trades = 0
    seen_trade_ids = set()
    prev_t_ts = -1
    for t_idx, row in enumerate(_clean_csv_reader(trades_path)):
        if row["证券代码"] != symbol or row["自然日"] != date:
            raise ValueError("Trade identifier mismatch in %s" % trades_path)
        ts = hhmmssmmm_to_ms(row["时间"])
        if ts < prev_t_ts:
            trade_inversions += 1
        prev_t_ts = max(prev_t_ts, ts)
        tc = row["成交代码"].strip()
        tid = int(row["成交编号"])
        px = int(row["成交价格"]) / 10000.0
        qty = int(row["成交数量"])
        ask_oid = int(row["叫卖序号"])
        bid_oid = int(row["叫买序号"])
        if tid > 0 and (tc, tid) in seen_trade_ids:
            dup_trades += 1
            continue
        if tid > 0:
            seen_trade_ids.add((tc, tid))
        if is_sz and tc == "C":
            sz_cancel_count += 1
            if (keep_all_hours or (PREOPEN_KEEP_FROM_MS <= ts <= SESSION_END_MAX_MS)) and qty > 0:
                c_side = "S" if ask_oid > 0 else "B"
                cancels.append((ts, tid, 1000000000 + t_idx, [ts, tid, c_side, 0.0, qty]))
            continue
        if qty <= 0 or px <= 0.0:
            continue
        full_day_trade_vol += qty
        full_day_trade_amt += px * qty
        if not keep_all_hours and (ts < PREOPEN_KEEP_FROM_MS or ts > SESSION_END_MAX_MS):
            continue
        bs_flag = row["BS标志"].strip()
        aggr = bs_flag if bs_flag in ("B", "S") else "N"
        trades.append((ts, tid, t_idx, [ts, tid, aggr, px, qty, ask_oid, bid_oid]))

    trades.sort(key=lambda x: (x[0], x[1], x[2]))
    trades = [x[3] for x in trades]
    cancels.sort(key=lambda x: (x[0], x[1], x[2]))
    cancels = [x[3] for x in cancels]
    rules = lot_and_limit_rules(symbol, is_st=is_st, prev_close=prev_close)
    return {
        "schema_version": 1,
        "symbol": symbol,
        "date": date,
        "exchange": exchange,
        "is_st": bool(is_st),
        "order_semantics": "SZ_full" if is_sz else "SH_residual",
        "prev_close": prev_close,
        "rules": rules,
        "audit": {
            "full_day_trade_volume": full_day_trade_vol,
            "quote_last_cum_volume": last_cum_vol,
            "volume_reconciled": (last_cum_vol == 0) or (full_day_trade_vol == last_cum_vol),
            "full_day_trade_turnover_cny": round(full_day_trade_amt),
            "quote_last_cum_turnover_cny": last_cum_amt,
            "sz_cancels_excluded_from_trades": sz_cancel_count,
            "sh_status_messages_excluded": status_messages,
            "raw_timestamp_inversions": {
                "quotes": quote_inversions,
                "orders_ex_status": order_inversions,
                "trades": trade_inversions,
            },
            "duplicates_removed": {
                "orders": dup_orders,
                "trades": dup_trades,
            },
        },
        "quotes": quotes,
        "orders": orders,
        "cancels": cancels,
        "trades": trades,
    }


def save_canonical_day(payload, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    with gzip.open(path, "wb", compresslevel=6) as f:
        f.write(raw)


def load_canonical_day(path):
    with gzip.open(path, "rb") as f:
        return json.loads(f.read().decode("utf-8"))
