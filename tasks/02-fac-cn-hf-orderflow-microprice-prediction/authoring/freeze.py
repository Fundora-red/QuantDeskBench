"""Freeze competitive baseline, gain_epsilon, and C^1 reward curve using public train/validation for baseline and a fixed reward standard (v1.4.0)."""
import argparse
import hashlib
import json
from pathlib import Path
import statistics
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'environment/tools'), str(ROOT / 'solution')]
from core import REWARD_STANDARD_ANCHOR, HORIZON_MS, build_c1_reward_curve, quantile
from models import BASELINE_KINDS, fit, predict_day
from ref_lib import evaluate_reference_day_predictions, fit_reference

BASELINE_SELECTION_RULE = (
    'Maximize public-validation equal-weighted relative MSE gain vs zero baseline '
    'with train-derived gain_epsilon = max(1e-6, 0.10 * q05(train_day_zero_mse)); '
    'ties within 1e-12 break toward simpler earlier model in BASELINE_KINDS.'
)


def compute_train_gain_epsilon(train_days: list[dict]) -> float:
    zero_mses = []
    for d in train_days:
        ys = [y * y for y in d['labels'] if y is not None]
        if ys:
            zero_mses.append(statistics.fmean(ys))
    if not zero_mses:
        raise ValueError('no valid labels in training days')
    return max(1e-6, 0.10 * quantile(zero_mses, 0.05))


def select_best_baseline(errors_by_model: dict[str, list[float]], gain_epsilon: float) -> tuple[str, dict[str, float]]:
    zero_errs = errors_by_model['zero']
    gains_vs_zero = {}
    best_name = BASELINE_KINDS[0]
    best_score = -float('inf')
    for kind in BASELINE_KINDS:
        mean_g = statistics.fmean(
            (z - m) / max(z, gain_epsilon) for z, m in zip(zero_errs, errors_by_model[kind])
        )
        gains_vs_zero[kind] = mean_g
        if mean_g > best_score + 1e-12:
            best_score = mean_g
            best_name = kind
    return best_name, gains_vs_zero


def public_scoring_payload(calibration: dict) -> dict:
    return {
        'version': calibration['version'],
        'horizon_ms': calibration['horizon_ms'],
        'target': calibration['target'],
        'gain_epsilon': calibration['gain_epsilon'],
        'reward_curve': calibration['reward_curve'],
        'baseline_name': calibration['baseline_name'],
        'baseline': calibration['baseline'],
    }


def freeze(release, out, development=False):
    release = Path(release)
    out = Path(out)
    if out.exists():
        raise ValueError('freeze output already exists')
    inventory = json.loads((release / 'inventory.json').read_text())
    if inventory.get('formal_eligible') is False and not development:
        raise ValueError('development data cannot freeze a formal scoring rule')
    # Never read hidden test data here.
    train_files = sorted(p for p in (release / 'train').glob('*.json') if not p.name.startswith('.'))
    val_files = sorted(p for p in (release / 'validation').glob('*.json') if not p.name.startswith('.'))
    if not train_files or not val_files:
        raise ValueError('missing development data')

    train_days = [json.loads(p.read_text()) for p in train_files]
    gain_epsilon = compute_train_gain_epsilon(train_days)

    baselines = {kind: fit(train_days, kind) for kind in BASELINE_KINDS}
    ref_model = fit_reference(train_days)

    errors_by_model = {k: [] for k in (*BASELINE_KINDS, 'reference')}
    for vp in val_files:
        d = json.loads(vp.read_text())
        if not any(y is not None for y in d['labels']):
            continue
        for kind, mdl in baselines.items():
            preds = predict_day(mdl, d['observations'])
            losses = [(p - y) ** 2 for p, y in zip(preds, d['labels']) if y is not None]
            errors_by_model[kind].append(statistics.fmean(losses))
        ref_preds = evaluate_reference_day_predictions(ref_model, d['observations'])
        ref_losses = [(p - y) ** 2 for p, y in zip(ref_preds, d['labels']) if y is not None]
        errors_by_model['reference'].append(statistics.fmean(ref_losses))

    if not errors_by_model['reference']:
        raise ValueError('empty validation split')

    baseline_name, baseline_ladder_vs_zero = select_best_baseline(errors_by_model, gain_epsilon)
    base_errs = errors_by_model[baseline_name]
    gains = [(b - r) / max(b, gain_epsilon) for r, b in zip(errors_by_model['reference'], base_errs)]
    anchor = statistics.fmean(gains)
    q25_diag = quantile(gains, 0.25)
    pos_days = sum(v > 0.0 for v in gains)
    if anchor <= 0.0 or pos_days <= len(gains) / 2:
        raise ValueError('reference has no positive reproducible validation increment; research gate blocked')

    reward_curve = build_c1_reward_curve(REWARD_STANDARD_ANCHOR)
    near_zero_days = sum(1 for b in base_errs if b < gain_epsilon)

    files = {
        str(p.relative_to(release)): hashlib.sha256(p.read_bytes()).hexdigest()
        for part in ('train', 'validation')
        for p in sorted((release / part).glob('*.json'))
        if not p.name.startswith('.')
    }
    record = {
        'status': 'development-only' if development else 'frozen',
        'version': '1.4.0',
        'horizon_ms': HORIZON_MS,
        'target': 'level1_queue_weighted_microprice_return_bps_6s',
        'baseline_selection_rule': BASELINE_SELECTION_RULE,
        'baseline_candidates': list(BASELINE_KINDS),
        'baseline_validation_gain_vs_zero': baseline_ladder_vs_zero,
        'baseline_name': baseline_name,
        'baseline': baselines[baseline_name],
        'gain_epsilon': gain_epsilon,
        'reward_curve': reward_curve,
        'require_rebuild': True,
        'validation_reference_mean_gain': anchor,
        'validation_reference_q25_gain_diagnostic': q25_diag,
        'validation_positive_days': pos_days,
        'validation_total_days': len(gains),
        'validation_near_zero_denominator_days': near_zero_days,
        'validation_near_zero_denominator_fraction': near_zero_days / len(gains),
        'validation_reference_gains': gains,
        'validation_mean_mse': {k: statistics.fmean(v) for k, v in errors_by_model.items()},
        'validation_errors': errors_by_model,
        'public_files': files,
        'inventory_sha256': hashlib.sha256((release / 'inventory.json').read_bytes()).hexdigest(),
    }
    out.write_text(json.dumps(record, indent=2, allow_nan=False) + '\n')
    return record


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('release')
    p.add_argument('out')
    p.add_argument('--development', action='store_true')
    a = p.parse_args()
    print(json.dumps(freeze(a.release, a.out, a.development), indent=2))
