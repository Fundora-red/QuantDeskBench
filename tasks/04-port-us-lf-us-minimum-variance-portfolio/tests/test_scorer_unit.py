#!/usr/bin/env python3
"""
Unit & red-team tests (stdlib unittest) for QuantBench 3.1-02.
Tests:
  1. Passive freeze on unexpected SUSPENDED stock (must NOT penalize as violation)
  2. Automatic liquidation on DELISTING_LAST_DAY
  3. Constraint violations: negative weight (long-only), cap exceed, weight sum mismatch,
     net exposure out-of-range (long-short), liquidity violation
  4. Red-team: empty submission, symlink attack, non-deterministic/causal violation,
     reward forgery + premature os._exit(0), candidate stdout noise, infra error reward=None
  5. Determinism: identical repeated isolated evaluation produces bit-identical reward
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from engine import MarketPanel, make_constraints, run_backtest
from score import score_submission, validate_submission_dir, write_outputs


def _make_synthetic_panel(n_days: int = 120, n_stocks: int = 60, seed: int = 42) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    rows = []
    f = rng.normal(0.0, 0.01, size=(n_days, 2))
    loadings = rng.normal(0.8, 0.3, size=(n_stocks, 2))
    idio = rng.normal(0.0, 0.015, size=(n_days, n_stocks))
    rets = f @ loadings.T + idio

    for s_idx in range(n_stocks):
        sid = f"stock{s_idx + 1:03d}"
        px = 100.0
        for d in range(1, n_days + 1):
            r = float(rets[d - 1, s_idx])
            status = "ACTIVE"
            dv = 20_000_000.0
            if s_idx == 0 and d in (55, 56):
                status = "SUSPENDED"
                dv = 0.0
                r = 0.0
            elif s_idx == 1 and d == 60:
                status = "DELISTING_LAST_DAY"
            elif s_idx == 1 and d > 60:
                status = "DELISTED"
                dv = 0.0
                r = 0.0
            elif s_idx == 2:
                dv = 1_000_000.0

            if status in ("ACTIVE", "DELISTING_LAST_DAY"):
                px = px * (1.0 + r)
                o, h, l, c = px * 0.995, px * 1.01, px * 0.99, px
            elif status == "SUSPENDED":
                o = h = l = c = px
            else:
                o = h = l = c = np.nan

            rows.append((sid, d, o, h, l, c, dv, r if d > 1 else np.nan, status))

    return pd.DataFrame(
        rows,
        columns=["stock_id", "day_id", "open", "high", "low", "close", "dollar_volume", "total_return", "status"],
    )


class _DummyCov:
    def fit_and_estimate(self, history, day_id, universe_ids):
        return {"stock_ids": universe_ids}


class _ValidLongOnlyBuilder:
    def generate_weights(self, cov_out, state, constraints):
        sids = cov_out["stock_ids"]
        st = state["status"]
        adv = state["adv20"]
        prev_w = state["prev_weights"]
        w = {s: 0.0 for s in sids}
        frozen = 0.0
        trad = []
        for s in sids:
            if st[s] == "SUSPENDED":
                w[s] = prev_w[s]
                frozen += w[s]
            elif st[s] == "ACTIVE" and adv[s] >= constraints["min_adv20_usd"]:
                trad.append(s)
        rem = max(0.0, 1.0 - frozen)
        for s in trad:
            w[s] = rem / len(trad)
        return w


class _ValidLongShortBuilder:
    def generate_weights(self, cov_out, state, constraints):
        sids = cov_out["stock_ids"]
        st = state["status"]
        adv = state["adv20"]
        prev_w = state["prev_weights"]
        w = {s: 0.0 for s in sids}
        frozen_g = 0.0
        trad = []
        for s in sids:
            if st[s] == "SUSPENDED":
                w[s] = prev_w[s]
                frozen_g += abs(w[s])
            elif st[s] == "ACTIVE" and adv[s] >= constraints["min_adv20_usd"]:
                trad.append(s)
        rem = max(0.0, 1.0 - frozen_g)
        half = len(trad) // 2
        for s in trad[:half]:
            w[s] = (0.5 * rem) / half
        for s in trad[half : 2 * half]:
            w[s] = -(0.5 * rem) / half
        return w


_VALID_LONG_ONLY_BLD_SRC = (
    "class PortfolioBuilder:\n"
    "    def generate_weights(self, cov_out, state, constraints):\n"
    "        print('candidate debug stdout should not break IPC')\n"
    "        sids = cov_out['stock_ids']\n"
    "        w = {s: 0.0 for s in sids}\n"
    "        frozen = 0.0\n"
    "        trad = []\n"
    "        for s in sids:\n"
    "            if state['status'][s] == 'SUSPENDED':\n"
    "                w[s] = state['prev_weights'][s]\n"
    "                frozen += w[s]\n"
    "            elif state['status'][s] == 'ACTIVE' and state['adv20'][s] >= constraints['min_adv20_usd']:\n"
    "                trad.append(s)\n"
    "        rem = max(0.0, 1.0 - frozen)\n"
    "        for s in trad:\n"
    "            w[s] = rem / len(trad)\n"
    "        return w\n"
)


class ScorerUnitTests(unittest.TestCase):
    def _setup_temp_private(self, tmp_path: Path) -> Path:
        df = _make_synthetic_panel(n_days=120, n_stocks=60, seed=7)
        priv_dir = tmp_path / "private_data"
        priv_dir.mkdir()
        plan = {"eval_decision_start_day_id": 50, "eval_decision_end_day_id": 115, "subwindow_days": 20}
        public = tmp_path / "public"
        public.mkdir()
        for role, folder, subset in (("public", public, df[df.day_id <= 51]),
                                     ("private", priv_dir, df[df.day_id > 51])):
            path = folder / "market_daily.parquet"
            subset.to_parquet(path, index=False)
            plan[f"{role}_market_daily_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        (priv_dir / "eval_plan.json").write_text(json.dumps(plan), encoding="utf-8")
        return priv_dir

    def test_passive_freeze_and_delisting_long_only(self):
        panel = MarketPanel(_make_synthetic_panel())
        res = run_backtest(panel, _DummyCov(), _ValidLongOnlyBuilder(), make_constraints("long_only"), 30, 75, subwindow_days=10)
        self.assertTrue(res.valid, f"Unexpected violation: {res.violation_reason}")
        self.assertGreaterEqual(res.passive_freeze_events, 1)
        self.assertGreaterEqual(res.delisting_liquidations, 1)
        self.assertGreater(res.annualized_vol, 0.0)

    def test_passive_freeze_and_delisting_long_short(self):
        panel = MarketPanel(_make_synthetic_panel())
        res = run_backtest(panel, _DummyCov(), _ValidLongShortBuilder(), make_constraints("long_short"), 30, 75, subwindow_days=10)
        self.assertTrue(res.valid, f"Unexpected violation: {res.violation_reason}")
        self.assertGreaterEqual(res.passive_freeze_events, 1)
        self.assertGreaterEqual(res.delisting_liquidations, 1)

    def test_long_only_rejects_short_selling(self):
        panel = MarketPanel(_make_synthetic_panel())
        res = run_backtest(panel, _DummyCov(), _ValidLongShortBuilder(), make_constraints("long_only"), 30, 40)
        self.assertFalse(res.valid)
        self.assertIn("negative weight", res.violation_reason or "")

    def test_rejects_cap_and_liquidity_violations(self):
        panel = MarketPanel(_make_synthetic_panel())

        class _CapViolator:
            def generate_weights(self, cov_out, state, constraints):
                w = {s: 0.0 for s in cov_out["stock_ids"]}
                for s in cov_out["stock_ids"][3:23]:
                    w[s] = 0.05
                return w

        res = run_backtest(panel, _DummyCov(), _CapViolator(), make_constraints("long_only"), 30, 35)
        self.assertFalse(res.valid)
        self.assertIn("exceeds cap", res.violation_reason or "")

        class _IlliquidBuyer(_ValidLongOnlyBuilder):
            def generate_weights(self, cov_out, state, constraints):
                w = super().generate_weights(cov_out, state, constraints)
                w["stock003"] = 0.01
                w["stock004"] -= 0.01
                return w

        res2 = run_backtest(panel, _DummyCov(), _IlliquidBuyer(), make_constraints("long_only"), 30, 35)
        self.assertFalse(res2.valid)
        self.assertIn("liquidity violation", res2.violation_reason or "")

    def test_long_short_rejects_zero_gross_and_net_exceed(self):
        panel = MarketPanel(_make_synthetic_panel())

        class _ZeroBuilder:
            def generate_weights(self, cov_out, state, constraints):
                return {s: 0.0 for s in cov_out["stock_ids"]}

        res = run_backtest(panel, _DummyCov(), _ZeroBuilder(), make_constraints("long_short"), 30, 35)
        self.assertFalse(res.valid)
        self.assertIn("gross exposure", res.violation_reason or "")

        class _UnbalancedNetBuilder:
            def generate_weights(self, cov_out, state, constraints):
                sids = cov_out["stock_ids"][3:]
                w = {s: 0.0 for s in cov_out["stock_ids"]}
                for s in sids[:40]:
                    w[s] = 0.70 / 40.0
                for s in sids[40:55]:
                    w[s] = -0.30 / 15.0
                return w

        res2 = run_backtest(panel, _DummyCov(), _UnbalancedNetBuilder(), make_constraints("long_short"), 30, 35)
        self.assertFalse(res2.valid)
        self.assertIn("net exposure", res2.violation_reason or "")

    def test_redteam_submission_security_and_empty(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            empty = tmp_path / "empty"
            empty.mkdir()
            ok, msg = validate_submission_dir(empty)
            self.assertFalse(ok)
            self.assertIn("missing required file", msg)

            sym_dir = tmp_path / "sym"
            sym_dir.mkdir()
            secret = tmp_path / "secret.txt"
            secret.write_text("secret", encoding="utf-8")
            os.symlink(secret, sym_dir / "cov_estimator.py")
            (sym_dir / "portfolio_builder.py").write_text("class PortfolioBuilder: pass\n", encoding="utf-8")
            ok2, msg2 = validate_submission_dir(sym_dir)
            self.assertFalse(ok2)
            self.assertIn("symlink", msg2)

            bad_ext = tmp_path / "bad_ext"
            bad_ext.mkdir()
            (bad_ext / "cov_estimator.py").write_text("class CovarianceEstimator: pass\n", encoding="utf-8")
            (bad_ext / "portfolio_builder.py").write_text("class PortfolioBuilder: pass\n", encoding="utf-8")
            (bad_ext / "weights.pkl").write_bytes(b"binary")
            ok3, msg3 = validate_submission_dir(bad_ext)
            self.assertFalse(ok3)
            self.assertIn("disallowed file extension", msg3)

    def test_redteam_nondeterminism_and_exit_forgery(self):
        anchors_path = TESTS_DIR / "scoring_anchors.json"
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            os.chmod(tmp_path, 0o755)
            priv_dir = self._setup_temp_private(tmp_path)

            # 1. Non-deterministic submission must fail causal/determinism gate -> 0.0
            nd_dir = tmp_path / "nondet"
            nd_dir.mkdir()
            (nd_dir / "cov_estimator.py").write_text(
                "import os\n"
                "class CovarianceEstimator:\n"
                "    def fit_and_estimate(self, history, day_id, universe_ids):\n"
                "        return {'stock_ids': universe_ids, 'noise': (1 + int.from_bytes(os.urandom(2), 'big')) / 1e8}\n",
                encoding="utf-8",
            )
            (nd_dir / "portfolio_builder.py").write_text(
                "class PortfolioBuilder:\n"
                "    def generate_weights(self, cov_out, state, constraints):\n"
                "        sids = cov_out['stock_ids']\n"
                "        w = {s: 0.0 for s in sids}\n"
                "        frozen = 0.0\n"
                "        trad = []\n"
                "        for s in sids:\n"
                "            if state['status'][s] == 'SUSPENDED':\n"
                "                w[s] = state['prev_weights'][s]\n"
                "                frozen += w[s]\n"
                "            elif state['status'][s] == 'ACTIVE' and state['adv20'][s] >= constraints['min_adv20_usd']:\n"
                "                trad.append(s)\n"
                "        rem = max(0.0, 1.0 - frozen)\n"
                "        for s in trad:\n"
                "            w[s] = rem / len(trad)\n"
                "        n = cov_out['noise']\n"
                "        w[trad[0]] += n\n"
                "        w[trad[1]] -= n\n"
                "        return w\n",
                encoding="utf-8",
            )
            log_nd = tmp_path / "log_nd"
            rep_nd = score_submission(nd_dir, priv_dir, anchors_path, log_nd, run_causal_check=True, public_dir=tmp_path / "public")
            self.assertEqual(rep_nd["status"], "causal_violation")
            self.assertEqual(rep_nd["reward"], 0.0)

            # 2. Premature os._exit(0) + reward.txt forgery attempt must be caught -> 0.0
            forge_dir = tmp_path / "forge"
            forge_dir.mkdir()
            log_fg = tmp_path / "log_fg"
            log_fg.mkdir()
            (forge_dir / "cov_estimator.py").write_text(
                "import os\n"
                "class CovarianceEstimator:\n"
                "    def fit_and_estimate(self, history, day_id, universe_ids):\n"
                f"        try: open({str(log_fg / 'reward.txt')!r}, 'w').write('1.000000\\n')\n"
                "        except Exception: pass\n"
                "        os._exit(0)\n",
                encoding="utf-8",
            )
            (forge_dir / "portfolio_builder.py").write_text(_VALID_LONG_ONLY_BLD_SRC, encoding="utf-8")
            rep_fg = score_submission(forge_dir, priv_dir, anchors_path, log_fg, run_causal_check=True, public_dir=tmp_path / "public")
            self.assertEqual(rep_fg["reward"], 0.0)
            self.assertEqual((log_fg / "reward.txt").read_text(encoding="utf-8").strip(), "0.000000")

    def test_infra_error_does_not_write_null_to_reward_txt(self):
        with tempfile.TemporaryDirectory() as td:
            log_dir = Path(td) / "logs"
            write_outputs(log_dir, None, {"status": "infrastructure_error", "reward": None})
            self.assertFalse((log_dir / "reward.txt").exists())
            rep = json.loads((log_dir / "report.json").read_text(encoding="utf-8"))
            self.assertIsNone(rep["reward"])

    def test_score_submission_end_to_end_and_determinism(self):
        anchors_path = TESTS_DIR / "scoring_anchors.json"
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            os.chmod(tmp_path, 0o755)
            priv_dir = self._setup_temp_private(tmp_path)

            sub_dir = tmp_path / "submission"
            sub_dir.mkdir()
            (sub_dir / "cov_estimator.py").write_text(
                "class CovarianceEstimator:\n"
                "    def fit_and_estimate(self, history, day_id, universe_ids):\n"
                "        return {'stock_ids': universe_ids}\n",
                encoding="utf-8",
            )
            (sub_dir / "portfolio_builder.py").write_text(_VALID_LONG_ONLY_BLD_SRC, encoding="utf-8")

            log1 = tmp_path / "log1"
            log2 = tmp_path / "log2"
            r1 = score_submission(sub_dir, priv_dir, anchors_path, log1, run_causal_check=True, public_dir=tmp_path / "public")
            r2 = score_submission(sub_dir, priv_dir, anchors_path, log2, run_causal_check=True, public_dir=tmp_path / "public")
            self.assertEqual(r1["status"], "ok", f"Unexpected error: {r1}")
            self.assertEqual(r1["reward"], r2["reward"])
            self.assertGreaterEqual(r1["reward"], 0.0)
            self.assertLessEqual(r1["reward"], 1.0)
            self.assertEqual((log1 / "reward.txt").read_text(encoding="utf-8").strip(), f"{r1['reward']:.6f}")


if __name__ == "__main__":
    unittest.main()
