"""Public subprocess harness. Use with a submission you trust."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import threading
import time

import pyarrow.parquet as pq

from portfolio import SubmissionFailure, predict
from replay import SubmissionPolicy, capture_stderr, date_files


def arguments(parser):
    workspace = Path(__file__).resolve().parent.parent
    default_history = Path("/data/agent") if workspace == Path("/app") else workspace / "data/agent"
    parser.add_argument("--history", type=Path, default=default_history)
    parser.add_argument("--submission", type=Path, default=workspace / "submission")


def public_history(history):
    return date_files(history)


def submission_hash(directory):
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            raise SubmissionFailure(f"submission symlink: {path.relative_to(directory)}")
        if path.is_file() and "__pycache__" not in path.parts:
            digest.update(str(path.relative_to(directory)).encode() + b"\0")
            with path.open("rb") as source:
                digest.update(hashlib.file_digest(source, "sha256").digest())
    return digest.hexdigest()


def staged_history(files, start, target):
    target.mkdir()
    for date, file in files.items():
        if date < start:
            (target / file.name).symlink_to(file.resolve())
    if not any(target.iterdir()):
        raise ValueError("no training history before the first decision")
    return target


@contextmanager
def subprocess_policy(directory, history, writable, error_log=None):
    entry = directory.resolve() / "run.py"
    if not entry.is_file():
        raise SubmissionFailure(f"missing submission entry {entry}")
    env = dict(os.environ, TMPDIR=str(writable), PYTHONDONTWRITEBYTECODE="1")
    env.update(dict.fromkeys(("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"), "1"))
    process = subprocess.Popen(
        [sys.executable, "-u", str(entry), "--history", str(history)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd=writable, env=env, start_new_session=True,
    )
    tail = bytearray()
    reader = threading.Thread(target=capture_stderr, args=(process.stderr.fileno(), tail), daemon=True)
    reader.start()
    try:
        yield SubmissionPolicy(process, time.monotonic())
        process.stdin.close()
        try:
            code = process.wait(timeout=5)
        except subprocess.TimeoutExpired as exc:
            raise SubmissionFailure("submission did not exit within five seconds of EOF") from exc
        if code:
            raise SubmissionFailure(f"submission exited with code {code}")
        if select.select([process.stdout.fileno()], [], [], 0)[0] and process.stdout.read(1):
            raise SubmissionFailure("extra output after the final decision")
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()
        process.stdin.close()
        process.stdout.close()
        reader.join(timeout=1)
        process.stderr.close()
        if tail and error_log is not None:
            error_log.write_bytes(tail)


def check_directive(path, policy):
    table = pq.read_table(path)
    return predict(table, policy(path))
