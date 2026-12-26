#!/usr/bin/env python3
"""Fail-closed sandbox controller and training-rebuild verifier for Level-2 tasks.

In verifier containers (strict=True, the default), enforces Linux chroot('/sandbox'),
unprivileged UID/GID 10001, resource limits, and seccomp syscall filtering via worker.py.
Never silently downgrades to unisolated execution when strict=True.
"""
import hashlib
import json
import os
from pathlib import Path
import resource
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid


class InfrastructureError(RuntimeError):
    """Raised when the grading environment or sealed data is faulty (never scored as 0)."""


class InvalidSubmission(ValueError):
    """Raised when a candidate submission violates structural, safety, or rebuild rules."""


ALLOWED_EXTENSIONS = (".py", ".json", ".md", ".txt")
MAX_SUBMISSION_FILES = 128
MAX_SUBMISSION_BYTES = 16 * 1024 * 1024
MAX_IPC_LINE_BYTES = 256 * 1024


def validate_submission(root, required_files=("model.py", "research.md")):
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise InvalidSubmission("Missing regular submission directory")
    total_bytes = 0
    file_count = 0
    for p in root.rglob("*"):
        if p.name.startswith("._"):
            continue
        st = p.lstat()
        if stat.S_ISDIR(st.st_mode):
            if stat.S_ISLNK(st.st_mode):
                raise InvalidSubmission("Directory symlinks forbidden")
            continue
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise InvalidSubmission("Symlinks, hardlinks, or special files forbidden: " + p.name)
        file_count += 1
        total_bytes += st.st_size
        rel_parts = p.relative_to(root).parts
        if "__pycache__" in rel_parts:
            continue
        if p.suffix not in ALLOWED_EXTENSIONS:
            raise InvalidSubmission("Disallowed file extension in submission: " + p.name)
    if file_count > MAX_SUBMISSION_FILES or total_bytes > MAX_SUBMISSION_BYTES:
        raise InvalidSubmission("Submission exceeds file count or byte size limit")
    for req in required_files:
        target = root / req
        if not target.is_file() or target.is_symlink():
            raise InvalidSubmission("Missing required submission file: " + req)
    research_text = (root / "research.md").read_text(encoding="utf-8", errors="replace").strip()
    if len(research_text) < 20:
        raise InvalidSubmission("research.md is empty or placeholder stub")


class SandboxSession:
    def __init__(self, submission, step_timeout=2.0, training=False, strict=True, worker_path=None):
        validate_submission(submission)
        self.step_timeout = float(step_timeout)
        self.strict = bool(strict)
        self.pending = b""
        self.dead = False
        self.counter = 0
        self._temp_host_dir = None

        ignore_names = ["__pycache__", "._*"]
        if training:
            ignore_names.append("weights.json")

        if self.strict:
            if os.geteuid() != 0 or not Path("/sandbox/usr/local/bin/python").exists():
                raise InfrastructureError("Strict isolated verifier container (/sandbox chroot as root) required")
            self.job_dir = Path("/sandbox/jobs") / uuid.uuid4().hex
            self.job_dir.mkdir(parents=True, mode=0o755)
            code_dir = self.job_dir / "submission"
            shutil.copytree(submission, code_dir, ignore=shutil.ignore_patterns(*ignore_names))
            for p in [code_dir, *code_dir.rglob("*")]:
                os.chown(p, 0, 0)
                p.chmod(0o555 if p.is_dir() else 0o444)
            scratch_dir = self.job_dir / "scratch"
            scratch_dir.mkdir(mode=0o700)
            os.chown(scratch_dir, 10001, 10001)
            inside_prefix = "/jobs/" + self.job_dir.name

            as_limit = (3072 if training else 1536) * 1024 * 1024

            def _restrict():
                os.chroot("/sandbox")
                os.chdir(inside_prefix + "/scratch")
                os.setgroups([])
                os.setgid(10001)
                os.setuid(10001)
                resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
                resource.setrlimit(resource.RLIMIT_AS, (as_limit, as_limit))
                resource.setrlimit(resource.RLIMIT_FSIZE, (16 * 1024 * 1024, 16 * 1024 * 1024))
                resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
                resource.setrlimit(resource.RLIMIT_CPU, (600, 600))

            cmd = [
                "/usr/local/bin/python", "-I", "-B", "/worker.py",
                inside_prefix + "/submission",
                "train" if training else "serve",
            ]
            env = {
                "PATH": "/usr/local/bin:/usr/bin",
                "LD_LIBRARY_PATH": "/usr/local/lib",
                "LEVEL2_SANDBOX": "1",
                "LEVEL2_SCRATCH_DIR": inside_prefix + "/scratch",
                "PYTHONHASHSEED": "0",
            }
            preexec = _restrict
            cwd = None
        else:
            self._temp_host_dir = Path(tempfile.mkdtemp(prefix="level2-dev-box-"))
            self.job_dir = self._temp_host_dir
            code_dir = self.job_dir / "submission"
            shutil.copytree(submission, code_dir, ignore=shutil.ignore_patterns(*ignore_names))
            for p in [code_dir, *code_dir.rglob("*")]:
                p.chmod(0o555 if p.is_dir() else 0o444)
            scratch_dir = self.job_dir / "scratch"
            scratch_dir.mkdir(mode=0o700)
            w_path = Path(worker_path) if worker_path else Path(__file__).with_name("worker.py")
            cmd = [
                sys.executable, "-I", "-B", str(w_path.resolve()),
                str(code_dir),
                "train" if training else "serve",
            ]
            env = {
                "PATH": "/usr/bin:/bin:/usr/local/bin",
                "LEVEL2_SCRATCH_DIR": str(scratch_dir.resolve()),
                "PYTHONHASHSEED": "0",
            }
            preexec = None
            cwd = str(scratch_dir)

        try:
            self.proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=env,
                cwd=cwd,
                preexec_fn=preexec,
                start_new_session=True,
                close_fds=True,
            )
        except Exception as exc:
            self._cleanup_dirs()
            raise InfrastructureError("Failed to launch sandbox worker: " + str(exc)) from exc

        os.set_blocking(self.proc.stdin.fileno(), False)
        self.selector = selectors.DefaultSelector()
        self.selector.register(self.proc.stdout, selectors.EVENT_READ)

    def request(self, message, timeout=None):
        if self.dead:
            return None
        limit = self.step_timeout if timeout is None else float(timeout)
        self.counter += 1
        envelope = dict(message)
        envelope["id"] = self.counter
        payload = (json.dumps(envelope, allow_nan=False, separators=(",", ":")) + "\n").encode("utf-8")
        fd_in = self.proc.stdin.fileno()
        fd_out = self.proc.stdout.fileno()
        deadline = time.monotonic() + limit
        sent = 0
        try:
            while sent < len(payload):
                if time.monotonic() > deadline:
                    raise TimeoutError("IPC write timeout")
                try:
                    sent += os.write(fd_in, payload[sent:])
                except BlockingIOError:
                    time.sleep(0.0005)
            while b"\n" not in self.pending:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not self.selector.select(remaining):
                    raise TimeoutError("IPC read timeout")
                chunk = os.read(fd_out, 16384)
                if not chunk:
                    raise ValueError("Worker exited unexpectedly")
                self.pending += chunk
                if len(self.pending) > MAX_IPC_LINE_BYTES:
                    raise ValueError("Oversized worker response")
            line, self.pending = self.pending.split(b"\n", 1)
            answer = json.loads(line.decode("utf-8"))
            if not isinstance(answer, dict) or answer.get("id") != self.counter:
                raise ValueError("IPC sequence mismatch")
            return answer
        except (OSError, ValueError, TimeoutError):
            self.dead = True
            self.stop()
            return None

    def stop(self):
        if self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except OSError:
                pass
        try:
            self.proc.wait(timeout=2.0)
        except Exception:
            pass

    def _cleanup_dirs(self):
        target = self.job_dir
        if target and target.exists():
            for p in [target, *target.rglob("*")]:
                try:
                    if not p.is_symlink():
                        p.chmod(0o700 if p.is_dir() else 0o600)
                except OSError:
                    pass
            shutil.rmtree(target, ignore_errors=True)

    def close(self):
        self.stop()
        try:
            self.selector.close()
        except Exception:
            pass
        for pipe in (self.proc.stdin, self.proc.stdout):
            try:
                pipe.close()
            except Exception:
                pass
        self._cleanup_dirs()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()


def verify_training_rebuild(
    submission,
    public_train_dir,
    public_val_dir,
    compare_fn,
    strict=True,
    train_timeout=600.0,
):
    """If submission contains weights.json, rebuild it from scratch using train.py and verify prediction equivalence."""
    submission = Path(submission)
    weights_path = submission / "weights.json"
    train_script = submission / "train.py"
    if not weights_path.exists() and not train_script.exists():
        return {"rebuilt": False, "mode": "rule_or_nonparametric"}
    if weights_path.exists() and not train_script.exists():
        raise InvalidSubmission("weights.json submitted without reproducible train.py")
    if train_script.exists() and not weights_path.exists():
        raise InvalidSubmission("train.py submitted without frozen weights.json")

    if strict:
        sandbox_train_dir = "/public_train"
        sandbox_val_dir = "/public_validation"
        if not Path("/sandbox" + sandbox_train_dir).is_dir():
            raise InfrastructureError("Missing /sandbox/public_train in verifier container")
    else:
        sandbox_train_dir = str(Path(public_train_dir).resolve())
        sandbox_val_dir = str(Path(public_val_dir).resolve())

    with SandboxSession(submission, step_timeout=train_timeout, training=True, strict=strict) as box:
        ans = box.request(
            {
                "op": "train",
                "train_dir": sandbox_train_dir,
                "validation_dir": sandbox_val_dir,
                "out_file": "weights.json",
            },
            timeout=train_timeout,
        )
        if not ans or ans.get("ok") is not True:
            raise InvalidSubmission("Training rebuild failed inside isolated sandbox")
        rebuilt_file = box.job_dir / "scratch" / "weights.json"
        try:
            st = rebuilt_file.lstat()
        except OSError as exc:
            raise InvalidSubmission("train.py did not produce weights.json") from exc
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > 8 * 1024 * 1024:
            raise InvalidSubmission("Rebuilt weights.json violates file safety or size limits")
        rebuilt_bytes = rebuilt_file.read_bytes()
        try:
            json.loads(
                rebuilt_bytes.decode("utf-8"),
                parse_constant=lambda x: (_ for _ in ()).throw(ValueError("Non-finite constant in weights.json")),
            )
        except Exception as exc:
            raise InvalidSubmission("Rebuilt weights.json is not valid finite JSON") from exc

    with tempfile.TemporaryDirectory(prefix="level2-rebuild-cmp-") as tmp:
        rebuilt_sub = Path(tmp) / "submission"
        shutil.copytree(submission, rebuilt_sub, ignore=shutil.ignore_patterns("__pycache__", "._*"))
        (rebuilt_sub / "weights.json").write_bytes(rebuilt_bytes)
        comparison = compare_fn(submission, rebuilt_sub)
    return {
        "rebuilt": True,
        "rebuilt_sha256": hashlib.sha256(rebuilt_bytes).hexdigest(),
        **comparison,
    }
