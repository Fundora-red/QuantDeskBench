"""Launch a low-privilege submission from a trusted grader with line-based JSON IPC.

The caller must create a dedicated output directory owned by SUBMISSION_UID:SUBMISSION_GID
with mode 0700. The submission user must not be able to modify existing files outside that directory.
Keep grading assets in a root-only directory and dependencies and inputs read-only.
Use a separate container per submission with no network or grading service sockets.
POSIX permissions govern truncate on ABI 1 and metadata operations on all ABIs.
On ABI 1, links and renames must stay within the same parent directory.
"""

from __future__ import annotations

import ctypes
import json
import os
import stat
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

SUBMISSION_UID = 65534
SUBMISSION_GID = 65534

_PROTECTED = (Path("/grader"), Path("/tests"), Path("/logs/verifier"))
_RUNTIME = (
    "/bin",
    "/lib",
    "/lib64",
    "/usr/bin",
    "/usr/lib",
    "/usr/lib64",
    "/usr/local/bin",
    "/usr/local/lib",
    "/usr/local/lib64",
    "/usr/share/locale",
    "/usr/share/zoneinfo",
    "/etc/ld.so.cache",
    "/etc/localtime",
    "/etc/passwd",
    "/dev/null",
    "/dev/urandom",
)
_BASE_ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "TZ": "UTC"}
_THREAD_ENV = (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "BLIS_NUM_THREADS",
)

_CREATE_RULESET = 444
_ADD_RULE = 445
_RESTRICT_SELF = 446
_CREATE_RULESET_VERSION = 1
_RULE_PATH_BENEATH = 1
_PR_SET_NO_NEW_PRIVS = 38

_EXECUTE = 1 << 0
_WRITE_FILE = 1 << 1
_READ_FILE = 1 << 2
_READ_DIR = 1 << 3
_REMOVE_DIR = 1 << 4
_REMOVE_FILE = 1 << 5
_MAKE_DIR = 1 << 7
_MAKE_REG = 1 << 8
_REFER = 1 << 13
_TRUNCATE = 1 << 14
_ABI_1_FILESYSTEM = (1 << 13) - 1
_READ = _READ_FILE | _READ_DIR
_OUTPUT = _READ | _WRITE_FILE | _REMOVE_DIR | _REMOVE_FILE | _MAKE_DIR | _MAKE_REG


class SubmissionLaunchError(RuntimeError):
    """The grader could not isolate or launch the specified program."""


class _PathBeneath(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


def popen_submission(
    command: Sequence[str | Path],
    *,
    output_dir: str | Path,
    data_dirs: Sequence[str | Path] = (),
    submission_dir: str | Path = "/app/submission",
    runtime_paths: Sequence[str | Path] = (),
    stdin: int = subprocess.DEVNULL,
    stdout: int = subprocess.PIPE,
    stderr: int = subprocess.PIPE,
    text: bool = False,
    threads: int = 1,
) -> subprocess.Popen:
    """Return a Popen instance after dropping privileges and calling exec.

    The caller handles timeouts, process cleanup, and scoring. The trusted
    grader supplies paths. Use runtime_paths for trusted IPC entry points or
    extra dependencies. The output directory supports regular files and subdirectories.
    Use PIPE or DEVNULL for standard streams. stderr can also go to stdout.
    A separate pipe reports isolation and exec errors so the caller receives
    the submission's exit code.
    """
    if isinstance(command, (str, Path)) or not command:
        raise ValueError("command must be a nonempty argument sequence")
    standard_streams = (subprocess.PIPE, subprocess.DEVNULL)
    if stdin not in standard_streams or stdout not in standard_streams or stderr not in (
        *standard_streams, subprocess.STDOUT,
    ):
        raise ValueError("use PIPE or DEVNULL, or STDOUT for stderr")
    if type(threads) is not int or threads < 1:
        raise ValueError("threads must be a positive integer")
    config = json.dumps(
        [
            os.fspath(submission_dir),
            os.fspath(output_dir),
            [os.fspath(path) for path in data_dirs],
            [os.fspath(path) for path in runtime_paths],
            [os.fspath(arg) for arg in command],
            threads,
        ],
    )

    launcher = Path(__file__).resolve()
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, "rb") as status:
        try:
            process = subprocess.Popen(
                [sys.executable, "-I", "-S", str(launcher), str(write_fd), config],
                stdin=stdin,
                stdout=stdout,
                stderr=stderr,
                text=text,
                cwd="/",
                env=_BASE_ENV,
                close_fds=True,
                pass_fds=(write_fd,),
                start_new_session=True,
            )
        except OSError as error:
            raise SubmissionLaunchError(f"starting submission launcher: {error}") from error
        finally:
            os.close(write_fd)
        result = status.read()
    if result != b"+":
        process.communicate()
        details = result.removeprefix(b"+").decode(errors="replace")
        raise SubmissionLaunchError(details or f"submission launcher exited ({process.returncode})")
    return process


def _syscall(libc: ctypes.CDLL, number: int, *args) -> int:
    result = libc.syscall(number, *args)
    if result < 0:
        error = ctypes.get_errno()
        raise OSError(error, f"Landlock syscall {number}: {os.strerror(error)}")
    return result


def _restrict_paths(readable: dict[Path, int], output: Path) -> None:
    if sys.platform != "linux" or os.uname().machine not in ("x86_64", "aarch64"):
        raise OSError("submission isolation requires Linux x86_64 or aarch64")
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.argtypes = [ctypes.c_long]
    libc.syscall.restype = ctypes.c_long
    version = _syscall(libc, _CREATE_RULESET, None, ctypes.c_size_t(0), _CREATE_RULESET_VERSION)
    if version < 1:
        raise OSError(f"unsupported Landlock ABI {version}")

    handled = _ABI_1_FILESYSTEM
    if version >= 2:
        handled |= _REFER
    if version >= 3:
        handled |= _TRUNCATE
    writable = _OUTPUT | (handled & (_REFER | _TRUNCATE))
    ruleset = ctypes.c_uint64(handled)
    rules_fd = _syscall(libc, _CREATE_RULESET, ctypes.byref(ruleset), ctypes.c_size_t(8), 0)
    try:
        for path, access in (*readable.items(), (output, writable)):
            fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            try:
                if not stat.S_ISDIR(os.fstat(fd).st_mode):
                    access &= ~_READ_DIR
                rule = _PathBeneath(access, fd)
                _syscall(libc, _ADD_RULE, rules_fd, _RULE_PATH_BENEATH, ctypes.byref(rule), 0)
            finally:
                os.close(fd)
        if libc.prctl(_PR_SET_NO_NEW_PRIVS, ctypes.c_ulong(1), 0, 0, 0) != 0:
            error = ctypes.get_errno()
            raise OSError(error, f"setting no_new_privs: {os.strerror(error)}")
        _syscall(libc, _RESTRICT_SELF, rules_fd, 0)
    finally:
        os.close(rules_fd)


def _launch(status_fd: int) -> None:
    # Popen closed every other inherited descriptor above fd 2.
    os.set_inheritable(status_fd, False)
    submission_arg, output_arg, data_args, runtime_args, command, threads = json.loads(sys.argv[2])
    if os.geteuid() != 0:
        raise OSError("submission launcher must start as root")

    submission = Path(submission_arg).resolve(strict=True)
    output = Path(output_arg).resolve(strict=True)
    data_dirs = [Path(path).resolve(strict=True) for path in data_args]
    runtime = [Path(path).resolve(strict=True) for path in runtime_args]
    runtime.extend(Path(path).resolve() for path in _RUNTIME if Path(path).exists())
    for path in [submission, *data_dirs]:
        if not path.is_dir():
            raise ValueError(f"required directory: {path}")
    for path in [submission, output, *data_dirs, *runtime]:
        if any(path.is_relative_to(base) or base.is_relative_to(path) for base in _PROTECTED):
            raise ValueError(f"path overlaps a protected scoring directory: {path}")
    for path in [submission, *data_dirs, *runtime]:
        if output.is_relative_to(path) or path.is_relative_to(output):
            raise ValueError(f"output overlaps a read-only path: {path}")
    output_stat = output.stat()
    if (
        not stat.S_ISDIR(output_stat.st_mode)
        or stat.S_IMODE(output_stat.st_mode) != 0o700
        or (output_stat.st_uid, output_stat.st_gid) != (SUBMISSION_UID, SUBMISSION_GID)
    ):
        raise ValueError(f"output must be a directory owned by {SUBMISSION_UID}:{SUBMISSION_GID} with mode 0700")

    readable = dict.fromkeys(data_dirs, _READ)
    readable.update(dict.fromkeys([submission, *runtime], _READ | _EXECUTE))
    _restrict_paths(readable, output)
    os.setgroups([])
    os.setresgid(SUBMISSION_GID, SUBMISSION_GID, SUBMISSION_GID)
    os.setresuid(SUBMISSION_UID, SUBMISSION_UID, SUBMISSION_UID)
    for path in readable:
        mode = os.R_OK | os.X_OK if path.is_dir() else os.R_OK
        if not os.access(path, mode):
            raise PermissionError(f"submission cannot read required path: {path}")
    if not os.access(output, os.W_OK | os.X_OK):
        raise PermissionError(f"submission cannot write the output directory: {output}")
    os.chdir(submission)
    os.umask(0o077)
    env = dict(
        _BASE_ENV,
        HOME=str(output),
        TMPDIR=str(output),
        PYTHONHASHSEED="0",
        PYTHONNOUSERSITE="1",
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONUNBUFFERED="1",
    )
    env.update(dict.fromkeys(_THREAD_ENV, str(threads)))
    os.write(status_fd, b"+")
    os.execvpe(command[0], command, env)


if __name__ == "__main__":
    status_fd = int(sys.argv[1])
    try:
        _launch(status_fd)
    except (OSError, ValueError) as error:
        os.write(status_fd, str(error).encode(errors="replace")[:2048])
        sys.exit(1)
