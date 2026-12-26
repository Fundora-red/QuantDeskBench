"""Public evaluation & submission contract checker (v1.4.0).

Validates:
1. Submission file layout, size/count bounds, link prohibition, and required files
   (`model.py`, `train.py`, `weights.json`, `research.md`).
2. Clean-room deterministic training reconstruction (`train.py --input <train> --out weights.json`
   in isolated Python `-I -B` with `PYTHONHASHSEED=0`) and validation prediction agreement (<= 1e-10).
3. Validation MSE & primary accuracy gain against the frozen competitive public baseline (NOT a security sandbox).
"""
import argparse
import json
import math
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
from models import predict_day
from core import HORIZON_MS, map_gain, quantile

ALLOWED_SUFFIXES = ('.py', '.json', '.jsonl', '.md', '.txt')
MAX_FILES = 128
MAX_BYTES = 8 * 1024 * 1024


def check_submission_tree(root: Path, require_rebuild_files: bool = True) -> list[str]:
    warnings = []
    if root.is_symlink() or not root.is_dir():
        raise SystemExit(f'submission error: {root} must be a regular directory (not symlink)')
    total = count = 0
    for p in root.rglob('*'):
        s = p.lstat()
        if stat.S_ISDIR(s.st_mode):
            continue
        if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1:
            raise SystemExit(f'submission error: links or special files forbidden: {p.relative_to(root)}')
        if p.name.startswith('._'):
            continue
        count += 1
        total += s.st_size
        if '__pycache__' in p.relative_to(root).parts:
            continue
        if p.suffix not in ALLOWED_SUFFIXES:
            raise SystemExit(
                f'submission error: unsupported file extension {p.relative_to(root)} '
                f'(only {ALLOWED_SUFFIXES} allowed in /app/submission)'
            )
    if count > MAX_FILES or total > MAX_BYTES:
        raise SystemExit(f'submission error: file count ({count}/{MAX_FILES}) or size ({total}/{MAX_BYTES}) exceeded')
    if not (root / 'model.py').is_file():
        raise SystemExit('submission error: model.py missing')
    if require_rebuild_files:
        if not (root / 'train.py').is_file() or not (root / 'weights.json').is_file():
            raise SystemExit('submission error: train.py and weights.json are required in /app/submission')
        try:
            content = (root / 'weights.json').read_bytes()
            json.loads(content, parse_constant=lambda x: (_ for _ in ()).throw(ValueError('nonfinite weights')))
        except Exception as exc:
            raise SystemExit(f'submission error: weights.json must be valid finite JSON ({exc})')
    if not (root / 'research.md').is_file():
        raise SystemExit('submission error: research.md is required')
    return warnings


def run_worker_day(worker_path: Path, submission_dir: Path, observations: list[dict]) -> list[dict]:
    payload = [{'op': 'initialize', 'id': 0, 'config': {'horizon_ms': HORIZON_MS}}]
    payload += [{'op': 'predict', 'id': i + 1, 'observation': o} for i, o in enumerate(observations)]
    env = {'PATH': os.environ.get('PATH', '/usr/local/bin:/usr/bin:/bin'), 'PYTHONHASHSEED': '0'}
    result = subprocess.run(
        [sys.executable, '-I', '-B', str(worker_path), str(submission_dir)],
        input=''.join(json.dumps(x) + '\n' for x in payload),
        text=True,
        capture_output=True,
        timeout=300,
        env=env,
    )
    if result.returncode:
        raise SystemExit(f'worker execution failed (rc={result.returncode}):\n{result.stderr[-1000:]}')
    replies = [json.loads(x) for x in result.stdout.splitlines()]
    if len(replies) != len(payload) or not replies[0].get('ok'):
        raise SystemExit(f'invalid worker initialize/protocol response:\n{result.stderr[-1000:]}')
    return replies


def main():
    p = argparse.ArgumentParser()
    p.add_argument('submission')
    p.add_argument('--train', required=True)
    p.add_argument('--validation', required=True)
    p.add_argument('--skip-rebuild', action='store_true', help='Skip clean-room train.py rebuild check')
    a = p.parse_args()
    submission = Path(a.submission).resolve()
    train_dir = Path(a.train).resolve()
    val_dir = Path(a.validation).resolve()

    warnings = check_submission_tree(submission, require_rebuild_files=not a.skip_rebuild)
    train_files = sorted(f for f in train_dir.glob('*.json') if not f.name.startswith('.'))
    val_files = sorted(f for f in val_dir.glob('*.json') if not f.name.startswith('.'))
    if not train_files or not val_files:
        raise SystemExit('real public data unavailable')

    worker_path = Path(__file__).with_name('worker.py')
    scoring = json.loads((train_dir.parent / 'scoring.json').read_text())
    base = scoring['baseline']
    eps = float(scoring.get('gain_epsilon', 1e-12))
    curve = scoring['reward_curve']

    # Evaluate submitted artifact on validation
    sessions = []
    excluded_sessions = []
    orig_preds_by_file: dict[str, list[tuple[bool, float]]] = {}
    for f in val_files:
        d = json.loads(f.read_text())
        replies = run_worker_day(worker_path, submission, d['observations'])
        base_preds = predict_day(base, d['observations'])
        losses = []
        base_losses = []
        valid = 0
        day_preds = []
        for i, (y, b_pred, r) in enumerate(zip(d['labels'], base_preds, replies[1:])):
            if r.get('id') != i + 1:
                raise SystemExit('wrong response order')
            raw_v = r.get('prediction')
            ok = ('prediction' in r) and type(raw_v) in (int, float) and math.isfinite(raw_v) and abs(raw_v) <= 1e6
            v = float(raw_v) if ok else 0.0
            day_preds.append((ok, v))
            if y is None:
                continue
            valid += int(ok)
            losses.append((v - y) ** 2)
            base_losses.append((b_pred - y) ** 2)
        orig_preds_by_file[f.name] = day_preds
        if not losses:
            excluded_sessions.append(d['session_id'])
            continue
        mse = sum(losses) / len(losses)
        base_mse = sum(base_losses) / len(base_losses)
        sessions.append({
            'session_id': d['session_id'],
            'valid': valid,
            'n': len(losses),
            'mse': mse,
            'baseline_mse': base_mse,
            'gain_vs_baseline': (base_mse - mse) / max(base_mse, eps),
        })

    rebuild_status = 'skipped'
    if not a.skip_rebuild:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            rebuilt_sub = tmp_path / 'submission'
            shutil.copytree(
                submission,
                rebuilt_sub,
                ignore=shutil.ignore_patterns('__pycache__', 'weights.json', '._*'),
            )
            scratch = tmp_path / 'scratch'
            scratch.mkdir()
            out_weights = scratch / 'weights.json'
            env = {'PATH': os.environ.get('PATH', '/usr/local/bin:/usr/bin:/bin'), 'PYTHONHASHSEED': '0'}
            tr_proc = subprocess.run(
                [
                    sys.executable,
                    '-I',
                    '-B',
                    str(rebuilt_sub / 'train.py'),
                    '--input',
                    str(train_dir),
                    '--out',
                    str(out_weights),
                ],
                cwd=str(scratch),
                text=True,
                capture_output=True,
                timeout=600,
                env=env,
            )
            if tr_proc.returncode != 0 or not out_weights.is_file():
                raise SystemExit(
                    f'rebuild gate failed: train.py exited with rc={tr_proc.returncode} '
                    f'(note: verifier runs Python standard library ONLY with PYTHONHASHSEED=0):\n'
                    f'{tr_proc.stderr[-1500:]}'
                )
            st = out_weights.lstat()
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > MAX_BYTES:
                raise SystemExit('rebuild gate failed: rebuilt weights.json is not a regular file <= 8 MiB')
            content = out_weights.read_bytes()
            try:
                json.loads(content, parse_constant=lambda x: (_ for _ in ()).throw(ValueError('nonfinite weights')))
            except Exception as exc:
                raise SystemExit(f'rebuild gate failed: rebuilt weights.json is not valid finite JSON ({exc})')
            (rebuilt_sub / 'weights.json').write_bytes(content)

            for f in val_files:
                d = json.loads(f.read_text())
                replies = run_worker_day(worker_path, rebuilt_sub, d['observations'])
                orig_day = orig_preds_by_file[f.name]
                for idx, ((ok_a, val_a), r) in enumerate(zip(orig_day, replies[1:])):
                    raw_b = r.get('prediction')
                    ok_b = ('prediction' in r) and type(raw_b) in (int, float) and math.isfinite(raw_b) and abs(raw_b) <= 1e6
                    val_b = float(raw_b) if ok_b else 0.0
                    if ok_a != ok_b or (ok_a and abs(val_a - val_b) > 1e-10):
                        raise SystemExit(
                            f'rebuild gate failed on {f.name} obs#{idx}: '
                            f'submitted prediction ({val_a}) != rebuilt prediction ({val_b}) beyond 1e-10'
                        )
            rebuild_status = 'passed'

    if not sessions:
        raise SystemExit('validation has no valid labels')
    gains = [s['gain_vs_baseline'] for s in sessions]
    q25 = quantile(gains, 0.25)
    coverage = sum(s['valid'] for s in sessions) / sum(s['n'] for s in sessions)
    mean_gain = sum(gains) / len(gains)
    mapped_pred = map_gain(mean_gain, curve)
    report = {
        'status': 'ok',
        'meaning': 'Engineering checks passed; validation diagnostics cover seen securities only and are not hidden reward.',
        'baseline_kind': base['kind'],
        'gain_epsilon': eps,
        'coverage': coverage,
        'mean_gain_vs_baseline': mean_gain,
        'mapped_prediction_diagnostic': mapped_pred,
        'public_seen_reward_diagnostic': 0.10 * coverage + 0.90 * mapped_pred,
        'q25_gain_vs_baseline_diagnostic': q25,
        'mean_mse': sum(s['mse'] for s in sessions) / len(sessions),
        'mean_baseline_mse': sum(s['baseline_mse'] for s in sessions) / len(sessions),
        'excluded_zero_label_sessions': excluded_sessions,
        'rebuild_check': rebuild_status,
        'warnings': warnings,
        'validation_sessions': len(sessions),
        'positive_gain_sessions': sum(1 for s in sessions if s['gain_vs_baseline'] > 0),
        'sessions': sessions,
    }
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
