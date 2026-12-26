"""Oracle covariance estimator for 3.1-02 (Long-Only MinVar).

Combines:
  - Long-horizon (up to 504d) Ledoit-Wolf shrinkage correlation on standardized
    winsorized returns for stable cross-sectional dependence structure
  - Multi-scale (42d/126d EWMA + 252d) volatility blending close-to-close and
    Garman-Klass range variance to adapt smoothly to volatility regimes
"""

from __future__ import annotations

import math
from typing import Any, Dict, List

import numpy as np
from sklearn.covariance import LedoitWolf


class CovarianceEstimator:
    def __init__(
        self,
        corr_window: int = 504,
        vol_window: int = 252,
        refresh_every: int = 10,
    ) -> None:
        self.corr_window = corr_window
        self.vol_window = vol_window
        self.refresh_every = refresh_every
        self._last_day: int = -999
        self._cached_cov: np.ndarray | None = None

    def fit_and_estimate(
        self, history: Any, day_id: int, universe_ids: List[str]
    ) -> Dict[str, Any]:
        if self._cached_cov is None or (day_id - self._last_day) >= self.refresh_every:
            n_tot = history.total_return.shape[0]

            # 1. Long-horizon correlation via Ledoit-Wolf on standardized returns
            t_corr = min(self.corr_window, n_tot)
            rc = np.clip(np.nan_to_num(history.total_return[-t_corr:], nan=0.0), -0.15, 0.15)
            sd_c = np.sqrt(np.maximum(np.mean(rc ** 2, axis=0), 1e-8))
            zc = rc / sd_c[None, :]
            lw_corr = LedoitWolf(assume_centered=True).fit(zc)
            corr = 0.5 * (lw_corr.covariance_ + lw_corr.covariance_.T)
            d_inv = 1.0 / np.sqrt(np.maximum(np.diag(corr), 1e-8))
            corr = corr * d_inv[:, None] * d_inv[None, :]

            # 2. Multi-scale volatility: 42d/126d EWMA + 252d CC/GK range variance
            t_vol = min(self.vol_window, n_tot)
            rv = np.clip(np.nan_to_num(history.total_return[-t_vol:], nan=0.0), -0.15, 0.15)
            o = history.open[-t_vol:]
            h = history.high[-t_vol:]
            l = history.low[-t_vol:]
            c = history.close[-t_vol:]
            valid = (o > 0) & (h > 0) & (l > 0) & (c > 0) & np.isfinite(o) & np.isfinite(c)
            hl = np.where(valid, np.log(np.maximum(h, 1e-8) / np.maximum(l, 1e-8)), 0.0)
            co = np.where(valid, np.log(np.maximum(c, 1e-8) / np.maximum(o, 1e-8)), 0.0)
            gk_var = np.maximum(0.5 * (hl ** 2) - (2.0 * math.log(2.0) - 1.0) * (co ** 2), 0.0)
            day_var = 0.70 * (rv ** 2) + 0.30 * gk_var

            ages = np.arange(t_vol - 1, -1, -1, dtype=np.float64)
            w42 = np.exp(-math.log(2.0) * ages / 42.0)
            w42 /= w42.sum()
            w126 = np.exp(-math.log(2.0) * ages / 126.0)
            w126 /= w126.sum()

            v42 = np.sqrt(np.maximum(np.sum(w42[:, None] * day_var, axis=0), 1e-8))
            v126 = np.sqrt(np.maximum(np.sum(w126[:, None] * day_var, axis=0), 1e-8))
            v252 = np.sqrt(np.maximum(np.mean(day_var, axis=0), 1e-8))
            vol = 0.30 * v42 + 0.40 * v126 + 0.30 * v252

            cov = corr * (vol[:, None] * vol[None, :])
            cov = 0.5 * (cov + cov.T) + np.eye(cov.shape[0]) * 1e-8
            self._cached_cov = cov
            self._last_day = day_id

        return {"cov": self._cached_cov, "stock_ids": universe_ids}
