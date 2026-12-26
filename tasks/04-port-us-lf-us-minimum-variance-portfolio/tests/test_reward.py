import io
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path

import numpy as np
import baseline
import engine
import score
from test_scorer_unit import _make_synthetic_panel


class RewardTests(unittest.TestCase):
    def setUp(self):
        self.a = json.loads(Path(__file__).with_name("scoring_anchors.json").read_text())
        rng = np.random.default_rng(0)
        self.x = rng.normal(0, 0.01, 120)
        self.baselines = {
            "ivw": self.record(self.x * 1.35),
            "low_beta": self.record(self.x * 1.06),
            "lw_gmvp": self.record(self.x),
        }

    def record(self, x):
        return engine.BacktestResult(
            True,
            None,
            float(np.std(x, ddof=1) * np.sqrt(252)),
            0.0,
            0.0,
            0.0,
            0.0,
            len(x),
            0,
            0,
            list(x),
            list(range(len(x))),
        )

    def test_three_baseline_contribution_sum(self):
        result = engine.compute_reward(self.baselines["lw_gmvp"], self.baselines, self.a)
        for key in ("ivw", "low_beta", "lw_gmvp"):
            self.assertIn(f"g_{key}", result)
            self.assertIn(f"score_{key}", result)
            self.assertIn(f"contribution_{key}", result)
        self.assertTrue(0.0 <= result["reward"] <= 1.0)
        self.assertAlmostEqual(
            result["reward"],
            sum(v for k, v in result.items() if k.startswith("contribution_")),
            places=12,
        )
        # Candidate matching Daily-LW-GMVP under stricter anchors should score ~0.05-0.30
        self.assertGreater(result["reward"], 0.05)
        self.assertLess(result["reward"], 0.30)

    def test_monotonicity_and_alignment(self):
        def reward(x):
            return engine.compute_reward(self.record(x), self.baselines, self.a)

        scores = [reward(self.x * k)["reward"] for k in (0.0, 0.90, 0.97, 1.0, 1.10, 1.35, 5.0)]
        self.assertTrue(all(0.0 <= b < a <= 1.0 for a, b in zip(scores, scores[1:])), scores)
        self.assertEqual(reward(self.x * np.nan)["reward"], 0.0)
        with self.assertRaises(ValueError):
            reward(self.x[:-1])
        bad_base = dict(self.baselines)
        bad_lw = self.record(self.x)
        bad_lw.return_day_ids.reverse()
        bad_base["lw_gmvp"] = bad_lw
        with self.assertRaises(ValueError):
            engine.compute_reward(self.baselines["lw_gmvp"], bad_base, self.a)

    def test_low_beta_baseline_valid(self):
        panel = engine.MarketPanel(_make_synthetic_panel(n_stocks=80, n_days=150))
        constraints = engine.make_constraints("long_only")
        res = engine.run_backtest(
            panel,
            baseline.LowBetaCovEstimator(window=126, refresh_every=10),
            baseline.LowBetaBuilder(rebalance_every=10, top_k=60),
            constraints,
            130,
            145,
        )
        self.assertTrue(res.valid, res.violation_reason)

    def test_ivw60_baseline_valid(self):
        panel = engine.MarketPanel(_make_synthetic_panel(n_stocks=80, n_days=140))
        constraints = engine.make_constraints("long_only")
        res = engine.run_backtest(
            panel,
            baseline.InverseVolCovEstimator(window=60, refresh_every=10),
            baseline.InverseVolBuilder(),
            constraints,
            65,
            135,
        )
        self.assertTrue(res.valid, res.violation_reason)

    def test_risk_as_of_decision(self):
        panel = engine.MarketPanel(_make_synthetic_panel())
        risk = engine.decision_market_vol(panel, [50])[0]
        self.assertAlmostEqual(risk, panel.total_return[27:48].mean(axis=1).std(ddof=1) * np.sqrt(252))

    def test_suspended_initiation(self):
        status = np.zeros(60, dtype=int)
        status[0] = engine.STATUS_SUSPENDED
        err = engine._validate_target_weights(
            np.ones(60) / 60,
            np.zeros(60),
            status,
            np.full(60, 1e8),
            engine.make_constraints("long_only"),
            1,
        )
        self.assertIn("suspended", err)

    def test_worker_response(self):
        for payload in (b"invalid", b"[]"):
            with self.assertRaises(EOFError):
                score._recv_msg(io.BytesIO(struct.pack(">I", len(payload)) + payload))

    def test_probe_does_not_annualize_short_period(self):
        df = _make_synthetic_panel(n_stocks=120)
        panel = engine.MarketPanel(df)
        constraints = engine.make_constraints("long_only")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            os.chmod(root, 0o755)
            (root / "cov_estimator.py").write_text(
                "class CovarianceEstimator:\n"
                "    def fit_and_estimate(self, h, d, ids): return {'ids': ids}\n"
            )
            (root / "portfolio_builder.py").write_text(
                "class PortfolioBuilder:\n"
                "    step = 0\n"
                "    def generate_weights(self, cov, state, limits):\n"
                "        self.step += 1\n"
                "        start = 5 if self.step == 1 else 60\n"
                "        return {s: .02 for s in cov['ids'][start:start+50]}\n"
            )
            short, _, _ = score.run_isolated_backtest(panel, root, constraints, 30, 41)
            self.assertFalse(short.valid)
            self.assertIn("turnover", short.violation_reason)
            full, _, _ = score.run_isolated_backtest(panel, root, constraints, 30, 115)
            self.assertTrue(full.valid, full.violation_reason)
            ok, msg = score.run_causal_perturbation_check(df, root, constraints, 30)
            self.assertTrue(ok, msg)
