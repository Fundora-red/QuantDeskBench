"""Install a validated release or audited view and frozen calibration into the Harbor package (v1.4.0)."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shutil
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def _ignore_vanished_metadata(function, path, error):
    if not isinstance(error, FileNotFoundError):
        raise error


def _copy_verified(job):
    source, target, expected = job
    shutil.copyfile(source, target)
    with target.open('rb') as handle:
        actual = hashlib.file_digest(handle, 'sha256').hexdigest()
    if actual != expected:
        raise ValueError(f'assembled copy hash mismatch: {target}')


def _scoring_from_calibration(c: dict) -> dict:
    return {
        'version': c.get('version', '1.4.0'),
        'horizon_ms': c.get('horizon_ms', 6000),
        'target': c.get('target', 'level1_queue_weighted_microprice_return_bps_6s'),
        'gain_epsilon': c.get('gain_epsilon', 1e-12),
        'reward_curve': c['reward_curve'],
        'baseline_name': c.get('baseline_name', c['baseline']['kind']),
        'baseline': c['baseline'],
    }


def assemble(release, calibration=None, overwrite=False):
    release = Path(release)
    # Support both view layout (`public/` + `private/`) and flat release layout (`train/`, `validation/`, `test/`)
    if (release / 'public').is_dir() and (release / 'private').is_dir():
        pub_src = release / 'public'
        priv_src = release / 'private'
        inv = priv_src / 'inventory.json'
        cal_path = Path(calibration) if calibration else (priv_src / 'calibration.json')
    else:
        pub_src = release
        priv_src = release
        inv = release / 'inventory.json'
        if not calibration:
            raise ValueError('calibration path required for flat release directory')
        cal_path = Path(calibration)

    c = json.loads(cal_path.read_text())
    if c.get('status') != 'frozen' or hashlib.sha256(inv.read_bytes()).hexdigest() != c['inventory_sha256']:
        raise ValueError('unfrozen or mismatched calibration/inventory')
    inventory = json.loads(inv.read_text())
    if inventory.get('formal_eligible') is False:
        raise ValueError('refusing to assemble development-only data')

    public_rel = Path('data/public')
    private_rel = Path('data/private')
    # Publish data first and seals last. A failed copy never replaces the published task.
    published = [
        public_rel / 'train',
        public_rel / 'validation',
        private_rel / 'test',
        public_rel / 'scoring.json',
        private_rel / 'inventory.json',
        private_rel / 'calibration.json',
    ]
    if any((ROOT / rel).exists() for rel in published) and not overwrite:
        raise ValueError('refuse overwrite of assembled data without --overwrite')
    sources = []
    for row in inventory['files']:
        rel = Path(row['path'])
        if rel.is_absolute() or '..' in rel.parts:
            raise ValueError('invalid path')
        part = row['partition']
        if part not in ('train', 'validation', 'test') or rel.parts[0] != part:
            raise ValueError('invalid partition path')
        base = pub_src if part in ('train', 'validation') else priv_src
        sources.append((base / rel, rel, part, row['sha256']))

    history = ROOT / 'data/history'
    history.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix='assembly-staging-', dir=history))
    for rel in published:
        target = stage / rel
        (target.parent if rel.suffix == '.json' else target).mkdir(parents=True, exist_ok=True)
    transfers = []
    for source, rel, part, digest in sources:
        target = stage / (private_rel if part == 'test' else public_rel) / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        transfers.append((source, target, digest))
    print(f'Copying {len(transfers)} files into staged directories; every copy is hash-verified', flush=True)
    with ThreadPoolExecutor(max_workers=6) as pool:
        for count, _ in enumerate(pool.map(_copy_verified, transfers), 1):
            if count % 100 == 0 or count == len(transfers):
                print(f'Copied and hash-verified {count}/{len(transfers)} files', flush=True)
    shutil.copyfile(inv, stage / private_rel / 'inventory.json')
    shutil.copyfile(cal_path, stage / private_rel / 'calibration.json')
    (stage / public_rel / 'scoring.json').write_text(
        json.dumps(_scoring_from_calibration(c), indent=2, allow_nan=False) + '\n'
    )

    if any((ROOT / rel).exists() for rel in published):
        archive = Path(tempfile.mkdtemp(prefix='pre-assembly-', dir=history))
        for rel in published:
            old = ROOT / rel
            if old.exists():
                target = archive / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                old.rename(target)
        print(f'Previous assembled directories archived to {archive}', flush=True)
    for rel in published:
        target = ROOT / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        (stage / rel).rename(target)
    shutil.rmtree(stage, onexc=_ignore_vanished_metadata)
    print('Published all verified data directories and seals', flush=True)
    print(
        json.dumps(
            {
                'status': 'assembled',
                'version': c.get('version'),
                'files_assembled': len(inventory['files']),
                'dates': inventory.get('dates'),
            },
            indent=2,
        )
    )


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('release')
    p.add_argument('calibration', nargs='?', default=None)
    p.add_argument('--overwrite', action='store_true')
    a = p.parse_args()
    assemble(a.release, a.calibration, overwrite=a.overwrite)
