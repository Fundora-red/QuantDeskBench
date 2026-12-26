#!/usr/bin/env python3
"""Isolated sandbox runner for candidate tca_engine.py inside /candidate-root jail.
Applies RLIMIT_AS, chroot, privilege drop (UID 10001), and dual-arch (x86_64/aarch64) seccomp filter
blocking network sockets and subprocess creation (fork/vfork/clone/execve/execveat).
"""
from __future__ import annotations
import ctypes
import errno
import os
import platform
import resource
import runpy
import sys


def install_seccomp_lockdown() -> None:
    machine = platform.machine()
    if machine not in ("x86_64", "aarch64"):
        raise RuntimeError(f"Unsupported sandbox architecture: {machine}")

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


def main() -> None:
    if len(sys.argv) < 4:
        sys.stderr.write("Usage: sandbox_entry.py <jail_root> <uid> <script_in_jail> [args...]\n")
        sys.exit(2)
    jail = sys.argv[1]
    uid = int(sys.argv[2])
    script = sys.argv[3]
    script_args = sys.argv[4:]

    try:
        mem_bytes = 3 * 1024 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))
    except Exception:
        pass

    in_linux_chroot = False
    if os.geteuid() == 0 and os.path.isdir(jail):
        os.chroot(jail)
        os.chdir("/")
        os.setgid(uid)
        os.setuid(uid)
        in_linux_chroot = True

    os.environ["PYTHONHASHSEED"] = "0"
    if in_linux_chroot and sys.platform.startswith("linux"):
        install_seccomp_lockdown()

    sys.argv = [script] + script_args
    script_dir = os.path.dirname(os.path.abspath(script))
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    runpy.run_path(script, run_name="__main__")


if __name__ == "__main__":
    main()
