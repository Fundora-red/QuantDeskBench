#!/bin/bash
set -euo pipefail
mkdir -p /app/submission
here=$(dirname "$0")
cp "$here"/{financial,guides,research,solve,source}.py /app/submission/
