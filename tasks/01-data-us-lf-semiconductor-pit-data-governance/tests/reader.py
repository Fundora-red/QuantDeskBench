"""Decode untrusted Parquet only inside a fresh unprivileged candidate jail."""

import json
from pathlib import Path

import pyarrow.parquet as pq

for name in ("predictions", "facts", "guidance", "checks", "pit_panel"):
    p = Path("out", name + ".parquet")
    if p.is_file() and not p.is_symlink() and p.stat().st_size <= 16 * 1024**2:
        try:
            file = pq.ParquetFile(p)
            if file.metadata.num_rows > 100000 or file.metadata.num_columns > 80:
                continue
            rows = file.read(use_threads=False).to_pylist()
            if any(
                type(v) not in (str, int, float, type(None), bool) or (type(v) == int and abs(v) > 10**15)
                for r in rows
                for v in r.values()
            ):
                continue
            print(json.dumps([name, rows], allow_nan=False, separators=(",", ":")))
        except (ValueError, TypeError, OSError, OverflowError):
            continue
