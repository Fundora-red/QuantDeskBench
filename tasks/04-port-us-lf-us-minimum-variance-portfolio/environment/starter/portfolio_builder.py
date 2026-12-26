"""Starter portfolio builder (equal-weight across liquid active stocks)."""

from __future__ import annotations

from typing import Any, Dict

import numpy as np


class PortfolioBuilder:
    def generate_weights(
        self, cov_output: Dict[str, Any], state: Dict[str, Any], constraints: Dict[str, Any]
    ) -> Dict[str, float]:
        sids = cov_output["stock_ids"]
        st = state["status"]
        adv = state["adv20"]
        prev_w = state["prev_weights"]
        min_adv = float(constraints["min_adv20_usd"])

        w = {s: 0.0 for s in sids}
        frozen_sum = 0.0
        tradable = []
        for s in sids:
            if st[s] == "SUSPENDED":
                w[s] = float(prev_w.get(s, 0.0))
                frozen_sum += w[s]
            elif st[s] == "ACTIVE" and float(adv[s]) >= min_adv:
                tradable.append(s)

        rem = max(0.0, 1.0 - frozen_sum)
        if tradable:
            wt = rem / len(tradable)
            for s in tradable:
                w[s] = wt
        return w
