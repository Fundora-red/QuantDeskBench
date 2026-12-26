#!/usr/bin/env bash
set -euo pipefail

source_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
install -d /app/submission
install -m 0644 "$source_dir/run.py" /app/submission/run.py
