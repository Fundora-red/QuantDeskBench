"""Starter covariance estimator (minimal working template)."""

from __future__ import annotations

from typing import Any, Dict, List


class CovarianceEstimator:
    def fit_and_estimate(
        self, history: Any, day_id: int, universe_ids: List[str]
    ) -> Dict[str, Any]:
        return {"day_id": day_id, "stock_ids": universe_ids}
