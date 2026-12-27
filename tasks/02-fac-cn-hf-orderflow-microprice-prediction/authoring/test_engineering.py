"""Synthetic fixtures ONLY. Never used as financial data or release evidence."""
import hashlib
import json
import math
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [
    str(ROOT / 'authoring'),
    str(ROOT / 'environment/tools'),
    str(ROOT / 'tests'),
    str(ROOT / 'solution'),
]
from assemble import assemble
from build_level2_view import select_universe_zero_lookahead
from core import (
    HORIZON_MS,
    build_c1_reward_curve,
    interpolate,
    labeled,
    map_gain,
    microprice,
    observations,
    score,
)
from freeze import freeze
from models import BaselineState, fit, predict, predict_day
from prepare import prepare
from public_check import check_submission_tree
from ref_lib import CausalFeatureState, evaluate_reference_day_predictions, fit_reference
from sandbox import InvalidSubmission, validate_submission


def fixture():
    return [
        {
            'ts_ms': 34200000 + i * 1000,
            'seq': i + 1,
            'kind': 'quote',
            'bid': 100 + i * 0.01,
            'ask': 100.02 + i * 0.01,
            'bid_size': 100 + i * 10,
            'ask_size': 110,
        }
        for i in range(16)
    ]


class Engineering(unittest.TestCase):
    def test_horizon_is_6s_for_3s_l2_snapshots(self):
        self.assertEqual(HORIZON_MS, 6000)

    def test_causal_price_activity_gate(self):
        state = CausalFeatureState()

        def observation(offset, price=100.0):
            return {
                'ts_ms': 40200000 + offset,
                'session_end_ms': 41400000,
                'book': {'bid': price, 'ask': price + 0.02, 'bid_size': 100, 'ask_size': 100},
                'quote_age_ms': 0,
                'events': [],
            }

        self.assertEqual(state.step(observation(0))[-1], 1.0)
        self.assertEqual(state.step(observation(10000))[-1], 1.0)
        self.assertAlmostEqual(state.step(observation(30000))[-1], math.exp(-1.0))
        self.assertEqual(state.step(observation(31000, 100.01))[-1], 1.0)
        state.reset()
        self.assertEqual(state.step(observation(60000))[-1], 1.0)

    def test_assembled_partition_isolation_and_tamper_rejection(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            release = root / 'release'
            inventory = {'formal_eligible': True, 'files': []}
            for part in ('train', 'validation', 'test'):
                (release / part).mkdir(parents=True)
                f = release / part / 'day.json'
                f.write_text(json.dumps({'partition': part}))
                inventory['files'].append({
                    'path': f'{part}/day.json',
                    'partition': part,
                    'sha256': hashlib.sha256(f.read_bytes()).hexdigest(),
                })
            inv = release / 'inventory.json'
            inv.write_text(json.dumps(inventory))
            calibration = release / 'calibration.json'
            calibration.write_text(json.dumps({
                'status': 'frozen',
                'version': '1.4.0',
                'horizon_ms': 6000,
                'inventory_sha256': hashlib.sha256(inv.read_bytes()).hexdigest(),
                'gain_epsilon': 0.25,
                'reward_curve': build_c1_reward_curve(0.05),
                'baseline_name': 'zero',
                'baseline': {'kind': 'zero'},
            }))
            package = root / 'package'
            with patch('assemble.ROOT', package):
                assemble(release, calibration)
                self.assertFalse((package / 'data/public/test').exists())
                self.assertEqual(
                    (package / 'data/private/test/day.json').read_bytes(),
                    (release / 'test/day.json').read_bytes(),
                )
                scoring_pub = json.loads((package / 'data/public/scoring.json').read_text())
                self.assertIn('reward_curve', scoring_pub)
                self.assertNotIn('stability_knots', scoring_pub)
                published = package / 'data/public/train/day.json'
                original = published.read_bytes()
                (release / 'train/day.json').write_text('tampered')
                with self.assertRaises(ValueError):
                    assemble(release, calibration, overwrite=True)
                self.assertEqual(published.read_bytes(), original)

    def test_expanded_50_stock_universe_train_only_selection(self):
        symbols = [f'{prefix}{i:03d}.SZ' for prefix in ('000', '002', '300') for i in range(22)]
        dates = ['20260901', '20260902']
        calls = []
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            for date in dates:
                for symbol in symbols:
                    (root / date / symbol).mkdir(parents=True)

            def continuity(reader, path):
                calls.append(path.parent.name)
                return 2390

            def list_symbols(dataset_root, date, market_suffix):
                self.assertEqual(date, dates[0])
                self.assertEqual(market_suffix, '.SZ')
                return list(reversed(symbols))

            sdk = SimpleNamespace(list_symbols=list_symbols, iter_snapshots=None)
            with patch('build_level2_view._window_quote_continuity_seconds', continuity):
                seen, unseen, meta = select_universe_zero_lookahead(sdk, root, dates)
            self.assertEqual(len(seen), 25)
            self.assertEqual(len(unseen), 25)
            self.assertEqual(len(set(seen)), 25)
            self.assertEqual(len(set(unseen)), 25)
            self.assertFalse(set(seen) & set(unseen))
            self.assertEqual(set(calls), set(dates))
            self.assertEqual(meta['seen_per_bucket'], {'main_000_001': 8, 'sme_002_003': 8, 'chinext_300_301': 9})
            self.assertEqual(meta['unseen_per_bucket'], {'main_000_001': 8, 'sme_002_003': 8, 'chinext_300_301': 9})
            # A missing training day disqualifies the stock cleanly.
            victim = seen[0]
            (root / dates[1] / victim).rmdir()
            with patch('build_level2_view._window_quote_continuity_seconds', continuity):
                seen2, unseen2, _ = select_universe_zero_lookahead(sdk, root, dates)
            self.assertNotIn(victim, seen2 + unseen2)

    def test_label_6s_queue_weighted_microprice(self):
        ev = fixture()
        d = labeled(ev)
        # i=0 -> bid=100.00, ask=100.02, bsz=100, asz=110
        # i=6 (t+6000ms) -> bid=100.06, ask=100.08, bsz=160, asz=110
        mp0 = (100.00 * 110 + 100.02 * 100) / (100 + 110)
        mp6 = (100.06 * 110 + 100.08 * 160) / (160 + 110)
        self.assertAlmostEqual(microprice(d['observations'][0]['book']), mp0)
        self.assertAlmostEqual(d['labels'][0], 10000.0 * (mp6 / mp0 - 1.0))
        # Last 6 observations have no t+6s inside fixture
        self.assertTrue(all(y is None for y in d['labels'][-6:]))
        self.assertIsNotNone(d['labels'][-7])

    def test_future_invariance(self):
        e = fixture()
        a = observations(e)
        e[-1]['bid'] = 900
        e[-1]['ask'] = 901
        self.assertEqual(
            [o for o in a if o['ts_ms'] < 34215000],
            [o for o in observations(e) if o['ts_ms'] < 34215000],
        )

    def test_duplicate_order(self):
        e = fixture()
        e[1]['seq'] = e[0]['seq']
        with self.assertRaises(ValueError):
            observations(e)

    def test_stale_and_session(self):
        e = fixture()[:1]
        self.assertEqual(len(observations(e)), 4)
        e[0]['ts_ms'] = 41399000
        self.assertTrue(all(y is None for y in labeled(e)['labels']))

    def test_invalid_quote(self):
        e = fixture()
        e[0]['bid'] = float('nan')
        with self.assertRaises(ValueError):
            observations(e)

    def test_reference_and_competitive_baseline_replay_consistency(self):
        d = labeled(fixture())
        # Inject an interior None label to ensure null-label observations still advance causal state
        d_with_null = dict(d)
        d_with_null['labels'] = list(d['labels'])
        d_with_null['labels'][2] = None

        with self.assertRaises(ValueError):
            fit([d], 'reference')

        mdl_base = fit([d_with_null], 'orderflow_state_ridge')
        preds_day = predict_day(mdl_base, d_with_null['observations'])
        st = BaselineState(tau_s=mdl_base['tau_s'])
        preds_step = [predict(mdl_base, o, state=st) for o in d_with_null['observations']]
        self.assertEqual(preds_day, preds_step)
        self.assertEqual(len(preds_day), len(d_with_null['observations']))

        a = fit_reference([d_with_null])
        b = fit_reference([d_with_null])
        self.assertEqual(a, b)
        preds_ref = evaluate_reference_day_predictions(a, d_with_null['observations'])
        self.assertEqual(len(preds_ref), len(d_with_null['observations']))
        self.assertTrue(all(math.isfinite(v) for v in preds_ref))

    def test_c1_reward_curve_continuity_monotonicity_and_near_zero_floor(self):
        curve = build_c1_reward_curve(0.05)
        A, B = curve['A'], curve['B']
        # Continuity at 0, A, B
        self.assertEqual(map_gain(-0.1, curve), 0.0)
        self.assertEqual(map_gain(0.0, curve), 0.0)
        self.assertAlmostEqual(map_gain(A - 1e-12, curve), map_gain(A + 1e-12, curve), places=9)
        self.assertAlmostEqual(map_gain(B - 1e-12, curve), map_gain(B + 1e-12, curve), places=9)
        self.assertAlmostEqual(map_gain(0.05, curve), 0.55, places=12)
        # First-derivative C^1 smoothness across knots A and B
        h = 1e-8
        d_left_A = (map_gain(A, curve) - map_gain(A - h, curve)) / h
        d_right_A = (map_gain(A + h, curve) - map_gain(A, curve)) / h
        self.assertAlmostEqual(d_left_A, d_right_A, places=5)
        d_left_B = (map_gain(B, curve) - map_gain(B - h, curve)) / h
        d_right_B = (map_gain(B + h, curve) - map_gain(B, curve)) / h
        self.assertAlmostEqual(d_left_B, d_right_B, places=5)
        # Strict monotonicity for g > 0 & bounded below 1.0
        grid = [0.0, 0.002, 0.01, A, 0.035, 0.05, B, 0.08, 0.15, 0.30]
        vals = [map_gain(g, curve) for g in grid]
        for lo, hi in zip(vals, vals[1:]):
            self.assertLess(lo, hi)
        self.assertLess(vals[-1], 1.0)

        # Equal predictions to baseline ALWAYS yield gain=0 & research_score=0 even when B_d < epsilon!
        cal = {'gain_epsilon': 1.0, 'reward_curve': curve}
        res_eq = score(
            [(g, [0.01, -0.01], [0.02, -0.02], [0.02, -0.02], [True, True]) for g in ('seen', 'unseen')],
            cal,
        )
        self.assertEqual(res_eq['mean_gain'], 0.0)
        self.assertAlmostEqual(res_eq['reward'], 0.10, places=12)
        self.assertEqual(res_eq['diagnostics']['near_zero_denominator_days'], 2)

    def test_partial_score(self):
        curve = build_c1_reward_curve(0.50)
        c = {'gain_epsilon': 0.01, 'reward_curve': curve}

        def run(p, valid):
            return score([(g, [1.0, 1.0], p, [0.0, 0.0], valid) for g in ('seen', 'unseen')], c)['reward']

        self.assertAlmostEqual(run([0.0, 0.0], [True, True]), 0.1)
        self.assertGreater(run([0.5, 0.5], [True, True]), 0.1)
        self.assertGreater(run([1.0, 1.0], [True, True]), run([0.5, 0.5], [True, True]))
        self.assertEqual(run([1.0, 1.0], [False, False]), 0.0)
        with self.assertRaises(ValueError):
            interpolate(0.1, [[0.0, 0.0], [0.0, 1.0]])

    def test_submission_links_and_jsonl_whitelist(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root / 'model.py').symlink_to('/etc/passwd')
            with self.assertRaises(InvalidSubmission):
                validate_submission(root)

        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root / 'model.py').write_text('class Model: pass\n')
            (root / 'train.py').write_text('pass\n')
            (root / 'weights.json').write_text('{"w": 0.0}\n')
            (root / 'research.md').write_text('# notes\n')
            (root / 'experiments.jsonl').write_text('{"id": 1, "val_gain": 0.02}\n')
            validate_submission(root)
            check_submission_tree(root)

    def test_python_cache_ignored(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root / 'model.py').write_text('class Model: pass')
            (root / '__pycache__').mkdir()
            (root / '__pycache__/model.cpython-312.pyc').write_bytes(b'cache')
            validate_submission(root)

    def test_cache_symlink_rejected(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root / 'model.py').write_text('class Model: pass')
            (root / '__pycache__').mkdir()
            (root / '__pycache__/data').symlink_to('/etc/passwd')
            with self.assertRaises(InvalidSubmission):
                validate_submission(root)

    def test_development_cannot_freeze_formal_scores(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root / 'inventory.json').write_text('{"formal_eligible":false}')
            with self.assertRaises(ValueError):
                freeze(root, root / 'calibration.json')

    def test_release_refuses_synthetic(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / 'manifest.json'
            p.write_text('{"synthetic":true}')
            with self.assertRaises(ValueError):
                prepare(p, Path(t) / 'release')


class ReleaseTests(unittest.TestCase):
    def test_unlimited_agent(self):
        import tomllib
        task = tomllib.loads((ROOT/'task.toml').read_text())
        self.assertEqual(task['task']['version'], '1.4.0')
        self.assertFalse({'max_turns','timeout_sec'} & (task['metadata'].keys() | task['agent'].keys()))

    def test_prompt_boundaries(self):
        text = (ROOT/'instruction.md').read_text()
        self.assertIn('public development set', text)
        self.assertNotRegex(
            text,
            r'(?i)(?<!\d)(?:991|496|495)(?!\d)|20\s*个交易日|25\s*只未见|2026-'
            r'|\b(?:20|twenty)[ -]+trading[ -]+days?\b'
            r'|\b(?:25|twenty[- ]five)[ -]+(?:previously[ -]+)?unseen\b',
        )
        self.assertIn('an unlimited number of times', text)

    def test_shadow_reset_and_execution(self):
        state = CausalFeatureState()
        book = dict(bid=10., ask=10.03, bid_size=1000, ask_size=1000)
        events = [dict(ts_ms=500, kind='order', price=10.01, qty=200, side='B'),
                  dict(ts_ms=600, kind='order', price=10.03, qty=100, side='B'),
                  dict(ts_ms=610, kind='trade', price=10.03, qty=100, side='B')]
        state.step(dict(ts_ms=1000, session_end_ms=10000, book=book, quote_age_ms=1000, events=events))
        self.assertEqual(state.inside[0][10.01], 200)
        self.assertEqual(state.post_quote_a_delta, -100)
        obs = dict(ts_ms=12000, session_end_ms=20000, book=book, quote_age_ms=0, events=[])
        self.assertEqual(state.step(obs), CausalFeatureState().step(obs))
        self.assertEqual(state.inside, [{}, {}])


if __name__ == '__main__':
    unittest.main()
