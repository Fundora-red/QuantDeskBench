#!/usr/bin/env python3
"""Upload a submission to the offline trusted validator; quota is server-owned."""
import argparse
import base64
import json
from pathlib import Path
import socket
import stat


def collect(root):
    if root.is_symlink() or not root.is_dir():
        raise ValueError('Submission must be a regular directory')
    files, size = {}, 0
    for path in sorted(root.rglob('*')):
        if path.name.startswith('._') or '__pycache__' in path.parts:
            continue
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('Symlinks, hardlinks and special files are forbidden')
        if path.suffix not in ('.py', '.json', '.md', '.txt'):
            raise ValueError('Unsupported file extension: ' + path.name)
        size += info.st_size
        if size > 16 * 1024 * 1024 or len(files) >= 128:
            raise ValueError('Submission exceeds 128 files or 16 MiB')
        files[path.relative_to(root).as_posix()] = base64.b64encode(path.read_bytes()).decode('ascii')
    return {'files': files}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('submission', nargs='?', type=Path, default=Path('/app/submission'))
    args = p.parse_args()
    request = (json.dumps(collect(args.submission), separators=(',', ':')) + '\n').encode()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(3600)
            conn.connect('/run/validation/service.sock')
            conn.sendall(request)
            with conn.makefile('rb') as response:
                raw = response.readline(1024 * 1024)
        result = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise SystemExit('VALIDATION_UNAVAILABLE: trusted runner must mount the service socket; no local fallback. ' + str(exc))
    print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
    if result['status'] == 'quota_exhausted':
        raise SystemExit(3)
    if result['status'] == 'invalid':
        raise SystemExit(2)


if __name__ == '__main__':
    main()
