#!/usr/bin/env python3
"""
Isolated low-privilege candidate worker process for QuantBench 3.1-02.

Security model:
  - Runs as an unprivileged OS user (e.g. canduser/nobody) with no read access
    to /grader/private or /tests/scoring_anchors.json and no write access
    to /logs/verifier.
  - Receives ONLY strictly-causal daily slices (day_id <= t) incrementally over
    binary length-prefixed stdin, and returns target weights over a dedicated
    protocol stdout descriptor (normal print() in candidate code is redirected
    to stderr so it cannot corrupt IPC framing).
"""

from __future__ import annotations

import importlib.util
import os
import json
import pickle
import struct
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np

STATUS_ACTIVE = 0
STATUS_SUSPENDED = 1
STATUS_DELISTING_LAST_DAY = 2
STATUS_DELISTED = 3
STATUS_NOT_LISTED = 4

STATUS_INT_TO_STR = {
    STATUS_ACTIVE: "ACTIVE",
    STATUS_SUSPENDED: "SUSPENDED",
    STATUS_DELISTING_LAST_DAY: "DELISTING_LAST_DAY",
    STATUS_DELISTED: "DELISTED",
    STATUS_NOT_LISTED: "NOT_LISTED",
}


class IsolatedHistoryView:
    """Strictly causal read-only HistoryView backed only by data received up to day t."""

    def __init__(
        self,
        day_ids: np.ndarray,
        stock_ids: Tuple[str, ...],
        open_arr: np.ndarray,
        high_arr: np.ndarray,
        low_arr: np.ndarray,
        close_arr: np.ndarray,
        dv_arr: np.ndarray,
        ret_arr: np.ndarray,
        status_arr: np.ndarray,
    ) -> None:
        self.day_ids = day_ids.copy()
        self.day_ids.setflags(write=False)
        self.stock_ids = stock_ids
        self.current_day_id = int(day_ids[-1])
        self.open = open_arr.copy()
        self.high = high_arr.copy()
        self.low = low_arr.copy()
        self.close = close_arr.copy()
        self.dollar_volume = dv_arr.copy()
        self.total_return = ret_arr.copy()
        self.status = status_arr.copy()
        for arr in (
            self.open,
            self.high,
            self.low,
            self.close,
            self.dollar_volume,
            self.total_return,
            self.status,
        ):
            arr.setflags(write=False)

    def tail_returns(self, window: int) -> np.ndarray:
        return self.total_return[-window:].copy()

    def latest_status_str(self) -> Dict[str, str]:
        row = self.status[-1]
        return {sid: STATUS_INT_TO_STR[int(row[i])] for i, sid in enumerate(self.stock_ids)}

    def compute_adv(self, window: int = 20) -> np.ndarray:
        dv = self.dollar_volume[-window:]
        st = self.status[-window:]
        active = (st == STATUS_ACTIVE) | (st == STATUS_DELISTING_LAST_DAY)
        cnt = active.sum(axis=0)
        tot = np.where(active, dv, 0.0).sum(axis=0)
        return np.where(cnt > 0, tot / np.maximum(cnt, 1), 0.0)


def _read_exact(stream: Any, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            raise EOFError("unexpected EOF on protocol stream")
        buf.extend(chunk)
    return bytes(buf)


def _recv_msg(stream: Any) -> Any:
    hdr = _read_exact(stream, 4)
    (size,) = struct.unpack(">I", hdr)
    payload = _read_exact(stream, size)
    return pickle.loads(payload)


def _send_msg(stream: Any, obj: Any) -> None:
    payload = json.dumps(obj, default=float, allow_nan=False).encode("utf-8")
    stream.write(struct.pack(">I", len(payload)))
    stream.write(payload)
    stream.flush()


def _load_candidate(sub_dir: Path):
    if str(sub_dir) not in sys.path:
        sys.path.insert(0, str(sub_dir))

    def _load(name: str, path: Path):
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            raise ImportError(f"Cannot load module {name} from {path}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    mod_c = _load("cand_cov_estimator", sub_dir / "cov_estimator.py")
    mod_b = _load("cand_portfolio_builder", sub_dir / "portfolio_builder.py")
    if not hasattr(mod_c, "CovarianceEstimator"):
        raise AttributeError("cov_estimator.py must define class CovarianceEstimator")
    if not hasattr(mod_b, "PortfolioBuilder"):
        raise AttributeError("portfolio_builder.py must define class PortfolioBuilder")
    return mod_c.CovarianceEstimator(), mod_b.PortfolioBuilder()


def main() -> None:
    # Duplicate fd 1 for binary IPC, then redirect stdout -> stderr so candidate print() never corrupts framing
    proto_fd = os.dup(1)
    os.dup2(2, 1)
    proto_out = os.fdopen(proto_fd, "wb")
    proto_in = sys.stdin.buffer

    cov_est = None
    builder = None
    stock_ids: Tuple[str, ...] = ()
    day_ids_list: List[int] = []
    bufs: Dict[str, List[np.ndarray]] = {}

    try:
        while True:
            msg = _recv_msg(proto_in)
            cmd = msg.get("cmd")
            if cmd == "init":
                sub_dir = Path(msg["submission_dir"])
                try:
                    cov_est, builder = _load_candidate(sub_dir)
                except Exception as exc:
                    _send_msg(proto_out, {"ok": False, "stage": "import", "error": f"{type(exc).__name__}: {exc}"})
                    return
                stock_ids = tuple(msg["stock_ids"])
                w = msg["warmup"]
                day_ids_list = [int(d) for d in w["day_ids"]]
                bufs = {
                    k: [w[k]]
                    for k in ("open", "high", "low", "close", "dollar_volume", "total_return", "status")
                }
                _send_msg(proto_out, {"ok": True})
            elif cmd == "step":
                row = msg.get("row")
                if row is not None:
                    day_ids_list.append(int(msg["day_id"]))
                    for k in bufs:
                        bufs[k].append(row[k][None, :])
                # Compact periodically to avoid deep list concatenation overhead
                if len(bufs["open"]) >= 32:
                    for k in bufs:
                        bufs[k] = [np.concatenate(bufs[k], axis=0)]

                hist = IsolatedHistoryView(
                    day_ids=np.asarray(day_ids_list, dtype=np.int32),
                    stock_ids=stock_ids,
                    open_arr=np.concatenate(bufs["open"], axis=0),
                    high_arr=np.concatenate(bufs["high"], axis=0),
                    low_arr=np.concatenate(bufs["low"], axis=0),
                    close_arr=np.concatenate(bufs["close"], axis=0),
                    dv_arr=np.concatenate(bufs["dollar_volume"], axis=0),
                    ret_arr=np.concatenate(bufs["total_return"], axis=0),
                    status_arr=np.concatenate(bufs["status"], axis=0),
                )
                try:
                    cov_out = cov_est.fit_and_estimate(hist, int(msg["day_id"]), list(stock_ids))
                    raw_weights = builder.generate_weights(cov_out, msg["state"], msg["constraints"])
                except Exception as exc:
                    _send_msg(proto_out, {"ok": False, "stage": "runtime", "error": f"{type(exc).__name__}: {exc}"})
                    return
                _send_msg(proto_out, {"ok": True, "weights": raw_weights})
            elif cmd == "close":
                _send_msg(proto_out, {"ok": True})
                return
            else:
                _send_msg(proto_out, {"ok": False, "stage": "protocol", "error": f"unknown cmd: {cmd}"})
                return
    except EOFError:
        return


if __name__ == "__main__":
    main()
