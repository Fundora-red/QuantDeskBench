#!/usr/bin/env python3
"""Per-trial offline Unix-socket validator. State and labels never mount into the agent.

Twenty accepted connections, including invalid submissions, are reserved durably before
processing. Restarting this process cannot reset usage. No client-supplied identity/quota.
"""
import argparse
import base64
import json
import os
from pathlib import Path, PurePosixPath
import socketserver
import sqlite3
import tempfile
import time
import traceback

from grade import evaluate_task, _preflight_sandbox, _verify_seals
from sandbox import InvalidSubmission

QUOTA = 20
MAX_REQUEST = 24 * 1024 * 1024
MAX_BYTES = 16 * 1024 * 1024


def initialize_state(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE queries (id INTEGER PRIMARY KEY AUTOINCREMENT, accepted_at REAL NOT NULL)')
        db.execute('CREATE TABLE policy (quota INTEGER NOT NULL CHECK(quota=20))')
        db.execute('INSERT INTO policy VALUES (20)')


def connect_state(path):
    # mode=rw prevents accidental fresh counters after missing/deleted state.
    db = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=rw', uri=True, timeout=30)
    if db.execute('SELECT quota FROM policy').fetchall() != [(QUOTA,)]:
        db.close()
        raise RuntimeError('Invalid trusted validation policy')
    return db


def reserve_query(path):
    with connect_state(path) as db:
        db.execute('BEGIN IMMEDIATE')
        used = db.execute('SELECT count(*) FROM queries').fetchone()[0]
        if used >= QUOTA:
            return None
        db.execute('INSERT INTO queries(accepted_at) VALUES (?)', (time.time(),))
        return used + 1


def unpack_submission(request, root):
    if not isinstance(request, dict) or set(request) != {'files'}:
        raise InvalidSubmission('Only the files field is accepted; identity, quota and data paths are server-owned')
    files = request['files']
    if not isinstance(files, dict) or not 1 <= len(files) <= 128:
        raise InvalidSubmission('Expected 1..128 submission files')
    total = 0
    for name, encoded in files.items():
        if not isinstance(name, str):
            raise InvalidSubmission("Filename must be text")
        path = PurePosixPath(name)
        if (not name or len(name) > 256 or path.is_absolute() or '..' in path.parts
                or str(path) != name or '\\' in name or path.suffix not in ('.py', '.json', '.md', '.txt')):
            raise InvalidSubmission('Invalid submission filename')
        if not isinstance(encoded, str):
            raise InvalidSubmission('File content must be base64 text')
        try:
            content = base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError) as exc:
            raise InvalidSubmission('Invalid base64') from exc
        total += len(content)
        if total > MAX_BYTES:
            raise InvalidSubmission('Submission exceeds 16 MiB')
        dest = root / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(30)
        try:
            seq = reserve_query(self.server.state_path)
            raw = self.rfile.readline(MAX_REQUEST + 1) if seq is not None else b""
            if seq is None:
                result = {'status': 'quota_exhausted', 'reward': None, 'queries_used': QUOTA,
                          'queries_remaining': 0}
            else:
                try:
                    if len(raw) > MAX_REQUEST or not raw.endswith(b'\n'):
                        raise InvalidSubmission('Request too large or incomplete')
                    request = json.loads(raw)
                    with tempfile.TemporaryDirectory(prefix='validation-upload-') as tmp:
                        unpack_submission(request, Path(tmp))
                        scored = evaluate_task(Path(tmp), self.server.tests_dir, strict=True, split='validation')
                    # Aggregate metrics only. Do not return arbitrary candidate output or per-point labels.
                    result = {k: scored[k] for k in ('status', 'reward', 'components', 'metrics',
                                                     'subscores_unweighted', 'alpha_score', 'gates', 'version', 'evaluation_split')}
                except (InvalidSubmission, json.JSONDecodeError, UnicodeError, TimeoutError):
                    result = {'status': 'failed', 'reward': 0.0, 'reason': 'Invalid submission or request'}
                except Exception:
                    traceback.print_exc()  # trusted service logs; not agent-visible
                    result = {'status': 'invalid', 'reward': None, 'reason': 'Trusted validation failure; contact runner'}
                result.update(queries_used=seq, queries_remaining=QUOTA - seq)
        except Exception:
            traceback.print_exc()
            result = {'status': 'invalid', 'reward': None, 'reason': 'Trusted quota state unavailable'}
        try:
            self.wfile.write((json.dumps(result, allow_nan=False) + '\n').encode())
        except (OSError, ValueError):
            pass


class Server(socketserver.UnixStreamServer):
    request_queue_size = 32


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--state', type=Path, default=Path('/state/queries.sqlite'))
    p.add_argument('--socket', type=Path, default=Path('/run/validation/service.sock'))
    p.add_argument('--initialize', action='store_true', help='Trusted runner only; refuses existing state')
    args = p.parse_args()
    if args.initialize:
        initialize_state(args.state)
        return
    args.socket.parent.mkdir(parents=True, exist_ok=True)
    ready = args.socket.parent / "ready"
    ready.unlink(missing_ok=True)
    args.socket.unlink(missing_ok=True)
    with connect_state(args.state) as db:
        if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise RuntimeError('Quota database integrity failure')
    tests = Path(__file__).resolve().parent
    cfg = json.loads((tests / 'scoring.json').read_text())
    _verify_seals(tests, cfg, split="validation")
    _preflight_sandbox(cfg['task_id'], True, tests / 'tools/worker.py')
    args.socket.parent.mkdir(parents=True, exist_ok=True)
    args.socket.unlink(missing_ok=True)
    with Server(str(args.socket), Handler) as server:
        os.chmod(args.socket, 0o666)
        server.state_path, server.tests_dir = args.state, tests
        ready.write_text(Path('/proc/self/stat').read_text().split()[21])
        print('Validation service ready', flush=True)
        server.serve_forever()


if __name__ == '__main__':
    main()
