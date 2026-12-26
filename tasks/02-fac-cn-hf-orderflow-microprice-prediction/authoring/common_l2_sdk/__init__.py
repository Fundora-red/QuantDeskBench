"""Unified standardized Level-2 CSV reader & auditor shared across QuantBench high-frequency tasks.

Keeps `the supplied data root` completely read-only and unmodified.
Standard library only so both authoring scripts and offline containers can import it directly.
"""
from .reader import (
    CALL_AUCTION_CLOSE_SZ_MS,
    CALL_AUCTION_OPEN_MS,
    CONTINUOUS_SESSIONS_MS,
    PRICE_SCALE,
    in_windows,
    iter_orders,
    iter_snapshots,
    iter_transactions,
    list_symbols,
    list_trading_dates,
    load_canonical_events,
    parse_hhmmssmmm_to_ms,
)

__all__ = [
    "PRICE_SCALE",
    "CONTINUOUS_SESSIONS_MS",
    "CALL_AUCTION_OPEN_MS",
    "CALL_AUCTION_CLOSE_SZ_MS",
    "parse_hhmmssmmm_to_ms",
    "in_windows",
    "list_trading_dates",
    "list_symbols",
    "iter_snapshots",
    "iter_orders",
    "iter_transactions",
    "load_canonical_events",
]
