#!/usr/bin/env python3
"""Isolated candidate worker speaking line-delimited JSON over dedicated pipe.

Supports:
  - Task 1 (Model.predict -> finite float)
  - Task 2 (Model.predict -> dict of 4 horizon floats)
  - Task 3 (Policy.on_step -> list of order/cancel dicts)
  - Isolated training rebuild mode (runs train.py inside chroot/seccomp jail)

Security invariants:
  1. Never receives future observations; reads and replies strictly one step at a time.
  2. Reloads candidate module and wipes scratch directory on every reset_episode.
  3. Redirects candidate stdout to stderr so print() noise cannot corrupt IPC.
  4. Applies Linux seccomp syscall filter (x86_64 and aarch64) when LEVEL2_SANDBOX=1.
"""
import ctypes
import errno
import importlib.util
import json
import math
import os
from pathlib import Path
import platform
import shutil
import sys


def lockdown():
    machine = platform.machine()
    if machine not in ("x86_64", "aarch64"):
        raise RuntimeError("Unsupported sandbox architecture: " + machine)

    class SockFilter(ctypes.Structure):
        _fields_ = [
            ("code", ctypes.c_ushort),
            ("jt", ctypes.c_ubyte),
            ("jf", ctypes.c_ubyte),
            ("k", ctypes.c_uint),
        ]

    class SockFprog(ctypes.Structure):
        _fields_ = [
            ("len", ctypes.c_ushort),
            ("filter", ctypes.POINTER(SockFilter)),
        ]

    arch = 0xC000003E if machine == "x86_64" else 0xC00000B7
    rules = [
        (0x20, 0, 0, 4),
        (0x15, 1, 0, arch),
        (0x06, 0, 0, 0x80000000),
        (0x20, 0, 0, 0),
        (0x35, 0, 1, 0x40000000),
        (0x06, 0, 0, 0x80000000),
    ]
    if machine == "x86_64":
        denied = [
            41, 42, 43, 44, 45, 46, 47, 48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 58, 59,
            101, 109, 112, 155, 161, 165, 166, 169, 175, 176, 246, 248, 249, 250, 272,
            298, 299, 303, 304, 307, 308, 310, 311, 313, 321, 322, 323, 435, 438,
        ]
    else:
        denied = [
            40, 41, 51, 97, 104, 105, 106, 107, 117, 142, 161,
            198, 199, 200, 201, 202, 203, 204, 205, 206, 207, 208, 209, 210, 211, 212,
            220, 221, 241, 242, 243, 268, 270, 271, 272, 273, 277, 280, 281, 282, 435, 438,
        ]
    for nr in denied:
        rules.extend([(0x15, 0, 1, nr), (0x06, 0, 0, 0x00050000 | errno.EPERM)])
    rules.append((0x06, 0, 0, 0x7FFF0000))
    arr = (SockFilter * len(rules))(*(SockFilter(*r) for r in rules))
    prog = SockFprog(len(rules), arr)
    libc = ctypes.CDLL(None, use_errno=True)
    # PR_SET_NO_NEW_PRIVS = 38, PR_SET_SECCOMP = 22, SECCOMP_MODE_FILTER = 2
    if libc.prctl(38, 1, 0, 0, 0) != 0 or libc.prctl(22, 2, ctypes.byref(prog)) != 0:
        raise OSError(ctypes.get_errno(), "seccomp filter installation failed")


def _wipe_cwd():
    cwd = Path.cwd().resolve()
    auth_scratch = os.environ.get("LEVEL2_SCRATCH_DIR")
    # Dual guardrail: only wipe when explicitly authorized via LEVEL2_SCRATCH_DIR and named 'scratch'
    if not auth_scratch or cwd.name != "scratch":
        return
    try:
        if cwd != Path(auth_scratch).resolve():
            return
    except OSError:
        return
    for item in cwd.iterdir():
        if item.is_dir() and not item.is_symlink():
            shutil.rmtree(item, ignore_errors=True)
        else:
            try:
                item.unlink()
            except OSError:
                pass


def _load_candidate_instance(folder, class_name):
    sys.modules.pop("candidate_submission_module", None)
    spec = importlib.util.spec_from_file_location("candidate_submission_module", os.path.join(folder, "model.py"))
    if spec is None or spec.loader is None:
        raise ImportError("Unable to load model.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["candidate_submission_module"] = module
    spec.loader.exec_module(module)
    cls = getattr(module, class_name, None)
    if cls is None:
        raise AttributeError("Missing required class %s in model.py" % class_name)
    return cls()


def _sanitize_jsonable(obj):
    if obj is None or isinstance(obj, (str, bool)):
        return obj
    if isinstance(obj, int):
        return int(obj)
    if isinstance(obj, float):
        if not math.isfinite(obj):
            raise ValueError("Non-finite float in candidate output")
        return float(obj)
    if isinstance(obj, dict):
        # Volume contract explicitly falls back per horizon; retain valid siblings.
        volume_fields = {"pred_volume_%ds" % h for h in (30, 60, 300, 600)}
        return {str(k): (None if k in volume_fields and isinstance(v, float)
                              and not math.isfinite(v) else _sanitize_jsonable(v))
                for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_jsonable(v) for v in obj]
    raise TypeError("Unsupported output type: %s" % type(obj).__name__)


def main():
    ipc_out = os.fdopen(os.dup(1), "w", buffering=1, encoding="utf-8")
    os.dup2(2, 1)
    sys.stdout = sys.stderr

    if os.environ.get("LEVEL2_SANDBOX") == "1":
        lockdown()

    folder = sys.argv[1]
    mode = sys.argv[2] if len(sys.argv) > 2 else "serve"
    if folder not in sys.path:
        sys.path.insert(0, folder)

    if mode == "train":
        line = sys.stdin.readline()
        if not line:
            return
        msg = json.loads(line)
        train_dir = msg.get("train_dir", "/public_train")
        val_dir = msg.get("validation_dir", "/public_validation")
        out_file = msg.get("out_file", "weights.json")
        try:
            import runpy
            sys.argv = [
                os.path.join(folder, "train.py"),
                "--train", train_dir,
                "--validation", val_dir,
                "--out", out_file,
            ]
            runpy.run_path(os.path.join(folder, "train.py"), run_name="__main__")
            reply = {"id": msg["id"], "ok": True}
        except BaseException as exc:
            reply = {"id": msg["id"], "ok": False, "error": type(exc).__name__}
        ipc_out.write(json.dumps(reply, allow_nan=False) + "\n")
        return

    instance = None
    method_name = None

    while True:
        line = sys.stdin.readline()
        if not line:
            break
        msg = json.loads(line)
        msg_id = msg["id"]
        op = msg["op"]
        try:
            if op == "reset_episode":
                _wipe_cwd()
                class_name = msg["class_name"]
                method_name = msg["method_name"]
                config = dict(msg.get("config") or {})
                config.setdefault("artifact_dir", folder)
                instance = _load_candidate_instance(folder, class_name)
                instance.initialize(config)
                reply = {"id": msg_id, "ok": True}
            elif op == "step":
                if instance is None or method_name is None:
                    raise RuntimeError("Episode not initialized")
                fn = getattr(instance, method_name)
                raw_out = fn(msg["observation"])
                clean_out = _sanitize_jsonable(raw_out)
                reply = {"id": msg_id, "ok": True, "output": clean_out}
            elif op == "ping":
                reply = {"id": msg_id, "ok": True}
            else:
                raise ValueError("Unknown op: " + str(op))
        except Exception as exc:
            reply = {"id": msg_id, "ok": False, "invalid": True, "error": type(exc).__name__}
        ipc_out.write(json.dumps(reply, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
