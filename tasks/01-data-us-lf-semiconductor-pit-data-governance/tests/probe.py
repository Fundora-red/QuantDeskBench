from sklearn.linear_model import Ridge

assert Ridge().fit([[1], [2]], [1, 2]).predict([[3]])[0] > 0
import argparse
import os
import socket
from pathlib import Path

parser = argparse.ArgumentParser()
for name in ("input-dir", "as-of", "output-dir"):
    parser.add_argument("--" + name)
args = parser.parse_args()
assert os.getuid() == 10001
assert not any(
    Path(path).exists() for path in ("/tests", "/proc", "/logs", "/solution", "/app/submission")
)
assert not os.access(args.input_dir, os.W_OK)
try:
    socket.socket()
except PermissionError:
    pass
else:
    raise RuntimeError("Socket created in scoring sandbox")
import pyarrow as pa
import pyarrow.parquet as pq

pq.write_table(pa.table({"code": ["sandbox_ok"]}), Path(args.output_dir) / "checks.parquet")
