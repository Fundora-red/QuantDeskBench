"""Fit the causal microstructure reference model from public training days only."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ref_lib import fit_reference


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--input', required=True)
    p.add_argument('--out', required=True)
    a = p.parse_args()
    files = sorted(f for f in Path(a.input).glob('*.json') if not f.name.startswith('.'))
    if not files:
        raise SystemExit('no public training data; reference training blocked')
    model = fit_reference(json.loads(f.read_text()) for f in files)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(model, sort_keys=True, allow_nan=False) + '\n')


if __name__ == '__main__':
    main()
