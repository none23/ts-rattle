import os, subprocess, sys

_PARENT_GUARD = """
import ctypes, os, signal, sys
libc = ctypes.CDLL(None, use_errno=True)
libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
libc.prctl.restype = ctypes.c_int
if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0:
    error = ctypes.get_errno()
    raise OSError(error, os.strerror(error))
if os.getppid() != int(sys.argv[1]):
    os.kill(os.getpid(), signal.SIGKILL)
os.execv(sys.argv[2], sys.argv[2:])
"""


def start_parent_bound(command, **arguments):
    """Keep the guest alive only while its launcher exists, even on SIGKILL."""
    # Register in a fresh interpreter, not preexec_fn in the threaded facts host.
    # Checking the parent after registration also covers death during startup.
    return subprocess.Popen(
        [sys.executable, "-I", "-B", "-c", _PARENT_GUARD, str(os.getpid()), *command], **arguments
    )
