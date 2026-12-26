"""Offline verifier, chroot with no verifier files, one blank job per call."""

import json
import os
import re
import resource
import shutil
import subprocess
import tempfile
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from views import write_prefix

HERE = Path(__file__).resolve().parent
JAIL = Path("/candidate-root")
UID = 10001


class Invalid(Exception):
    pass


def files(path):
    if not path.is_dir() or path.is_symlink():
        raise Invalid("missing_submission")
    result = list(path.iterdir())
    if len(result) > 64 or not {"solve.py", "research.py"} <= {f.name for f in result}:
        raise Invalid("invalid_entrypoints")
    for f in result:
        if (
            not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*\.(py|md|txt|json)", f.name)
            or f.is_symlink()
            or not f.is_file()
            or f.stat().st_nlink != 1
        ):
            raise Invalid("invalid_file")
    if sum(f.stat().st_size for f in result) > 8 * 1024**2:
        raise Invalid("submission_too_large")
    return result


def setup():
    if os.geteuid() != 0 or not Path("/.dockerenv").is_file():
        raise RuntimeError("isolated verifier container required")
    JAIL.mkdir(mode=0o755, exist_ok=False)
    (JAIL / "usr").mkdir()
    for part in ("usr/local", "usr/lib", "lib", "lib64"):
        path = Path("/") / part
        if path.exists():
            if path.is_symlink():
                (JAIL / part).symlink_to(os.readlink(path))
            else:
                shutil.copytree(path, JAIL / part, symlinks=True)
    for name in ("sandbox_entry.py", "reader.py"):
        shutil.copyfile(HERE / name, JAIL / name)
        (JAIL / name).chmod(0o444)
    (JAIL / "jobs").mkdir()
    data, status = invoke([HERE / "probe.py"], "probe.py", "2000-01-01 00:00:00", {}, [], {})
    if status != "ok" or data.get("checks") != [{"code": "sandbox_ok"}]:
        raise RuntimeError("isolation or parquet smoke test failed: " + status)


def write_table(path, rows):
    pq.write_table(
        pa.table({k: [r.get(k) for r in rows] for k in sorted(set().union(*(r.keys() for r in rows)))})
        if rows
        else pa.table(
            {k: pa.array([], type=pa.string()) for k in ("issuer_id", "fiscal_period", "basis")}
        ),
        path,
    )


def invoke(submission, script, cutoff, raw, targets, schema, structured=None):
    with tempfile.TemporaryDirectory(dir=JAIL / "jobs") as tmp:
        root = Path(tmp)
        root.chmod(0o755)
        for folder in ("code", "data", "out"):
            (root / folder).mkdir(mode=0o755)
        for f in submission:
            shutil.copyfile(f, root / "code" / f.name)
            (root / "code" / f.name).chmod(0o444)
        data = root / "data"
        (data / "schema.json").write_text(json.dumps(schema))
        if structured is None:
            requested = sorted({t["issuer_id"] for t in targets})
            pq.write_table(
                pa.table({"issuer_id": pa.array(requested, type=pa.string())}), data / "targets.parquet"
            )
            if script == "solve.py":
                write_prefix(data / "input.zip", raw)
        else:
            write_table(data / "targets.parquet", targets)
            for key in ("guidance", "pit_panel", "facts"):
                write_table(data / (key + ".parquet"), structured[key])
        for f in data.iterdir():
            f.chmod(0o444)
        data.chmod(0o555)
        out = root / "out"
        os.chown(out, UID, UID)
        out.chmod(0o700)

        def enter():
            os.chroot(JAIL)
            os.chdir("/jobs/" + root.name)
            os.setgroups([])
            os.setgid(UID)
            os.setuid(UID)
            for k, v in [
                (resource.RLIMIT_CPU, 45),
                (resource.RLIMIT_AS, 3072 << 20),
                (resource.RLIMIT_FSIZE, 32 << 20),
                (resource.RLIMIT_NOFILE, 64),
            ]:
                resource.setrlimit(k, (v, v))

        def run(args, stdout):
            return subprocess.run(
                ["/usr/local/bin/python3", "-I", "-B", "/sandbox_entry.py", *args],
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=subprocess.DEVNULL,
                timeout=55,
                check=False,
                preexec_fn=enter,
                env=dict(
                    LANG="C.UTF-8",
                    OPENBLAS_NUM_THREADS="1",
                    OMP_NUM_THREADS="1",
                    MKL_NUM_THREADS="1",
                    NUMEXPR_NUM_THREADS="1",
                    TMPDIR="out",
                    LD_LIBRARY_PATH="/usr/local/lib",
                ),
            )

        try:
            result = run(
                ["code/" + script, "--input-dir", "data", "--as-of", cutoff, "--output-dir", "out"],
                subprocess.DEVNULL,
            )
            if result.returncode:
                return {}, f"exit_{result.returncode}"
            with tempfile.TemporaryFile() as stream:
                if run(["/reader.py"], stream).returncode:
                    return {}, "invalid_parquet"
                stream.seek(0)
                rows = dict(json.loads(line) for line in stream)
                return rows, "ok"
        except subprocess.TimeoutExpired:
            return {}, "candidate_timeout"
        except (ValueError, RecursionError):
            return {}, "invalid_table"
