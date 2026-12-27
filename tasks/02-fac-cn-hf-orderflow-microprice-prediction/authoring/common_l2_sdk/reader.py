"""Parse A-share Level-2 CSV files and validate their field semantics.

Directory layout expected under `dataset_root` (read-only):
    YYYYMMDD/<SYMBOL>.{SZ,SH}/
        行情.csv        (order book snapshots)
        逐笔委托.csv    (orders)
        逐笔成交.csv    (trades)

Audited unit conventions:
- Timestamps (`时间`): integer `HHMMSSmmm` in Asia/Shanghai local trading day -> intraday milliseconds `ts_ms`.
- Prices (`申买价1..10`, `申卖价1..10`, `成交价`, `委托价格`, `成交价格`): integer RMB * 10000 -> float RMB (`price / 10000.0`).
- Quantities (`申买量1..10`, `申卖量1..10`, `成交量`, `委托数量`, `成交数量`): integer shares.
- Turnover (`成交额`, `当日成交额`): integer RMB.
"""
from __future__ import annotations

import csv
import os
import datetime
from pathlib import Path
from typing import Any, Iterator, Sequence

PRICE_SCALE = 10000.0
CONTINUOUS_SESSIONS_MS: tuple[tuple[int, int], ...] = (
    (34200000, 41400000),  # 09:30:00.000 - 11:30:00.000
    (46800000, 53820000),  # 13:00:00.000 - 14:57:00.000
)
CALL_AUCTION_OPEN_MS: tuple[int, int] = (33300000, 34200000)      # 09:15 - 09:30
CALL_AUCTION_CLOSE_SZ_MS: tuple[int, int] = (53820000, 54000000)  # 14:57 - 15:00


def parse_hhmmssmmm_to_ms(raw: str | int) -> int:
    """Convert standardized `HHMMSSmmm` integer/string (e.g. '93003000') to intraday milliseconds."""
    value = int(raw)
    if value < 0:
        raise ValueError(f"negative timestamp: {raw}")
    ms = value % 1000
    value //= 1000
    ss = value % 100
    value //= 100
    mm = value % 100
    hh = value // 100
    if hh > 23 or mm > 59 or ss > 59:
        raise ValueError(f"invalid HHMMSSmmm timestamp: {raw}")
    return ((hh * 60 + mm) * 60 + ss) * 1000 + ms


def in_windows(ts_ms: int, windows_ms: Sequence[tuple[int, int]] | None) -> bool:
    if windows_ms is None:
        return True
    return any(left <= ts_ms < right for left, right in windows_ms)


def format_iso_date(yyyymmdd: str) -> str:
    s = yyyymmdd.strip()
    if len(s) == 8 and s.isdigit():
        d = datetime.date(int(s[:4]), int(s[4:6]), int(s[6:8]))
        return d.isoformat()
    return datetime.date.fromisoformat(s).isoformat()


def list_trading_dates(dataset_root: str | Path) -> list[str]:
    root = Path(dataset_root)
    return sorted(
        p.name
        for p in root.iterdir()
        if p.is_dir() and not p.name.startswith(".") and len(p.name) == 8 and p.name.isdigit()
    )


def list_symbols(dataset_root: str | Path, date_yyyymmdd: str, market_suffix: str | None = None) -> list[str]:
    day_dir = Path(dataset_root) / date_yyyymmdd
    symbols = [
        p.name
        for p in day_dir.iterdir()
        if p.is_dir() and not p.name.startswith(".")
    ]
    if market_suffix:
        symbols = [s for s in symbols if s.endswith(market_suffix)]
    return sorted(symbols)


def iter_snapshots(
    symbol_day_dir: str | Path,
    *,
    levels: int = 10,
    windows_ms: Sequence[tuple[int, int]] | None = None,
) -> Iterator[dict[str, Any]]:
    """Stream 1..10 level limit-order-book snapshots from `行情.csv`."""
    if not (1 <= levels <= 10):
        raise ValueError("levels must be between 1 and 10")
    path = Path(symbol_day_dir) / "行情.csv"
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        symbol_field = os.environ.get("LEVEL2_SYMBOL_COLUMN", "证券代码")
        for idx, row in enumerate(reader):
            ts_ms = parse_hhmmssmmm_to_ms(row["时间"])
            if not in_windows(ts_ms, windows_ms):
                continue
            bids = [
                (int(row[f"申买价{lvl}"]) / PRICE_SCALE, int(row[f"申买量{lvl}"]))
                for lvl in range(1, levels + 1)
            ]
            asks = [
                (int(row[f"申卖价{lvl}"]) / PRICE_SCALE, int(row[f"申卖量{lvl}"]))
                for lvl in range(1, levels + 1)
            ]
            yield {
                "ts_ms": ts_ms,
                "row_index": idx,
                "symbol": row[symbol_field].strip(),
                "date": row["自然日"].strip(),
                "last_price": int(row["成交价"]) / PRICE_SCALE,
                "volume": int(row["成交量"]),
                "turnover": int(row["成交额"]),
                "num_trades": int(row["成交笔数"]),
                "cum_volume": int(row["当日累计成交量"]),
                "cum_turnover": int(row["当日成交额"]),
                "bids": bids,
                "asks": asks,
                "weighted_bid_price": int(row["加权平均叫买价"]) / PRICE_SCALE,
                "weighted_ask_price": int(row["加权平均叫卖价"]) / PRICE_SCALE,
                "total_bid_size": int(row["叫买总量"]),
                "total_ask_size": int(row["叫卖总量"]),
            }


def iter_orders(
    symbol_day_dir: str | Path,
    *,
    windows_ms: Sequence[tuple[int, int]] | None = None,
) -> Iterator[dict[str, Any]]:
    """Stream tick-by-tick order submissions from `逐笔委托.csv`."""
    path = Path(symbol_day_dir) / "逐笔委托.csv"
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for idx, row in enumerate(reader):
            ts_ms = parse_hhmmssmmm_to_ms(row["时间"])
            if not in_windows(ts_ms, windows_ms):
                continue
            ext_id = int(row["交易所委托号"])
            ord_id = int(row["委托编号"])
            raw_seq = ext_id if ext_id > 0 else (ord_id if ord_id > 0 else idx + 1)
            yield {
                "ts_ms": ts_ms,
                "row_index": idx,
                "raw_seq": raw_seq,
                "order_id": ord_id,
                "exchange_order_id": ext_id,
                "order_type": row["委托类型"].strip(),
                "order_code": row["委托代码"].strip(),
                "price": int(row["委托价格"]) / PRICE_SCALE,
                "qty": int(row["委托数量"]),
            }


def iter_transactions(
    symbol_day_dir: str | Path,
    *,
    windows_ms: Sequence[tuple[int, int]] | None = None,
) -> Iterator[dict[str, Any]]:
    """Stream tick-by-tick executions and cancellations from `逐笔成交.csv`."""
    path = Path(symbol_day_dir) / "逐笔成交.csv"
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for idx, row in enumerate(reader):
            ts_ms = parse_hhmmssmmm_to_ms(row["时间"])
            if not in_windows(ts_ms, windows_ms):
                continue
            deal_seq = int(row["成交编号"])
            raw_seq = deal_seq if deal_seq > 0 else idx + 1
            deal_code = row["成交代码"].strip()
            bs_flag = row["BS标志"].strip()
            ask_id = int(row["叫卖序号"])
            bid_id = int(row["叫买序号"])
            yield {
                "ts_ms": ts_ms,
                "row_index": idx,
                "raw_seq": raw_seq,
                "deal_seq": deal_seq,
                "deal_code": deal_code,
                "bs_flag": bs_flag,
                "price": int(row["成交价格"]) / PRICE_SCALE,
                "qty": int(row["成交数量"]),
                "ask_order_id": ask_id,
                "bid_order_id": bid_id,
            }


def load_canonical_events(
    symbol_day_dir: str | Path,
    *,
    windows_ms: Sequence[tuple[int, int]] | None = CONTINUOUS_SESSIONS_MS,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Convert one security-day's 3 CSV files into canonical events + detailed audit stats.

    Canonical event schema (matches `orderflow-microprice-prediction` contract):
      - quote : {ts_ms, seq, kind='quote', bid, ask, bid_size, ask_size}
      - order : {ts_ms, seq, kind='order', side='B'|'S', price, qty}
      - cancel: {ts_ms, seq, kind='cancel', side='B'|'S', price, qty}
      - trade : {ts_ms, seq, kind='trade', side='B'|'S', price, qty}

    Tie-breaking at identical `ts_ms`:
      Tick events (`order`, `cancel`, `trade`) share the SZSE channel sequence space
      (`交易所委托号` / `成交编号`), while 3-second snapshots (`行情.csv`) come from a separate
      snapshot feed. Deterministic transport ordering `(ts_ms, kind == 'quote', raw_seq, row_idx)`
      places already-occurred tick events at millisecond `t` before a snapshot stamped `t` and
      guarantees strictly increasing `seq = 1..N`.
    """
    symbol_day_dir = Path(symbol_day_dir)
    staged: list[tuple[int, int, int, int, dict[str, Any]]] = []

    quote_count = 0
    order_count = 0
    cancel_count = 0
    trade_count = 0
    excluded_orders = 0
    excluded_deals = 0
    bs_flag_checked = 0
    bs_flag_matched = 0
    bs_flag_mismatched = 0
    unit_checks = 0
    unit_check_failures = 0
    raw_order_types: set[str] = set()
    raw_deal_codes: set[str] = set()

    for snap in iter_snapshots(symbol_day_dir, levels=1, windows_ms=windows_ms):
        bid, bid_sz = snap["bids"][0]
        ask, ask_sz = snap["asks"][0]
        if bid < 0 or ask < 0 or bid_sz < 0 or ask_sz < 0:
            raise ValueError(f"negative quote field in {symbol_day_dir} at {snap['ts_ms']}")
        # Cross-check price scale against turnover/volume when active trade occurred in snapshot
        if snap["volume"] >= 100 and snap["last_price"] > 0 and snap["turnover"] > 0:
            implied = snap["turnover"] / snap["volume"]
            unit_checks += 1
            # Implied VWAP over 3s window should be within +-25% of last_price (catches 10x/100x scale errors)
            if not (0.75 * snap["last_price"] <= implied <= 1.25 * snap["last_price"]):
                unit_check_failures += 1
        ev = {
            "ts_ms": snap["ts_ms"],
            "kind": "quote",
            "bid": bid,
            "ask": ask,
            "bid_size": bid_sz,
            "ask_size": ask_sz,
        }
        staged.append((snap["ts_ms"], 1, snap["row_index"], snap["row_index"], ev))
        quote_count += 1

    for ord_row in iter_orders(symbol_day_dir, windows_ms=windows_ms):
        raw_order_types.add(ord_row["order_type"])
        side = ord_row["order_code"]
        if side not in ("B", "S") or ord_row["qty"] <= 0 or ord_row["price"] < 0:
            excluded_orders += 1
            continue
        ev = {
            "ts_ms": ord_row["ts_ms"],
            "kind": "order",
            "side": side,
            "price": ord_row["price"],
            "qty": ord_row["qty"],
        }
        staged.append((ord_row["ts_ms"], 0, ord_row["raw_seq"], ord_row["row_index"], ev))
        order_count += 1

    for tx in iter_transactions(symbol_day_dir, windows_ms=windows_ms):
        raw_deal_codes.add(tx["deal_code"])
        if tx["qty"] <= 0 or tx["price"] < 0:
            excluded_deals += 1
            continue
        bid_id = tx["bid_order_id"]
        ask_id = tx["ask_order_id"]
        if tx["deal_code"] == "C":
            # SZSE cancellation record: exactly one of bid_order_id / ask_order_id is positive.
            if (bid_id > 0) == (ask_id > 0):
                excluded_deals += 1
                continue
            side = "B" if bid_id > 0 else "S"
            ev = {
                "ts_ms": tx["ts_ms"],
                "kind": "cancel",
                "side": side,
                "price": tx["price"],
                "qty": tx["qty"],
            }
            staged.append((tx["ts_ms"], 0, tx["raw_seq"], tx["row_index"], ev))
            cancel_count += 1
        elif tx["deal_code"] == "0":
            # SZSE execution record: higher exchange order sequence is the incoming aggressive side.
            if bid_id <= 0 or ask_id <= 0 or bid_id == ask_id:
                excluded_deals += 1
                continue
            inferred_side = "B" if bid_id > ask_id else "S"
            if tx["bs_flag"] in ("B", "S"):
                bs_flag_checked += 1
                if tx["bs_flag"] == inferred_side:
                    bs_flag_matched += 1
                else:
                    bs_flag_mismatched += 1
            ev = {
                "ts_ms": tx["ts_ms"],
                "kind": "trade",
                "side": inferred_side,
                "price": tx["price"],
                "qty": tx["qty"],
            }
            staged.append((tx["ts_ms"], 0, tx["raw_seq"], tx["row_index"], ev))
            trade_count += 1
        else:
            excluded_deals += 1

    staged.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    events: list[dict[str, Any]] = []
    for seq, (_, _, _, _, ev) in enumerate(staged, start=1):
        ev["seq"] = seq
        events.append(ev)

    audit = {
        "symbol_day_dir": str(symbol_day_dir),
        "total_events": len(events),
        "quotes": quote_count,
        "orders": order_count,
        "cancels": cancel_count,
        "trades": trade_count,
        "excluded_orders": excluded_orders,
        "excluded_deals": excluded_deals,
        "bs_flag_checked": bs_flag_checked,
        "bs_flag_matched": bs_flag_matched,
        "bs_flag_mismatched": bs_flag_mismatched,
        "unit_checks": unit_checks,
        "unit_check_failures": unit_check_failures,
        "raw_order_types": sorted(raw_order_types),
        "raw_deal_codes": sorted(raw_deal_codes),
    }
    return events, audit
