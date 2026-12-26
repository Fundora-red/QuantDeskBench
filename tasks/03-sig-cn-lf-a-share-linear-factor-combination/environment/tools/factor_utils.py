"""Panel preprocessing and point-in-time label construction."""

from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

from portfolio import FACTORS, FEATURES, RISK_EXPOSURES, normalize_column, normalize_table, transform


def trading_calendar(directory):
    return sorted(int(path.stem) for path in Path(directory).glob("*.parquet")
                  if len(path.stem) == 4 and path.stem.isascii() and path.stem.isdigit())


def design_matrix(table, neutralize="none", standardize=True, columns=FEATURES):
    canonical = tuple(normalize_column(name) for name in columns)
    if canonical != tuple(name for name in FEATURES if name in canonical):
        raise ValueError("columns must be distinct permitted features in canonical order")
    return transform(normalize_table(table), canonical, neutralize, standardize)


def label_from_panels(directory, calendar, signal_date, as_of_date, horizon, instruments):
    """Return values, a maturity mask and per-stock coverage reasons.

    The entries are aligned to the caller's security order, including missing stocks.
    An immature request never opens the endpoint files.
    """
    if horizon < 1:
        raise ValueError("horizon must be at least one trading session")
    idx = calendar.index(signal_date)
    expiry = idx + horizon + 1
    names = np.asarray(instruments, dtype=object)
    values = np.full(len(names), np.nan)
    mature = expiry < len(calendar) and calendar[expiry] <= as_of_date
    mask = np.full(len(names), mature)
    if not mature:
        return values, mask, np.full(len(names), "immature", dtype=object)

    def endpoint(date):
        table = pq.read_table(Path(directory) / f"{date:04d}.parquet",
                              columns=["instrument", "prev_open", "prev_adj"])
        prices = table["prev_open"].to_numpy() * table["prev_adj"].to_numpy()
        return dict(zip(table["instrument"].to_pylist(), prices))

    openings = [endpoint(calendar[i]) for i in (idx + 1, expiry)]
    entry, exit_ = [np.array([prices.get(name, np.nan) for name in names]) for prices in openings]
    valid_entry = np.isfinite(entry) & (entry > 0)
    valid_exit = np.isfinite(exit_) & (exit_ > 0)
    valid = valid_entry & valid_exit
    values[valid] = exit_[valid] / entry[valid] - 1
    reason = np.where(valid, "ok", np.where(valid_entry, "missing_exit", "missing_entry"))
    return values, mask, reason
