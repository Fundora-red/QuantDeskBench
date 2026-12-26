"""Linux syscall filter reused from level2-adaptive-twap/tests/tools/worker.py."""

import ctypes
import errno
import platform
import runpy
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
            41,
            42,
            43,
            44,
            45,
            46,
            47,
            48,
            49,
            50,
            51,
            52,
            53,
            54,
            55,
            57,
            58,
            59,
            101,
            109,
            112,
            155,
            161,
            165,
            166,
            169,
            175,
            176,
            246,
            248,
            249,
            250,
            272,
            298,
            299,
            303,
            304,
            307,
            308,
            310,
            311,
            313,
            321,
            322,
            323,
            435,
            438,
        ]
    else:
        denied = [
            40,
            41,
            51,
            97,
            104,
            105,
            106,
            107,
            117,
            142,
            161,
            198,
            199,
            200,
            201,
            202,
            203,
            204,
            205,
            206,
            207,
            208,
            209,
            210,
            211,
            212,
            221,
            241,
            242,
            243,
            268,
            270,
            271,
            272,
            273,
            277,
            280,
            281,
            282,
            435,
            438,
        ]
    for nr in denied:
        rules.extend([(0x15, 0, 1, nr), (0x06, 0, 0, 0x00050000 | errno.EPERM)])
    clone_nr = 56 if machine == "x86_64" else 220
    # Deny process-creation clone() unless CLONE_THREAD (0x00010000) is set in flags (args[0] at offset 16).
    # This keeps fork/exec/network blocked while allowing C++ runtime thread pools (e.g. PyArrow/jemalloc).
    rules.extend(
        [
            (0x15, 0, 3, clone_nr),
            (0x20, 0, 0, 16),
            (0x45, 1, 0, 0x00010000),
            (0x06, 0, 0, 0x00050000 | errno.EPERM),
        ]
    )
    rules.append((0x06, 0, 0, 0x7FFF0000))
    arr = (SockFilter * len(rules))(*(SockFilter(*r) for r in rules))
    prog = SockFprog(len(rules), arr)
    libc = ctypes.CDLL(None, use_errno=True)
    # PR_SET_NO_NEW_PRIVS = 38, PR_SET_SECCOMP = 22, SECCOMP_MODE_FILTER = 2
    if libc.prctl(38, 1, 0, 0, 0) != 0 or libc.prctl(22, 2, ctypes.byref(prog)) != 0:
        raise OSError(ctypes.get_errno(), "seccomp filter installation failed")


if __name__ == "__main__":
    script = sys.argv[1]
    sys.argv = sys.argv[1:]
    sys.path.insert(0, script.rsplit("/", 1)[0])
    lockdown()
    runpy.run_path(script, run_name="__main__")
