#!/bin/sh
set -eu
src="$(cd "$(dirname "$0")" && pwd)"
out="${1:-/app/submission}"
inputs="${INPUT_DIR:-/data/input_files}"
test -d "$inputs/train" && test -d "$inputs/validation" || { echo 'Supply train and validation under INPUT_DIR' >&2; exit 1; }
mkdir -p "$out"
cp "$src/model.py" "$src/train.py" "$src/research.md" "$out/"
python3 -B "$out/train.py" --train "$inputs/train" --validation "$inputs/validation" --out "$out/weights.json"
