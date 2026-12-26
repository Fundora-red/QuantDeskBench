"""Fail early if the verifier cannot enforce the submission sandbox."""
import ctypes
import json
import platform
import sys

libc = ctypes.CDLL(None, use_errno=True)
machine = platform.machine()
if machine not in {"aarch64", "x86_64"}:
    raise SystemExit(f"unsupported verifier architecture {machine}")
abi = libc.syscall(444, 0, 0, 1)
if abi < 1:
    reason = ctypes.get_errno()
    raise SystemExit(
        f"Landlock unavailable (errno {reason}). Use a native Linux container with Landlock enabled."
    )
print(json.dumps({"status": "ok", "machine": machine, "landlock_abi": abi,
                  "python": sys.version.split()[0]}))
