"""Regression checks for the common public and formal scoring code."""
import math
from pathlib import Path
import statistics
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "environment" / "tools"))
import portfolio
import scoring


def _row(excess, portfolio_ret=None, benchmark_ret=0.0):
    return dict(
        excess_return=excess,
        portfolio_return=excess if portfolio_ret is None else portfolio_ret,
        benchmark_return=benchmark_ret,
        gross_excess_return=excess,
        turnover=0.0,
        cost=0.0,
        buy_amount=0.0,
        sell_amount=0.0,
        limit=None,
    )


class AnnualizationTest(unittest.TestCase):
    def test_boundaries_and_invalid_returns(self):
        with self.assertRaises(portfolio.EvaluationInvalid):
            scoring.summarize([])
        with self.assertRaises(portfolio.EvaluationInvalid):
            scoring.summarize([_row(0.001)])
        with self.assertRaises(portfolio.EvaluationInvalid):
            scoring.summarize([_row(0.001), _row(float("nan"))])
        with self.assertRaises(portfolio.EvaluationInvalid):
            scoring.summarize([_row(0.001), _row(float("inf"))])

        # Constant returns hit VOL_FLOOR and clamp IR to IR_LIMIT.
        high = scoring.summarize([_row(0.01), _row(0.01), _row(0.01)])
        self.assertEqual(high["metrics"]["net_information_ratio"], scoring.IR_LIMIT)
        low = scoring.summarize([_row(-0.01), _row(-0.01), _row(-0.01)])
        self.assertEqual(low["metrics"]["net_information_ratio"], -scoring.IR_LIMIT)

    def test_sample_volatility_and_reward_anchors(self):
        for ir, h in ((0.9, 0.2), (1.9, 0.5), (2.9, 0.8)):
            mean = ir * 0.001 / (242 ** 0.5)
            rows = [_row(x) for x in (mean - 0.001, mean, mean + 0.001)]
            result = scoring.summarize(rows)
            expected_vol = statistics.stdev([r["excess_return"] for r in rows])
            expected_ir = math.sqrt(242) * mean / max(expected_vol, scoring.VOL_FLOOR)
            self.assertEqual(result["metrics"]["annualization_days"], 242)
            self.assertAlmostEqual(result["metrics"]["active_volatility"], expected_vol)
            self.assertAlmostEqual(result["metrics"]["net_information_ratio"], expected_ir)
            self.assertAlmostEqual(result["metrics"]["H"], h)

    def test_invalid_submission(self):
        for directive in (
            {},
            dict(weights={"factor2": float("nan")}, neutralize="none", standardize=False),
            dict(weights={"unknown_col": 1.0}, neutralize="none", standardize=False),
        ):
            with self.assertRaises(portfolio.SubmissionFailure):
                portfolio.predict(None, directive)

    def test_exposure_column_normalization(self):
        self.assertEqual(portfolio.normalize_column("style_prev_size"), "style_prev_size")
        self.assertEqual(portfolio.normalize_column("ind_prev_banks"), "ind_prev_banks")
        self.assertEqual(len(portfolio.STYLES), 10)
        self.assertEqual(len(portfolio.INDUSTRIES), 32)
        self.assertEqual(len(portfolio.RISK_EXPOSURES), 42)
